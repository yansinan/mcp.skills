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
  resolves there, so the proxy is not a model boundary.
- `*_TRANSPORT` — the client library used (`openai` means an OpenAI-compatible HTTP call).
- `*_OVERRIDES__API_KEY` — the credential presented to the gateway.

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

## Pitfalls

- **Do not read the Honcho client config to answer "what model does Honcho use".** It has no
  model field; the answer is in the server container's env.
- **One alias, many Honcho functions.** A verdict about `honcho-chat` is a verdict about
  summary + all five dialectic tiers + both dream functions at once.
- **The deriver falls back into the chat alias**, so a chat-alias change is not complete until
  the deriver's own deployments are healthy.
- **Check both the API and deriver containers.** They carry the same variable names but can hold
  different values, and the deriver's job (json_schema output) is stricter than chat's.
