---
name: llm-gateway-routing-debug
description: "Use when a model works direct but breaks via gateway."
version: 1.0.1
author: hermes
license: MIT
tags: [litellm, gateway, proxy, vision, routing, debugging, llm]
metadata:
  hermes:
    tags: [litellm, gateway, proxy, vision, routing, debugging, llm]
    related_skills: [litellm-gateway-ops, hermes-agent]
---

# LLM Gateway Routing Debug

A model answers correctly against the provider's own API but misbehaves the moment the
request goes through a gateway (LiteLLM, Headroom, any OpenAI-compatible proxy). Classic
symptoms: *"I cannot see any image"*, images silently missing, `reasoning_effort` rejected,
empty stream with no `finish_reason`, a param that the model supports being dropped.

**The gateway is the prime suspect, not the model.** A proxy sits on the message path and
rewrites payloads; provider capability registries and the actual message transformer are
different code that disagree more often than you would expect.

## When to Use

Load this when any of these is true:

- A model answers correctly against the provider's own endpoint but not through a proxy.
- A model the provider documents as multimodal replies "I cannot see any image".
- A request parameter the model supports is rejected or silently dropped by the gateway.
- A stream ends with no `finish_reason`, or a call returns empty `content`.
- You are about to change gateway config to "fix the model" — run the procedure first.

## Investigate before you mutate

When the ask is a diagnosis ("why does X fail"), the deliverable is evidence, not a fix: run the
whole procedure read-only — no config writes, no endpoint restarts, no session-DB edits — and
report the root cause plus the candidate fixes with their evidence. Confirm at the end that you
changed nothing (config mtime, gateway model-list shape) and delete every throwaway probe script
you wrote; a diagnosis that leaves scratch files behind is unfinished.

## Procedure

### 1. Establish ground truth at the provider
- Read the provider's per-model feature table (e.g. DeepSeek's Models & Pricing page marks
  `Vision ✓` per model) **before** believing any "this model can't do X" report — including
  your own earlier conclusion.
- Call the provider directly with the credential the gateway itself uses, so no other variable
  changes. Get the key without printing it:
  `KEY=$(grep -oP '^DEEPSEEK_API_KEY=\K.*' ~/workspace/liteLLM.docker/.env | tr -d '"\'')`
- If the direct call fails too, stop: it's the model or the key, not routing.

### 2. Reproduce through the gateway with the identical payload
Same body, same encoding. A different prompt or a smaller image invalidates the comparison.

### 3. Bisect inside the gateway, not from outside
If direct works and the gateway does not, the payload is being transformed. Test the
innermost hop first — `127.0.0.1:<gateway port>` on the gateway host — because an outer
decorator (a compression proxy, nginx) will faithfully reproduce the inner failure and send
you chasing the wrong layer.

Inside the gateway container, compare the provider-specific adapter against the generic one
in the same process:

```bash
docker exec <container> python -c "
import importlib.metadata as md; print('version', md.version('litellm'))
import litellm
# same messages, two model strings
"
```

- `model="deepseek/deepseek-flash"` → provider adapter
- `model="openai/deepseek-flash"` → generic OpenAI adapter (same api_base/key)

If the generic adapter sees the image and the provider adapter does not, the bug is in the
provider adapter. Done diagnosing.

### 4. Read the adapter source in the running container — never guess from version numbers

```bash
docker exec <container> python -c "
import inspect
from litellm.llms.deepseek.chat.transformation import DeepSeekChatConfig
print(inspect.getsource(DeepSeekChatConfig))"
```

Look at `_transform_messages`. A docstring saying *"DeepSeek does not support content in
list format"* above an unconditional `handle_messages_with_content_list_to_str_conversion()`
is the whole bug: the content array is flattened to a string and every `image_url` part
disappears before the upstream call.

