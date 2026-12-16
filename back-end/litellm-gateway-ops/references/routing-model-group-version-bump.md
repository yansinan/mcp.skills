# Moving a model group to a new upstream version

When a vendor retires a model and the group must follow it. Work through the proxy API — never
SQL (rows are encrypted) and never by editing the container's config by hand.

## Procedure

1. **Get the real upstream id from the vendor**, not from docs or memory:
   `GET {vendor_api_base}/models`. Vendors mix casing and suffixes (`MiniMax-M4`, not
   `minimax-m4`), and the id stored in the gateway may have lost its provider prefix along the way.
2. **Enumerate every deployment of the group** with `GET /model/info` (decrypted). The stored
   `litellm_params.model` may be prefix-less; write it back as `<provider>/<vendor-id>`.
3. **Update with a merged payload** — keep the existing `litellm_params` (its `id` lives in
   `model_info`) and change only what you mean to change:
   `POST /model/update {model_name, litellm_params, model_info}`. Deleting and re-adding loses
   routing metadata and cost-map overrides.
   **Send `model_info` minimal — `{'id': ...}` plus only the fields you are changing — never the
   whole blob `/model/info` returned.** That blob carries ~200 derived/read-only fields (full cost
   map, pricing overrides, max tokens); posting it back answers `HTTP 200` and *persists nothing*
   (observed: `mode` stayed `completion` in both the API and the DB after two such updates, while
   the identical change with `{'id','mode','supports_vision'}` took effect immediately).
   Confirm in the DB, not by the 200:
   `select model_name, model_info->>'mode' from "LiteLLM_ProxyModelTable" where model_name='<group>';`
   A row whose `model_info` is empty displays values *derived from the model registry* — those look
   like real settings in `/model/info` but are not stored, so they must be written explicitly.
4. **Verify by what actually served the request, not by the model's answer.** Models invent
   identities ("I am GPT-5.4") and the response's `model` field is the *group* name. Read the
   gateway's own record instead:
   `select model_group, model, "startTime" from "LiteLLM_SpendLogs" order by "startTime" desc limit 5;`
   — the `model` column is the upstream that really answered.
5. No restart is needed; `/model/update` reaches the in-memory router immediately.
   The same call hot-patches metadata: `model_info.supports_vision` and `model_info.mode` take
   effect live. That is how a deployment stuck at `mode: completion` (clients then skip it for
   chat) or missing `supports_vision` (clients refuse to send images even though the upstream can
   see them) gets fixed — verified on a live M4 deployment: `/model/info` and `/v1/models` both
   reflected the change while the container's `StartedAt` stayed the same.

Re-run the group's text, reasoning and image probes after the switch: a new model generation can
silently lose a modality.

## Hot-adding a replacement for a live group (no restart allowed)

When the ask is "create the new deployment, don't delete the old one, don't restart", the whole
task hinges on one classification, so establish it **before** writing anything.

### 1. Classify each target group: config-owned or DB-owned

`GET /model/info` returns both. The tell is `model_info.id`:

| id shape | owner | editable live? |
|---|---|---|
| UUID (`84be2862-…`) | DB row | yes — `/model/update`, `/model/delete`, `blocked` |
| long 64-hex (`1e20c66e…`) | `config.yaml` | **no** — `/model/update` answers `400 Can't edit model. Model in config.` |

Cross-check against the DB, which only holds DB-owned rows:

```sql
select model_name, count(*), sum(case when blocked then 1 else 0 end) as blocked_n
from "LiteLLM_ProxyModelTable" group by model_name order by model_name;
```

A group with zero rows here is purely file-owned. `blocked` working for one group proves nothing
about another — check per group.

### 2. Prove the hot-write path with a throwaway name first

`POST /model/new` succeeds or fails loudly, but the *behaviour* it produces is what you need to
confirm. Use a disposable name, verify, then delete it:

```json
{"model_name": "zz_probe_oai_tmp",
 "litellm_params": {"model": "openai/deepseek-flash",
                    "api_base": "https://api.deepseek.com/v1",
                    "api_key": "os.environ/DEEPSEEK_API_KEY"},
 "model_info": {"mode": "chat"}}
```

`os.environ/<VAR>` **is** resolved inside `/model/new` deployments (unlike MCP `env` /
`static_headers`), so DB rows do not have to carry literal secrets. Confirm two things on the
probe — a plain completion, and the reason you are doing this at all (for the `openai/` prefix,
that a non-`function` tool such as `{"type": "deepseek_web_search"}` comes back with real
`url_citation` annotations). Then `POST /model/delete {"id": …}` and re-read `/model/info` to
confirm the real groups are untouched — a probe that leaves rows behind is an unfinished job.

### 3. Same-name `/model/new` merges into a load-balanced pool

