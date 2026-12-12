---
name: honcho-memory-ops
description: "Use when tuning, costing, or debugging self-hosted Honcho."
version: 1.2.0
author: Hermes Agent
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [honcho, memory, self-hosted, docker, cost-tuning, llm-routing]
    related_skills: [litellm-gateway-ops, hermes-state-storage-recovery]
---

# Honcho memory ops

Honcho (plastic-labs) is a reasoning-first memory service. It is **not** RAG: it runs LLM
inference in the background to extract formal-logic conclusions from every message, then
builds a per-peer representation you query.

Official manual: <https://honcho.dev/docs/v3/> — index at `/docs/llms.txt`.
Read the docs page for a feature before changing its config; do not guess knobs.

## When to Use

- Honcho's token / spend looks unexpectedly high, or grows over time
- Spend peaks at night or other idle windows and you need to know why
- Changing which model serves deriver / dialectic / summary / dream / embedding
- Adding a new model provider, or repointing Honcho at a gateway (LiteLLM/OpenRouter/vLLM)
- Honcho silently stops producing memories, summaries, or dreams
- Deciding dream thresholds, or moving background work off peak hours
- Checking whether any slot still points at a provider you want gone

## Mental model — two processes, four loops

| Process | Role | Port |
|---|---|---|
| `api` | FastAPI, synchronous storage + query | 8000 (`/metrics` too) |
| `deriver` | background worker: queue, summaries, dreams, reconciler | 9090 (`/metrics`) |
| `database` | PostgreSQL + pgvector | 5432 |
| `redis` | optional cache (`CACHE_ENABLED`) | 6379 |

`/health` **only proves the process is alive** — it checks neither DB nor LLM. Always
smoke-test with a real write + read.

Data model: `workspace` > `peer` > `session` > `message`. Internally conclusions live as
vector-embedded `documents` in `collections` keyed by `(observer, observed)`. Public surface:
conclusions, representations, peer cards, session summaries, scopes.

Four loops run automatically — see `references/automation-loops.md` for exact defaults:

1. **Deriver** — per message, extracts explicit + deductive conclusions. Always on.
2. **Dream** — batch consolidation (deduction + induction + peer card). Idle-triggered.
3. **Summarizer** — every N messages, recursive short/long summaries.
4. **Reconciler** — vector sync (5 min) + queue cleanup (12 h). No LLM.

**Cost concentrates in dream + dialectic, not in the reconciler.** Which of the two dominates
is deployment-specific and must be measured: a mature workspace with a frequent client
`dialecticCadence` typically has dialectic at 5–6× dream, because every dialectic call
re-assembles ~25k prompt tokens. See `references/cost-tuning.md` before touching anything.

## Config precedence (highest wins)

1. Environment variables
2. `.env` file
3. `config.toml`
4. Built-in defaults

Naming: `{SECTION}_{KEY}`; nest with `__`.
`DIALECTIC_LEVELS__minimal__MODEL_CONFIG__TRANSPORT`, `DERIVER_MODEL_CONFIG__OVERRIDES__BASE_URL`.

Feature prefixes: `LLM_` (global call budgets) `DERIVER_` `DIALECTIC_` `SUMMARY_` `DREAM_`
`EMBEDDING_` `VECTOR_STORE_` `AUTH_` `DB_` `CACHE_` `ORGANIZER_` (experimental).

Full knob reference: `references/configuration-reference.md`.

## Pointing Honcho at any OpenAI-compatible gateway

Every feature needs `TRANSPORT` + `MODEL` + `OVERRIDES__BASE_URL`. `transport=openai` covers
LiteLLM / OpenRouter / vLLM / Ollama.

```
LLM_OPENAI_API_KEY=sk-...
DERIVER_MODEL_CONFIG__TRANSPORT=openai
DERIVER_MODEL_CONFIG__MODEL=honcho-deriver
DERIVER_MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/litellm/honcho/deriver/v1/
```

**Models must support tool calling.** That is the hard requirement, not raw intelligence.
Tiers that work: light (Gemini Flash / GLM-Flash) for deriver+summary+low dialectic;
medium for dialectic medium/high; heavy for dream.

## Verify the running version, not the checkout