### 5. Verify with the real consumer, not with curl
A passing `curl` proves the gateway can, not that the caller does. Re-run the tool the
application actually uses (for Hermes, `vision_analyze_tool` — see the `hermes-agent`
skill's troubleshooting reference for the exact invocation) and confirm the answer.

## Auditing which model a slot actually uses

Before diagnosing *why* a model was chosen, establish *which* model was chosen. A question like
"which of my slots are still on deepseek?" spans four layers — the consumer's config, the
service's own config, the gateway's alias map, and the runtime record — and only the last layer
states a fact. The full procedure, the layer ladder, and the audit script live in this skill's
「§4 模型用量审计」 section (`references/audit-body.md`).

Two findings from such an audit that change how you read this skill's advice:

- **A group declared twice in the gateway YAML registers only ONE deployment.** A YAML that
  looks like it has two upstreams behind one alias usually has one, so "I configured a fallback"
  is not evidence that a fallback exists. Count deployments in `/model/info`.
- **A credential-backed deployment can fail to register and retry forever.** The router then logs
  the same upsert error every 30 seconds while all traffic lands on the other upstream. Check
  `docker logs litellm` for a repeating `Error upserting deployment` line before concluding a
  group is healthy.

## Reading the failure

| Model reply | Meaning |
|---|---|
| "I cannot see any image" / "please upload" | the image never arrived — transport/transformation bug |
| Confident but wrong attribute | image arrived but was downscaled past the detail, or the model is guessing |
| Empty `content`, populated `reasoning_content` | reasoning-backed model ran out of `max_tokens` before emitting an answer |
| Correct every time | nothing is broken; fix the test, not the stack |

These are four different bugs. Never merge them into "vision is broken".

## Fix ladder (least blast radius first)

0. **When the ask is "make this model use the right adapter", change the `model:` line in place and keep `model_name` identical.** The group name is a contract with every caller, fallback rule and alias in the system; the provider prefix is an internal detail. Editing
   ```yaml
   - model_name: deepseek
     litellm_params:
       model: openai/deepseek-flash    # was deepseek/deepseek-flash
       api_base: os.environ/DEEPSEEK_API_BASE   # already OpenAI-compatible, unchanged
       api_key: os.environ/DEEPSEEK_API_KEY
   ```
   fixes the adapter with **zero** downstream edits. Inventing a parallel `-oai` group instead forces you to migrate every caller, rewrite `router_settings.fallbacks`, and keep two names alive — a self-inflicted migration. Only rename when the old and new must coexist with *different behaviour* and callers need to opt in per consumer.
   Confirm `api_base` already points at the OpenAI-compatible root before touching the prefix; if it does, the diff is one line per deployment. Config-owned groups still require a restart, so pair this with the restart rules below.

   **Keep `router_settings.fallbacks` untouched when the group name does not change.** The prefix swap is a one-line, in-place edit: every fallback entry that names the group still names a live group, so there is nothing to rewrite. Editing the fallbacks "to match" the new group name — pointing them at the parallel `-oai` group you decided not to create — breaks degrade paths that were correct. **Rewrite a fallback only when the group it names is being renamed or retired**, and then do it in the same edit (see the retirement sweep below). The tell that you have over-reached: your diff touches more than the request asked for.

   **Distinguish "change this group's type" from "replace this group".** They are opposite operations and the second is not a variant of the first: changing the type keeps the name and every reference; replacing the group retires the name and requires migrating every referrer. When the ask names a *model type* (`openai like`, `use the generic adapter`, `make it pass native tools`), it is the first. Read the request for what it says the group should *become*, not for what it says should be *removed* — commenting the definition out and adding a differently-named group answers a question nobody asked, and the user has to send you back to undo it.
1. **Route only the failing consumer through the generic adapter.** Add a dedicated deployment
   that keeps the same `api_base`/`api_key` but uses the `openai/` prefix, and point the broken
   consumer at it. Text deployments stay untouched, so nothing else regresses.
   ```yaml
   - model_name: <name>-vl
     litellm_params:
       model: openai/<upstream-model>
       api_base: os.environ/<PROVIDER>_API_BASE
       api_key: os.environ/<PROVIDER>_API_KEY
   ```
2. **Upgrade the gateway image** when the upstream source already carries the fix (check the
   commit history for the adapter file, then check the *running* version — a rolling tag such as
   `main-stable` lags the `main` branch by weeks).
3. **Never patch a file inside a running container.** It is gone on the next recreate and the
   next person sees a mystery regression.

### When the production instance cannot take the change: stand up an isolated second port

The generic-adapter fix above is a *deployment* edit, and on a gateway that serves live sessions
you cannot restart it (see Pitfalls). When the change is global rather than per-model — a different
`drop_params` policy, or tool-type passthrough that has no per-model form — run a second, fully
isolated instance on its own port instead of touching production:

- Own directory, own `config.yaml`, own compose project, **no shared database** (a DB-less
  instance cannot fight the production one over model rows and needs no credentials store).
- Point at the same upstreams with `openai/` prefixes; that is what makes native tools survive.
- Reuse the production `.env` **including `LITELLM_SALT_KEY`** — inheriting only the master key
  makes every request 401 (see `litellm-mcp-config` trap 0).
- Verify the new port's `/v1/models` and one real chat completion before wiring anything to it;
  then confirm the production port still answers health and models.

**Do not expect the caller's main loop to use it.** Hermes's chat-completions transport cannot
carry a provider-native tool: `extra_body` is merged with `{**body, **extra_body}` (openai SDK
`_merge_mappings`), so an `extra_body.tools` list **replaces** the caller's own tool array and the
model instantly loses every tool. Native server-side search therefore stays unreachable from
Hermes's main loop no matter what the gateway offers — for Hermes, plug the provider's *search
API* in as a web-search provider plugin (client-side) instead. The new port is still universally
usable for plain `chat/completions` by any standard OpenAI client.

## When the caller falls back to a different model

Symptom: "model X keeps falling back to model Y". The gateway is usually not the one doing it.

1. The gateway returns `UnsupportedParamsError` (e.g. `reasoning_effort` not supported for that
   model) because the provider is not marked reasoning-capable in the cost map.
2. The gateway returns `BadRequestError: You passed in model=<prefix>/<id>. There are no healthy
   deployments for this model` — the caller sent a *decorated* id the gateway has no group for.
3. In both cases the **caller** treats the 400 as "primary model down" and switches to its own
   fallback model. Nothing in the gateway's fallback config was involved — check the caller's
   logs, not the proxy's.

**Bisect the id before blaming the group.** Send the bare id and the decorated id to the same
gateway with the same key: if the bare id answers and the decorated one 400s, the group is healthy
and the caller is sending a name the gateway never had. A picker's provider prefix
(`<provider>/<model>`) is a *caller-side* label — a gateway group named `cheep` does not answer to
`litellm/cheep`. Probe every payload shape the caller really uses (bare, `reasoning_effort`,
tools + `parallel_tool_calls`, `stream: true`) before concluding anything about the group; run
`scripts/group_probe.py` rather than hand-writing the variants.

Cause 2's fix is on the caller side, and the gate has THREE parts, not one: the caller's resolver
strips a `<prefix>/<model>` id only when the **target provider is a NAMED custom provider**
(`custom:<name>`, never the bare `custom` billing class), when the **prefix names that same
entry**, and when the **model is declared** under that entry's `models:` mapping. Miss any one and
the decorated id passes through verbatim and looks configured. So "the model IS declared" is not
proof the prefix will be stripped — a bare-`custom` target silently disables the whole step.

The switch note names the branch that ran: `[Note: model was just switched from X to Y via
<label>]`. `via litellm` (a named endpoint) means the resolver ran against `custom:litellm` and
stripped correctly; `via Custom endpoint` means the target was the bare `custom` class — the one
state in which a decorated id leaks to the gateway. Read that note before blaming the gateway.

When the caller's own state is the suspect, resolve it with the caller's resolver instead of
reasoning from the config file: `scripts/caller_switch_probe.py` runs the real `switch_model()`
over a matrix of input forms and current states and prints which ones leak the prefix. Resolver
ladder, the leak matrix, the session-state divergence, and per-surface log locations:
`references/caller-model-id-resolution.md`.

Fix at the gateway, not the caller: `litellm_settings.drop_params: true` drops parameters the
model does not accept instead of erroring. This is the remedy LiteLLM names in the error text, and
it survives future params the caller adds. Do **not** strip `reasoning_effort` from the caller —
other providers in the same fleet do support it.

```yaml
litellm_settings:
  drop_params: true
```

Verify with the caller's *exact* payload (same `reasoning_effort`, same max_tokens) against the
model group the caller uses — a group alias can hide which upstream actually answered.

**Then verify the fallback chain actually resolves.** A malformed entry is dropped silently by the
config loader, so the caller ends up with no fallback at all while the config *looks* configured.
In Hermes, `fallback_providers` accepts only `{provider, model}` dicts — a bare string like
`custom:litellm` is discarded (`hermes_cli/fallback_config.py::_iter_fallback_entries` skips
non-dicts). Check by resolving the chain, not by reading the file:

```python
from hermes_cli.config import load_config_readonly
from hermes_cli.fallback_config import get_fallback_chain
print(get_fallback_chain(load_config_readonly()))   # [] means no fallback exists
```

## Fallback rules: the config file owns the key, the DB copy is dead

A fallback that exists only in the gateway database is **not a fallback**. `router_settings` is
resolved per key, and a key declared in `config.yaml` is owned by the file: the identically-named
row in `LiteLLM_Config` / the UI is read and then never applied. The trap reads like a working
degrade path and is not:

```jsonc
// LiteLLM_Config.router_settings in Postgres — ignored, because config.yaml also declares it
{"fallbacks": [{"minimax": ["deepseek-v4-flash", "free"]}], ...}
```

`POST /fallback` refuses and names the mechanism verbatim:

> router_settings key 'fallbacks' is set in the config file and cannot be changed here. The value
> already stored in the database for fallbacks is ignored and will never be applied.

Symptom: a quota-capped primary (429 / "usage limit reached") returns a hard error to the caller
even though "the fallback is configured". Read the **live** map, not either storage layer:

```bash
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:4000/fallback/<group>
# {"model":"<group>","fallback_models":[...],"fallback_type":"general"}
# "No general fallbacks configured for model '<group>'" means exactly that
```

The fix belongs in the file, and `router_settings` edits reach the running router **without a
restart** (read `/fallback` back and see the new rules seconds later):

```yaml
router_settings:
  fallbacks:
    - <group>: [<fallback-group-1>, <fallback-group-2>]
```

Fallbacks are keyed per group and are **not inherited**: give every group that can be rate-limited
its own rule. A sibling group with identical upstreams degrading correctly proves nothing about
this one. Verify end to end by making a real call and reading which upstream answered
(`served_by`), then state plainly whether the primary is currently serving or the fallback is.

**`router_settings` hot-reloads; `model_list` does not.** Do not generalize from the one to the
other — a fallback edit is live seconds later with no restart, but adding, removing or retiring a
*group* takes effect only when the container restarts, and the mounted file changing on disk is not
evidence the running router saw it. When you retire a group definition (comment it out), grep
`router_settings.fallbacks` for every reference to that name and rewrite it to the surviving group
in the same edit, or the degrade chain ends up pointing at a group that no longer exists after the
restart. Mechanics and the validate-inside-the-container step: `references/model-group-version-bump.md`.

## Changing the model behind a group (version bumps)

When the vendor retires a model and you must move a group to the new one, work through the proxy
API — never SQL (rows are encrypted) and never by editing the container's config by hand.

- Get the real upstream id from the vendor (`GET {vendor_api_base}/models`), not from docs or
  memory — vendors mix casing and suffixes, and the id stored in the gateway may have lost its
  provider prefix.
- Enumerate every deployment of the group with `GET /model/info` (decrypted) and read its `id`
  (`model_info.id`). **Only a DB-owned deployment is editable** — one that came from `config.yaml`
  answers `400 Can't edit model. Model in config...` and loses its registration in the process (see
  Pitfalls). Determine ownership from the id shape: a long 64-hex id is config-sourced, a UUID is a
  DB row. For DB rows, `POST /model/update` with a MERGED payload keeping the existing
  `litellm_params`; for config rows, edit the file instead.
- **Send `model_info` minimal — `{'id': ...}` plus only the fields you are changing — never the
  whole blob `/model/info` returned.** That blob carries ~200 derived/read-only fields; posting
  it back answers `HTTP 200` and persists nothing. Confirm in the DB, not by the 200.
- **Verify by what actually served the request, not by the model's answer** — models invent
  identities, and the response's `model` field is untrustworthy in **both** directions: on the
  primary path it echoes the group name, but when a fallback fires it can carry the *fallback's*
  upstream id instead (`cheep` answering `"model":"deepseek-flash"`). Read the gateway's own record
  (`LiteLLM_SpendLogs`) for the upstream that answered; a `model` field that differs from the id you
  requested is itself a fallback signal worth chasing, not a quirk to ignore.
- No restart is needed for DB-owned rows: `/model/update` reaches the in-memory router
  immediately, and it hot-patches `model_info.supports_vision` / `model_info.mode` live.

**Adding a replacement alongside the old one is not the safe move it looks like.** `POST
/model/new` with a `model_name` that already exists does **not** create a separate route — it
appends a deployment to the same group, and the router then load-balances across both. Verify
with `GET /model/info` (one entry before the call, two after). When the two deployments differ
in behaviour — the whole reason for the swap, e.g. the old one drops non-`function` tools and
the `openai/` one forwards them — every request becomes a coin flip: the same call searches on
one attempt and answers from stale memory on the next. That is silent partial degradation, worse
than the original uniform behaviour and far harder to diagnose. Same-name coexistence is only
safe when both deployments are interchangeable.

**Before promising "disable the old one without a restart", determine ownership.** The `blocked`
flag only exists on DB rows (`LiteLLM_ProxyModelTable.blocked`); a deployment that came from
`config.yaml` cannot be blocked or edited at all and answers
`400 Can't edit model. Model in config...`. So a request to retire a file-owned group *without
restarting* is unsatisfiable — say so with the ownership evidence up front instead of discovering
it after creating the new deployments, and offer either a distinct new name (works immediately,
old keeps serving) or a scheduled write-to-file-plus-restart.

Re-run the group's text, reasoning and image probes after the switch: a new model generation can
silently lose a modality. Full procedure, payload shapes and the pitfalls:
`references/model-group-version-bump.md`.

## Changing the caller's routing config

Model routes live in the caller's own config (`~/.hermes/config.yaml` for Hermes: `model`,
`custom_providers`, `auxiliary.*`, `fallback_providers`). **`patch`, `write_file` and in-place text
edits all refuse that file** — Hermes guards it as security-sensitive and names the supported
route in the refusal, so a text-edit plan for it fails on the first attempt. Go through
`hermes config set`, which addresses list entries by numeric index and parses a JSON value into a
nested mapping:

```bash
hermes config get custom_providers                                  # resolve the index first
hermes config set fallback_providers.0.model cheep
hermes config set custom_providers.1.models.cheep '{"context_length": 1000000}'
```

The index is positional: an entry added ahead of the target shifts every later one, so resolve it
from a fresh `get` rather than from memory or an earlier session.

1. **Read the subtree back with `hermes config get` after each set.** `config set` rewrites the
   file through its own serializer, so a value that round-trips proves the structure survived —
   the command's exit code proves nothing about the YAML.
2. **Diff against the backup Hermes wrote — a hand-made one may have been moved, not deleted.**
   Everything lands in `~/.hermes/backups/config/`: `config.yaml.good.<timestamp>` snapshots (about
   five kept per reason) plus the pre-change copy. A sibling named `config.yaml.bak.<digits>*` counts
   as a *legacy* name and is relocated into that directory on first use, so `ls ~/.hermes/` makes it
   look lost — check the backups dir before concluding a backup vanished, and never rebuild from a
   stale copy on that basis. Name a backup you want to stay put `config.yaml.bak-<note>`; hand-named
   copies are never touched.
3. **Re-parse the written file and print the affected subtree** — proof the YAML is valid and the
   values are the ones you intended, not just that the text replacement ran.
4. **Resolve through the app's own loader, not the text.** `load_config_readonly()` plus the
   resolver (`get_fallback_chain`, the `auxiliary.<slot>` dict) is what the runtime will actually
   use; a config that reads correctly can still be discarded by the loader.