This is the trap that makes "add the new one next to the old one" unsafe:

```
BEFORE  deepseek-v4-flash → [deepseek/deepseek-flash]              (1 deployment)
AFTER   deepseek-v4-flash → [deepseek/deepseek-flash,              (2 — router balances)
                             openai/deepseek-flash]
```

Both deployments answer, in rotation. If they differ in capability the caller sees intermittent
behaviour rather than a clean upgrade — for a tool-passthrough fix, roughly half the requests lose
the native tool and silently fall back to the model's own knowledge. Never present this as a safe
staging step.

### 4. What is actually deliverable under each constraint set

| Constraints given | Deliverable |
|---|---|
| new deployment + old disabled + no restart, group **DB-owned** | `/model/new` then `blocked: true` on the old row — both live |
| same, group **config-owned** | impossible as stated. Offer: distinct new name now, or file edit + scheduled restart |
| new deployment only, no constraint on the old | distinct name unless the two deployments are interchangeable |

State the impossibility with the ownership evidence rather than silently producing the
load-balanced mix or quietly restarting a gateway that serves live sessions.

## Retiring a group definition via the file (restart scheduled by the user)

The other half of the "could not hot-disable" case: the user accepts a restart and asks you to
prepare the config now. Two things decide whether that restart is safe.

**1. Sweep every reference before you comment out the definition.** A group name is not only a
`model_list` entry — it is also a *target* in `router_settings.fallbacks`. Comment the definition
out and leave a fallback pointing at it, and after the restart the degrade chain names a group that
no longer exists: quota-capped primaries like `minimax`/`cheep`/`glm` silently lose their fallback
and a 429 becomes a hard error to the caller. Grep the whole file first and rewrite each reference
to the surviving group in the *same* edit — never edit the definition and "come back to fallbacks
later":

```bash
grep -n '<retired-group>' config.yaml     # every hit, not just the definition
```

**2. A file edit is not a running change.** `model_list` is read at startup; the container that
mounts the file keeps the old groups in memory until it restarts. So after editing and validating,
the retired group **still answers** — do not tell the user it is gone, and do not "verify" the
retirement by probing it (it will pass). Two config surfaces behave differently and the difference
bites:

| config surface | takes effect |
|---|---|
| `router_settings.fallbacks` | hot-reloaded — re-read `/fallback/<group>` seconds later |
| `model_list` (add / remove / retire a group) | **restart only** |

Validate the edited file with the *container's* interpreter — host python may lack PyYAML, and you
want the same parser the proxy will use:

```bash
docker exec <c> python3 -c "import yaml; d=yaml.safe_load(open('/app/config.yaml')); \
print('OK', [m['model_name'] for m in d['model_list'] if '<name>' in m['model_name']])"
```

Then state the split plainly: file edited and valid; running router unchanged; the restart is what
makes it real — and hand that restart to the user (never restart a gateway you are routed through).

## Pitfalls

- **换 provider 时 `custom_llm_provider` 不会自动跟着 `model` 改。** 把 `model` 从 `minimax/...` 改成别的 provider 后，如果旧 `custom_llm_provider: minimax` 还在，请求会失败并落到该组配置的 fallback；`x-litellm-model-id` 会指向 fallback 的部署而不是目标组。`/model/update` 时显式写目标 `custom_llm_provider`（如 `qwen_ai_platform` / `dashscope` / `minimax`），再验证 `x-litellm-model-id` 和 `LiteLLM_SpendLogs.model_group` 都是目标组。
- **Qwen Token Plan 与 DashScope 按量付费是同一套 adapter，不是不同 provider。** `qwencloud/`、`qwen_ai_platform/`、`dashscope/` 都走 DashScope 实现；LiteLLM 官方文档明确 Token Plan/Coding Plan endpoint 尚未原生映射。要确保走 Token Plan，用 `qwen_ai_platform/deepseek-v4.1-flash`，并在模型组显式写 `api_base: https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` + `litellm_credential_name: QwenTokenPlan`；不要只靠 provider 前缀判断计费。验证时看 `LiteLLM_SpendLogs.model` 是否记录为 `qwen_ai_platform/deepseek-v4.1-flash`。
- **Never restart a gateway you are routed through.** Editing its config and restarting it kills
  your own session mid-answer. `/model/update` needs no restart, so there is never a reason to.
- **The gateway may run on the host, not in a container.** Read its adapter source with the host
  interpreter (`docker exec` only when it really is containerized); a path that does not exist
  there means the deployment shape is different, not that the file is missing.
- **Re-pointing the *default* model onto the gateway makes that dependency permanent** for every
  new session, so later gateway maintenance must first move the main model back to a direct
  provider — say so when you make the change, not at the next outage.