A source tree on disk is routinely a **different version** from the running image. Real case:
host git checkout `pyproject.toml` said `3.0.11`, container ran `3.8.0`, and defaults differed.

```sh
docker exec honcho-api-1 sh -c 'grep -m1 ^version /app/pyproject.toml'
docker exec honcho-api-1 sh -c 'grep -A8 "class DreamSettings" /app/src/config.py'
```

## Inspect effective config (never assume)

```sh
# what the container actually got — the only source of truth
docker inspect honcho-api-1 --format '{{range .Config.Env}}{{println .}}{{end}}' \
  | grep -E 'MODEL_CONFIG|BASE_URL|DREAM_|DIALECTIC_'

# what the file says, including what is commented out
grep -vE '^\s*#' .env | grep -iE 'deepseek|<pattern>'
```

A commented line is **not** inert just because it looks tidy — and an uncommented line with
wrong nesting is dropped silently (next section).

## Applying a config change

There is **no config hot-reload**. `settings` is a module-level singleton built once at import
(`settings: AppSettings = AppSettings()`), the TOML overlay is read once at startup, and there
is no reload endpoint — `/admin/reload`, `/reload-settings`, and friends all 404. "Hot modify"
is therefore impossible; the closest thing is recreating the two env-reading processes from the
existing image. An `.env` edit on its own does nothing. Full sequence:

```sh
# 1. timestamped backup before touching .env
cp -a .env .env.bak.$(date +%Y%m%d-%H%M%S)-<reason>

# 2. edit .env (append the key, or replace the value in place)

# 3. recreate ONLY the processes that read env — not the database
cd /home/dr/workspace/hermes.docker/honcho && docker compose up -d --no-build api deriver

# 4. prove it landed in both containers, then smoke-test
docker inspect honcho-api-1 honcho-deriver-1 \
  --format '{{.Name}} {{range .Config.Env}}{{println .}}{{end}}' | grep <KEY>
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/health
```

Recreating `api` drops in-flight requests and wipes its container log history; do it when no
dream is mid-run if you care about either. `database` and `redis` need no recreate for a Honcho
setting change — leaving them alone keeps the data and the cache warm.

When the change is a numeric gate (dream threshold, idle timeout), calibrate it against the
**actual gate variable** before editing — not against the default's neighbour. A dream threshold
is compared to the cumulative per-collection `explicit_count`, not to daily growth; on an
established workspace that count is already thousands, so the threshold is a permanent no-op and
`MIN_HOURS_BETWEEN_DREAMS` × active collections is the real knob. Recipes in
`references/inspection-queries.md`. Verify the chosen knob actually moved the metric after the
change; if the number did not budge, the gate you edited was never the binding one.

## Pitfalls

| Pitfall | Symptom | Fix |
|---|---|---|
| Wrong env nesting | dreamer/dialectic silently break; no warning | must be `..._MODEL_CONFIG__TRANSPORT`, never `..._PROVIDER`; verify via `docker inspect` |
| Change transport, keep model | 404/400 from new provider | always set `MODEL` when changing `TRANSPORT` |
| Deriver needs structured output | `json_schema` rejected by provider | set `DERIVER_MODEL_CONFIG__STRUCTURED_OUTPUT_MODE=json_object` |
| Anthropic thinking + forced tool | request rejected | `thinking_tool_choice_conflict` = `throw`/`override_thinking`/`override_tool` |
| `.env` beats exported env | exports appear ignored | `load_dotenv(override=True)` at import; set `PYTHON_DOTENV_DISABLED=1` |
| Embedding dim immutable | startup validator refuses boot | dim is pinned per deployment; new deployment + out-of-band migration |
| `/health` 200 | DB/LLM actually broken | do a real write+read smoke test |
| `docker compose up -d` recreate | all prior container logs gone | mount logs to file if you need history |
| Gateway spend shows `$0.00` at high volume | model has no price configured (`input_cost_per_token=None` in `/model/info`) | `$0` is **not** proof of free; read prices from `/model/info` or reconcile at the provider console before concluding cost |
| `queue` rows with `processed=false` | looks like a stuck backlog | check the `error` column — `error IS NULL` means pending batch work, not failure |
| `.env` edit appears ignored | env is only read at process start | `docker compose up -d api deriver`, then confirm via `docker inspect` — never assume a restart happened |
| Lowering dialectic `reasoning` medium→low to save money | spend goes **up**, not down | reasoning levels are **non-monotonic in tool iterations** — `minimal`=1, `medium`=2, `high`=4, `low`=**5**, `max`=10. Pick by measured iterations, never by the word; `low` is 2.5× `medium`. Check `settings.DIALECTIC.LEVELS` in the running container |
| Edited the cadence of the client you are chatting from | other client's spend unchanged | each client holds its own cadence in its own file (`~/.hermes/honcho.json` vs `~/.honcho/config.json`); find the dominant client via `collections` doc counts first |
| Reached for `sessionStrategy` (`per-session`→`per-directory`) to cut spend | cost unchanged; summary can even rise | strategy is a memory-quality knob, not a cost lever — `turnCount` is process-scoped (cadence spend identical) and summary gates on message count per session (tiny sessions generate none). Tune cadence instead; see `references/client-integrations.md` |