5. **Send one real request per changed path** — the default model route plus every fallback or aux
   slot you touched — and read the answer. Reuse `scripts/vision_probe.py` rather than an ad-hoc
   payload so the probe stays identical to the one used for diagnosis.

Run YAML/config scripts with the Hermes venv interpreter
(`/home/dr/.hermes/hermes-agent/venv/bin/python3`); the system `python3` often has no PyYAML and
dies on import before touching anything. **That interpreter alone is not enough** — `hermes_yaml`
and `hermes_cli` live in the source tree, not in the venv, so importing them raises
`ModuleNotFoundError: No module named 'hermes_yaml'` unless the tree is on `PYTHONPATH`:

```bash
cd /home/dr/.hermes/hermes-agent && PYTHONPATH=/home/dr/.hermes/hermes-agent \
    /home/dr/.hermes/hermes-agent/venv/bin/python3 your_probe.py
```

`scripts/caller_switch_probe.py` bootstraps this itself, so run it with that interpreter from any
directory.

**Re-check the fallback whenever you repoint the primary.** A fallback entry that resolves to the
same provider and model as the primary is a no-op — it fails exactly when the primary does. After
moving the default model onto a route, print the resolved chain again and propose a genuinely
different route for the fallback.

## Verifying the caller can fetch the gateway's model list

