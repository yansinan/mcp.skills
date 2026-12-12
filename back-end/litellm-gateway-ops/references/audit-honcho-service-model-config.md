# Honcho service-side model configuration

Honcho's models are **not** in the Hermes client config. `~/.hermes/honcho.json` holds only
peer identity, workspace, recall mode, dialectic cadence and reasoning level — it carries no
model field. Searching it for a model name proves nothing.

The models live in the **Honcho server container's environment**, as a set of
`*_MODEL_CONFIG__MODEL` variables. Read them from the running container:

```bash
ssh <gateway-host> 'docker inspect honcho-api-1 \
  --format "{{range .Config.Env}}{{println .}}{{end}}" \
  | grep -E "MODEL_CONFIG__" | sort'
```

The deriver runs as a separate container (`honcho-deriver-1`) and carries the same variable
set, so check both when the deriver's behaviour differs from the API's.

## Env-var namespace

Every Honcho function that calls an LLM has its own variable. `MODEL_CONFIG__MODEL` names the
**gateway alias**, not an upstream — resolve it through the gateway's model list (layer L3).

| Variable | Honcho function | Typical alias |
|---|---|---|
| `SUMMARY_MODEL_CONFIG__MODEL` | conversation summary | `honcho-chat` |
| `DIALECTIC_LEVELS__minimal__MODEL_CONFIG__MODEL` | dialectic, cheapest tier | `honcho-chat` |
| `DIALECTIC_LEVELS__low__MODEL_CONFIG__MODEL` | dialectic, low tier | `honcho-chat` |
| `DIALECTIC_LEVELS__medium__MODEL_CONFIG__MODEL` | dialectic, medium tier | `honcho-chat` |
| `DIALECTIC_LEVELS__high__MODEL_CONFIG__MODEL` | dialectic, high tier | `honcho-chat` |
| `DIALECTIC_LEVELS__max__MODEL_CONFIG__MODEL` | dialectic, most expensive tier | `honcho-chat` |
| `DREAM_INDUCTION_MODEL_CONFIG__MODEL` | dream induction | `honcho-chat` |
| `DREAM_DEDUCTION_MODEL_CONFIG__MODEL` | dream deduction | `honcho-chat` |
| `DERIVER_MODEL_CONFIG__MODEL` | structured extraction (json_schema) | `honcho-deriver` |
| `EMBEDDING_MODEL_CONFIG__MODEL` | vector embeddings | `honcho-embed` |

Sibling variables worth reading in the same pass:

- `*_OVERRIDES__BASE_URL` — where that function's requests are sent. A value pointing at a
  compression proxy means the request is forwarded to the gateway unchanged; the alias still
  resolves there, so the proxy is not a model boundary.- `*_TRANSPORT` — the client library used (`openai` means an OpenAI-compatible HTTP call).
- `*_OVERRIDES__API_KEY` — the credential presented to the gateway.

**By default every Honcho function points at one shared gateway location, so they all bill to
that location's key.** All the `*_MODEL_CONFIG__OVERRIDES__BASE_URL` values are the same URL (the
reverse proxy's shared service location). That location injects a fixed `Authorization` header,
so **Honcho's chat/dialectic/dream spend is recorded under the key the location injects, not
under a Honcho-specific virtual key**.

**The fix is a dedicated proxy location, not a Honcho setting.** Point every Honcho base URL at a
Honcho-only path that injects the `honcho` key:

```nginx
location /litellm/honcho/ {
    proxy_set_header Authorization "";
    proxy_set_header Authorization "Bearer <honcho key>";
    rewrite ^/litellm/honcho/[^/]+/(.*)$ /$1 break;   # strip slot, keep /v1/...
    proxy_pass http://litellm:4000;                    # no trailing slash
}
```

Then per slot in the Honcho `.env`, set `*_OVERRIDES__BASE_URL=http://nginx/litellm/honcho/<slot>/v1/`
(embedding uses `.../honcho/embed/` with no `v1`). Recreate `api` **and** `deriver`
(`docker compose up -d api deriver`) — `.env` changes do not reach a running container. Verify
from inside the container, not from the file: `docker inspect honcho-api-1` and grep the
`*_OVERRIDES__BASE_URL` values.

The `<slot>` path segment buys per-function **call counts** from the proxy access log with zero
gateway changes (see `audit-body.md` §4d); the honcho key buys **spend isolation**. Both are
wanted: without the key, Honcho and the agent share one bill; without the slot segment, every
function still collapses into one alias in the spend log.

Embeddings are the one function that already goes somewhere else:`honcho-embed` traffic
historically showed under a separate key while all of Honcho's chat spend sat on the agent's key —
that separate key is the `honcho` key, and matching its sha256 prefix against the spend log's
`api_key` is how you confirm the mapping without printing the secret.

**Every dialectic tier and both dream functions share one alias.** Pointing that alias at a
different upstream moves the whole dialectic and dream surface at once — there is no per-tier
model override at the client.

## Aliases and their gateway-side fallbacks

The gateway owns the alias definitions and their fallbacks; Honcho only names the alias.

- `honcho-embed` -> fallback `honcho-embed-fallback` (an embedding model, not a chat model).
- `honcho-deriver` -> fallback `honcho-chat`.

The deriver fallback matters: when the deriver's own deployments fail, the request lands on
`honcho-chat`. If `honcho-chat` is the alias you are trying to retire, the deriver still routes
into it on failure even after the deriver's own upstream is changed.

## Reading the current effective models

Do not stop at the alias. Two checks, in order:

1. **Registered deployments** — `GET /model/info` on the gateway, grouped by `model_name`.
   A duplicated `model_name` in the gateway YAML registers only one deployment, so the alias
   may resolve to a different upstream than the YAML's first entry suggests.
2. **Spend log** — `LiteLLM_SpendLogs` grouped by `model_group` and `model`. This is the
   traffic that actually ran.

```sql
select "model_group" as alias, "model" as upstream, count(*) as calls,
       max("startTime") as last_seen
from "LiteLLM_SpendLogs"
where "model_group" like 'honcho%'
group by 1,2 order by calls desc;
```

## Confirming a provider is fully removed ("Honcho no longer touches X")

Three checks, and **all three** must pass before saying "fully decoupled":

1. **Effective container env** — `docker inspect honcho-api-1 honcho-deriver-1 | grep -i <provider>`.
   Must be 0 hits. This is the only layer that reflects what the process actually does; the `.env`
   file may already be correct while the running container still holds the old values.
2. **`.env` uncommented lines** — legacy provider blocks are kept as comments, so a bare
   `grep -i deepseek .env` returns a dozen hits that are all dead. Count only live lines:

   ```bash
   grep -in "deepseek" .env | grep -v "^\s*[0-9]*:#" || echo "all commented"
   ```

   Reporting the raw hit count as evidence of a remaining dependency is a false positive.
3. **The gateway's fallback chain, walked to the end.** The service config being clean only proves
   it no longer *points at* the provider. A chain like
   `honcho-chat -> stepfun -> deepseek-v4-flash -> free` still lands on DeepSeek on a double
   failure. Read each hop:

   ```bash
   for g in honcho-chat stepfun deepseek-v4-flash; do
     curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:4000/fallback/$g; echo
   done
   ```

   The honest verdict has three outcomes, not two: **fully decoupled** (no hop reaches it) /
   **config-clean but reachable as a second-order fallback** (state the chain) / **still pointed
   at it**. Claiming the first when the second is true is the failure mode.

Note that hop 3 is global, not Honcho-specific: changing `stepfun`'s fallback to remove DeepSeek
changes it for every group that falls through `stepfun`. Say so before proposing the edit.

## Scheduled automation: what runs by itself, and when it spends

"Which automated tasks does Honcho run?" is answerable from the source, not the `.env` — the
cadence knobs are **source defaults** unless explicitly overridden, and most deployments never
override them. All three schedulers live inside `honcho-deriver` (entrypoint
`python -m src.deriver`, a `QueueManager` that instantiates them); `honcho-api` runs no timers.

Read the defaults here: `src/config.py` (`DeriverSettings` / `DreamSettings` /
`VectorStoreSettings`) and the intervals in `src/reconciler/scheduler.py`.

| Task | Cadence / gate | Calls an LLM? |
|---|---|---|
| Deriver queue consumer | polls every 1s, backs off to 30s when idle (`WORKERS=1`) | yes — per new message |
| **Dream** | new explicit docs ≥ `DOCUMENT_THRESHOLD` (**50**) **and** ≥ `MIN_HOURS_BETWEEN_DREAMS` (**8h**) since last, **then waits `IDLE_TIMEOUT_MINUTES` (60) of idle** | yes — heavily |
| `sync_vectors` (reconciler) | every `RECONCILIATION_INTERVAL_SECONDS` (**300s**) | no |
| `cleanup_queue` (reconciler) | every 12h (hardcoded in `scheduler.py`) | no |

Dialectic is **not** a Honcho timer — the client drives it (`honcho.json`'s `dialecticCadence`,
`dialecticReasoningLevel`). That is the daytime spend; dream is the overnight spend.

**The idle gate is why the cost lands at 02:00, not at noon.** Dream waits for 60 minutes of
quiet. While the user is awake the condition never holds, so the pending dream accumulates and
fires the moment the house goes quiet. A night window showing several times the daytime call
rate is this gate working as designed — not a leak. Confirm it happened by counting the dream
products rather than reading logs (which may be gone):

```sql
select level, count(*), to_char(max(created_at),'MM-DD HH24:MI') latest
from documents where level in ('deductive','inductive') group by 1;
```

`deductive` / `inductive` documents are written **only** by dream, so their timestamps are the
dream run times, and their daily counts are the dream cadence. `explicit` docs are the deriver's
output and form dream's input pool.

**Dream cost rises monotonically over a long-lived deployment.** The input pool is every
`explicit` doc ever written (never pruned), so the same dream schedule reads more history each
month. When a long-running instance "suddenly got expensive" with an unchanged config, measure
the pool before suspecting drift:

```sql
select level, count(*) from documents group by 1 order by 2 desc;
```

Levers, in order of bluntness: raise `DOCUMENT_THRESHOLD` (fewer dreams), lower
`IDLE_TIMEOUT_MINUTES` (dream during the day instead of batching overnight), or point the two
`DREAM_*_MODEL_CONFIG__MODEL` aliases at a cheaper upstream. Note the last one is **not**
per-tier — both dream functions share whichever alias you name, and that same alias also serves
summary and all five dialectic tiers.

## Pitfalls

- **Do not read the Honcho client config to answer "what model does Honcho use".** It has no
  model field; the answer is in the server container's env.
- **One alias, many Honcho functions.** A verdict about `honcho-chat` is a verdict about
  summary + all five dialectic tiers + both dream functions at once.
- **The deriver falls back into the chat alias**, so a chat-alias change is not complete until
  the deriver's own deployments are healthy.
- **Check both the API and deriver containers.** They carry the same variable names but can hold
  different values, and the deriver's job (json_schema output) is stricter than chat's.