## Diagnosing spend / activity

Honcho does not have a built-in per-feature cost meter. Attribute at the gateway:

1. Give Honcho its **own API key** on the gateway so its spend separates from other clients.
2. Give each slot its **own base URL** so proxy access logs show which slot called
   (e.g. `/honcho/dialectic-medium/`, `/honcho/dream-induction/`).
3. Group spend by `model_group` to split chat / deriver / embed.

See `references/cost-tuning.md` for the concrete gateway pattern and the tuning ladder.

## Client-side cadence — which file to edit

The largest dialectic lever lives in the **client**, not in Honcho. Several independent
clients can share one Honcho server, and **each keeps its cadence in its own file under its
own key path** — editing the wrong one changes nothing:

| Client | File | Key path |
|---|---|---|
| Hermes | `~/.hermes/honcho.json` | `hosts.<host>.dialecticCadence` (top-level of the host block) |
| DSH (`@honcho-ai/dsh-honcho`) | `~/.honcho/config.json` | `hosts.dsh.injection.cadence.dialectic` (+ `cadence.ttlSeconds`) |

`~/.honcho/config.json` is the shared integration file (dsh / claude-honcho / codex-honcho
all read it); `~/.hermes/honcho.json` is Hermes-only. They are different files — do not
assume the Hermes cadence governs a DSH workload.

**Identify the dominant client before tuning.** Which client is burning the tokens is not
obvious from the service side; count explicit docs per `collections.(observer, observed)` and
look at `newest_explicit_at`. A DSH-heavy workload shows `dsh|dsh` as the largest, most
recently-active collection even though Hermes is the one you are talking to. Tuning the
non-dominant client's cadence looks like a fix and moves nothing.

Verify a client config edit through the client's **own loader**, not a bare JSON lint — the
JSON can be valid and still be read under the wrong key. For DSH:

```sh
cd ~/.dsh/profiles/web/node_modules/@honcho-ai/dsh-honcho/lib
node --input-type=module -e "import {loadConfig} from './core-shim.js'; \
  const r=loadConfig({configPath:undefined}); \
  console.log(r.injection.cadence.dialectic, r.injection.dialectic.reasoning)"
```

Then restart that client (`systemctl --user restart dsh-web.service` for DSH); like Honcho
itself, the client reads config once at startup. Per-client depth (full DSH field map, what
costs LLM money vs not): `references/client-integrations.md`.

## References

- `references/client-integrations.md` — per-client cadence config (Hermes vs DSH), DSH field map, what triggers LLM spend
- `references/automation-loops.md` — deriver / dream / summarizer / reconciler defaults + trigger logic
- `references/configuration-reference.md` — full env var tables per feature
- `references/cost-tuning.md` — where the money goes, tuning ladder, gateway attribution
- `references/inspection-queries.md` — schema facts + working SQL recipes for queues, dreams, sessions, vectors
- `scripts/probe-tool-calling.py` — verify a candidate model group can emit `tool_calls` before repointing a slot
- `scripts/probe-dialectic.py` — end-to-end dialectic smoke test (create session → write → query); prints the UTC window so you can correlate spend

> mcpChores 调用：`{"list": true}` 列全部附件（references/ scripts/ templates/），`{"file": "references/x.md"}` 读附件（可只写文件名），留空返回本正文。