"Can the app see the gateway's models?" is answered by the app's own probe, not by curl: it applies
its own URL heuristics and then filters the answer.

- Hermes: `hermes_cli.models.probe_api_models(api_key, base_url)` tries `base_url + "/models"`, then
  `base_url` with `/v1` appended or stripped. A base URL that already carries a mount prefix (such
  as `/litellm/hermes`) therefore resolves on the first candidate. Read back `probed_url`,
  `resolved_base_url` and `used_fallback` — they name which candidate actually answered.
- The payload then passes through `hermes_cli.chat_catalog.chat_catalog_ids()`, which drops
  image/video generation rows **by id shape**. Hermes's count is legitimately lower than the raw
  `/v1/models` length — diff the two lists instead of reporting a bug, and expect the filter to miss
  generation models whose ids do not look generative (they still reach the picker).
- Drive it with `load_config_readonly()`'s real `base_url`/`api_key` and the Hermes venv
  interpreter, not a hand-typed URL: the point is to exercise the resolution the runtime uses.

## Onboarding a new consumer to the gateway

A new agent or CLI needs a base URL and a credential. Pick both by probing, never by reading nginx
config from memory — `/v1/models` answering `200` proves nothing about auth, because the model list
is intentionally key-free on this gateway. Probe `/chat/completions` with a deliberately bogus token
to find the route that injects the real upstream credential, then hand the consumer a throwaway
placeholder instead of a duplicated production secret.

Probe every request shape the consumer will emit before writing any compat override: harnesses ship
`supportsDeveloperRole: false` and `maxTokensField: max_tokens` as blind defaults, and an
unnecessary switch erases capability the installed catalog would otherwise supply. A gateway that
accepts all four shapes needs no compat block at all.

Probe recipe, result table and per-entry-point verification: `references/consumer-onboarding.md`.

## Pitfalls

- **A `401 Invalid proxy server token` on a fresh instance means YOUR probe key is wrong, not that
  the instance is broken.** A remembered placeholder (a joke key, an old sample) is not the master
  key — the real one is `LITELLM_MASTER_KEY` in that instance's env file, compared against a salted
  hash, so the salt must match too. Confirm the instance answers with its **own** key before
  concluding anything: if one key returns `200` on both the old and the new port, the deployment is
  fine and only the probe was wrong. Run the probe on the gateway host so the key never has to
  cross the wire into your own logs.
- **A config directory mounted `:ro` swallows edits silently.** Editing the host file reports
  success and the container never sees it; `docker compose up -d` alone then prints `Running`
  (no recreate) and the old config stays live. After any config change confirm the file landed
  **inside** the container (`docker exec <c> head -n N /app/config.yaml`) and force a recreate
  (`docker compose up -d --force-recreate`).
- **`/model/update` on a deployment that came from `config.yaml` deletes the group and leaves the
  caller dead.** It answers `400 Can't edit model. Model in config. Store model in db via
  '/model/new'. to edit.` — and by then the deployment is already gone from the router registry, so
  the group has zero targets and every request 5xxs. The error text is not a refusal-only; treat
  any `/model/update` attempt on a config-sourced group as an outage until `/model/info` shows the
  group back. Recovery: `POST /model/new` with `model_name` + `litellm_params` (including
  `litellm_credential_name`) recreates it immediately, then probe it before moving on. Prefer
  editing the config file for file-owned groups, and `/model/new` + `/model/delete` for DB-owned
  ones — never `/model/update` when you are unsure which.
- **An `api_base` that already ends in `/v1` gets another `/v1` appended by the provider adapter.**
  `https://api.example.com/v1` + a provider path of `/v1/chat/completions` becomes
  `/v1/v1/chat/completions` → 404 that looks like a dead model. Check the effective path in the
  error body (`path: /...`) before blaming the upstream or the key.
- **A model group renamed onto a different upstream inherits nothing but keeps a stale entry under
  the old name.** After retargeting, grep the config for every remaining reference to the retired
  group/upstream and confirm each one is intentional; an old entry under a name still in use logs a
  repeating upsert error on a timer and silently competes for traffic.
- **Do not swap to a different model generation because the current one is rate-limited.** When a
  provider answers `429` / "usage limit reached", that is a quota fact, not a routing bug — the
  answer is to make the fallback real and say so, not to migrate the group to another generation.
  Swapping models under pressure changes behaviour and cost for every consumer and still leaves the
  fallback broken for the next cap. Report the cap, wire the fallback, let the fallback carry
  traffic, and state which upstream is actually serving until the quota resets.
- **A gateway's capability registry is not its transformation path.** `/model/info` reporting
  `supports_vision: true` proves nothing about whether the transformer forwards the image. Check
  both; they are separate code — and the disagreement runs both ways: a deployment can serve images
  correctly while its `supports_vision` reads `None`, and `/v1/models` exposes no such field at all,
  so a caller that gates on metadata refuses to send an image the gateway would have accepted.
  After proving a group really sees images, read what clients will see and fix the deployments that
  understate it. `mode` traps the same clients: a chat-capable deployment registered as `completion`
  is treated as non-chat by pickers.
- **Do not judge vision with synthetic text or OCR.** Blocky glyphs are misread and produce a
  false "vision is broken" verdict. Use large flat regions and ask for one attribute
  ("what colour is the left half") — unambiguous, model-agnostic, and cheap.
- **Invert the image; do not repeat it.** Sending the same picture twice only catches flakiness — a
  model that guesses, or that answers the *default* expectation of your palette, passes both. Send
  a second copy with the halves swapped (left-red/right-blue after left-blue/right-red) and
  require both answers: one correct "blue" is a coin flip. `scripts/vision_probe.py` runs the pair
  and prints a verdict.
- **Give capability probes a generous token budget.** With a small `max_tokens` a reasoning
  model spends the budget thinking and returns empty `content` — indistinguishable from a
  transport failure unless you print `reasoning_content` too.
- **Model rows in the gateway DB are encrypted** (`LITELLM_SALT_KEY`). Reading `litellm_params`
  straight from `LiteLLM_ProxyModelTable` returns opaque strings — use `GET /model/info` (decrypted),
  and change rows with `POST /model/update` / `POST /model/delete` (`{"id": ...}`), never SQL.
- **A model group with many deployments fails proportionally to its dead members.** Nine
  deployments where six are provider-less leftovers gives roughly 2-in-3 failures that look like
  flakiness. List every deployment of the group and delete the ones whose `model` lacks a provider
  prefix.
- **Never restart a gateway you are routed through.** Editing its config and restarting it kills
  your own session mid-answer. Make the edit, verify what you can, and hand the restart to the
  user with the exact command (see also `litellm-mcp-config`). Repointing the *default* model onto
  the gateway makes that dependency permanent for every new session, so later gateway maintenance
  must first move the main model back to a direct provider — say so when you make the change, not
  at the next outage.
- **Verify a fallback before wiring it.** A fallback that answers confidently wrong is worse than
  one that errors, because nothing surfaces in logs. Test the candidate on the modality first,
  and keep the known-bad one out of the chain even if that is what the user originally asked for —
  state the evidence and offer the alternative.
- **Probe the incumbent route before swapping it.** When asked to move a group of slots
  (`auxiliary.*`, fallback entries) onto a different provider, send one real request through the
  current route for each slot first and move only the ones that fail. A healthy route that was
  never measured gets replaced on suspicion, and the swap becomes the only variable that changed —
  so a later failure has no baseline to compare against. Report the slots left alone together with
  the evidence that they still answer, so the user can see what was measured rather than assumed.
- **`hermes config check` does not validate your edit.** It reports missing env vars for every
  unconfigured provider in the fleet, so its output is long and unrelated to the keys you just
  wrote. Verify with `config get` plus a real request instead of reading that list for a verdict.
- **Model groups can live in the database, not the config file.** When a group is "missing" after
  any container or pool change, query the proxy's model table (`LiteLLM_ProxyModelTable`) before
  editing YAML — the YAML list is only part of the picture, and a copy of the service started
  against a schema-only database answers with a fraction of the groups.
- **Reproduce a suspected regression on the working instance first.** Run the same probe against
  the currently-deployed version before blaming the change; a group that fails there too is a
  pre-existing quota/auth problem, and calling it a regression sends the next session hunting the
  wrong layer (see `llm-gateway-upgrade` for the baseline-and-canary procedure).
- **A plain-text `400 Invalid HTTP request received.` from a gateway behind nginx is a malformed
  request, not an auth failure.** Repeat the call with a valid key: if it fails identically, nginx is
  sending a duplicated `Host` header and the upstream's HTTP parser is rejecting the request before
  auth ever runs. Only locations that declare their own `proxy_set_header` escape the duplication,
  which is why one entry point answers and the catch-all beside it does not. Diagnosis and capture
  recipe: the `nginx-subpath-publishing` skill's proxy-header-inheritance reference.
- **A path that answers fine on the upstream port but not through the proxy is a proxy problem
  until proven otherwise** — including the "this endpoint needs a key" conclusion. Probe the
  upstream directly with and without a key before changing any auth rule.
- **An empty grep in the wrong log is not proof the request never happened.** A Hermes WebUI
  session runs in its own process: per-turn activity lands in `~/.hermes/logs/agent.log` and
  `errors.log`, HTTP access in `~/.hermes/webui.log`, while `journalctl -u hermes-gateway` covers
  only gateway-originated traffic. Grep the model id in all three before concluding a model was
  never requested — the misroute evidence sits in the agent log and the gateway journal is silent.
  `Fallback activated: <bad-id> → <fallback>` there is the signature of a rejected primary id.
- **An aux slot that falls back to the main agent model inherits the main model's id.** When an
  aux call times out, Hermes retries it on the main agent model — so a main model whose id is
  decorated surfaces as an aux failure and the aux slot looks guilty. Check the main model's
  `model=` in the log before debugging the aux provider.
- **A model id that collides with a provider name silently disables picker injection.** When
  `model.default` equals a provider id, the WebUI logs `Suspicious model.default value '<x>' —
  looks like a provider id, not a model id. Skipping picker injection.` and leaves the picker
  unpopulated. Read `webui.log` for that line before debugging the picker UI itself.

## Support files

- `scripts/vision_probe.py` — stdlib-only probe: builds a two-tone PNG **and its inverted twin**,
  sends both to any list of targets (direct provider, gateway, gateway with generic adapter) and
  prints a SEES / UNSTABLE / BLIND verdict per target. Run this before touching any config.
- `references/litellm-adapter-quirks.md` — where LiteLLM keeps provider adapters, how to read
  them in the running container, and the two payload members an adapter silently drops (content
  parts / images, and non-`function` tool types such as native search tools).
- `references/caller-model-id-resolution.md` — the three id shapes a caller may send, the
  three-part strip gate and leak matrix, where a bare-`custom` target comes from, and which log
  proves what for each surface.
- `references/model-group-version-bump.md` — moving a group to a new upstream version through
  the proxy API: minimal `model_info` payloads, hot metadata patches, DB-side verification, plus
  the hot-add-a-replacement-without-restart decision table (config-owned vs DB-owned, the
  same-name load-balancing trap, throwaway-probe discipline).
- `scripts/group_probe.py` — stdlib-only probe: sends one model group through every payload shape
  a caller uses (bare, `reasoning_effort`, tools, stream) and optionally a decorated id for the
  bare-vs-prefixed bisect. Run this first when a model "keeps falling back".
- `references/consumer-onboarding.md` — choosing a base URL and credential for a new consumer: the
  bogus-token route probe, the compat-override decision table, and per-entry-point verification.
- `scripts/caller_switch_probe.py` — runs the caller's real `switch_model()` over a matrix of
  input forms and current provider states, printing which spellings leak a `<provider>/` prefix
  to the gateway and which base_url each variant would use. Run it when a decorated model id
  reached the gateway.
