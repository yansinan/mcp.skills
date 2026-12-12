# Honcho configuration reference

Knob tables by feature. Re-verify against the running image before relying on a default.

---

## Model config block (identical shape everywhere)

Every feature accepts:

```
<FEATURE>_MODEL_CONFIG__TRANSPORT          openai | anthropic | gemini
<FEATURE>_MODEL_CONFIG__MODEL              provider-qualified model id
<FEATURE>_MODEL_CONFIG__OVERRIDES__BASE_URL
<FEATURE>_MODEL_CONFIG__OVERRIDES__API_KEY
<FEATURE>_MODEL_CONFIG__TEMPERATURE
<FEATURE>_MODEL_CONFIG__MAX_OUTPUT_TOKENS
<FEATURE>_MODEL_CONFIG__THINKING_EFFORT        (OpenAI reasoning models)
<FEATURE>_MODEL_CONFIG__THINKING_BUDGET_TOKENS (Anthropic / Gemini)
<FEATURE>_MODEL_CONFIG__STRUCTURED_OUTPUT_MODE (deriver, openai transport only)
<FEATURE>_MODEL_CONFIG__PROVIDER_PARAMS__*     arbitrary provider kwargs
<FEATURE>_MODEL_CONFIG__FALLBACK__TRANSPORT / __MODEL
```

`PROVIDER_PARAMS` escape hatches forwarded to the transport: `extra_body`, `extra_headers`,
`extra_query`. Merge is shallow and operator-wins. Gemini folds `extra_body` into
`GenerateContentConfig`, so an OpenAI-shaped body generally will not transfer unchanged.

Useful trick: give the deriver and dreamer a longer `timeout` than synchronous chat paths.
Value must be a positive finite number of seconds or startup fails naming the offending path.

### Transport → key env

| transport | connects to | key |
|---|---|---|
| `openai` | OpenAI or any OpenAI-compatible (LiteLLM, OpenRouter, vLLM, Ollama, Together) | `LLM_OPENAI_API_KEY` |
| `anthropic` | Claude direct | `LLM_ANTHROPIC_API_KEY` |
| `gemini` | Gemini direct | `LLM_GEMINI_API_KEY` |

Startup warns when a non-empty `LLM_{TRANSPORT}_API_KEY` exists but no workload uses that
transport — it logs the setting name, never the value, and does not block startup.

### LLM (global call budgets — prefix `LLM_`)

These are not per-feature; they cap bytes/tokens across every model call. They live in
`LLMSettings`, not in a feature section, so the env name is `LLM_<KEY>`:

| Setting | Default | Note |
|---|---|---|
| `LLM_DEFAULT_MAX_TOKENS` | `2500` | fallback completion cap when a feature does not set one |
| `LLM_MAX_TOOL_OUTPUT_CHARS` | `10000` | truncates every tool result (search hits, error text) before it enters the prompt — see cost-tuning for the ~3–12% real effect of halving it |
| `LLM_MAX_MESSAGE_CONTENT_CHARS` | `2000` | caps a single message preview inside tool results |

Gotcha: the env var is `LLM_MAX_TOOL_OUTPUT_CHARS`, **not** `MAX_TOOL_OUTPUT_CHARS`. Dropping the
`LLM_` prefix sets nothing and does not warn.

---

## Deriver

See `automation-loops.md`. Plus:

| Setting | Default |
|---|---|
| `DERIVER_MAX_CUSTOM_INSTRUCTIONS_TOKENS` | `2000` |
| `DERIVER_LOG_OBSERVATIONS` | `false` |
| `DERIVER_WORKING_REPRESENTATION_MAX_OBSERVATIONS` | `100` |

---

## Dialectic

Per-level knobs: `DIALECTIC_LEVELS__<level>__MAX_TOOL_ITERATIONS`,
`__MAX_OUTPUT_TOKENS`, `__TOOL_CHOICE` (`auto`/`any`/named), plus the model config block.

Constraint: `MAX_OUTPUT_TOKENS` must exceed `THINKING_BUDGET_TOKENS`; for Anthropic thinking,
budget must be ≥ 1024 or omitted/0.

---

## Summary

| Setting | Default |
|---|---|
| `SUMMARY_ENABLED` | `true` |
| `SUMMARY_MESSAGES_PER_SHORT_SUMMARY` | `20` |
| `SUMMARY_MESSAGES_PER_LONG_SUMMARY` | `60` |
| `SUMMARY_MAX_TOKENS_SHORT` | `1000` |
| `SUMMARY_MAX_TOKENS_LONG` | `4000` |
| `SUMMARY_MAX_INPUT_TOKENS` | ≥ 2× larger output cap |

`MODEL_CONFIG__MAX_OUTPUT_TOKENS` acts as a ceiling: startup fails if either summary cap
exceeds it. Prompt targets ~60% of the cap so a summary can finish rather than be clipped.
Longest messages are dropped (with a log warning) when the input budget is exceeded.

---

## Dream

See `automation-loops.md` for the full table and trigger logic.

Optional surprisal subsystem (`DREAM_SURPRISAL__ENABLED=true`) needs an extra build arg
(`INSTALL_SURPRISAL=true`) — source builds only, not the published image.

---

## Embeddings

Separate client, separate config block (`EMBEDDING_MODEL_CONFIG__*`).

| Setting | Default / note |
|---|---|
| `EMBEDDING_VECTOR_DIMENSIONS` | single source of truth; **immutable per deployment** |
| `EMBEDDING_MODEL_CONFIG__MAX_BATCH_SIZE` | `2048` OpenAI; Gemini `100`; DashScope `text-embedding-v4` limit is `10` |
| `EMBEDDING_MODEL_CONFIG__TIMEOUT` | seconds, optional |
| `EMBEDDING_MODEL_CONFIG__DIMENSIONS_MODE` | `auto` / `always` / `never` |
| `EMBEDDING_MODEL_CONFIG__ENCODING_FORMAT_MODE` | `auto` / `float` / `base64` |

- `DIMENSIONS_MODE=auto` forwards `dimensions=` only when `EMBEDDING_VECTOR_DIMENSIONS` was
explicitly set and the model is not known-rejecting. Use `always` for self-hosted
OpenAI-compatible providers that require it; `never` to opt out.
- `ENCODING_FORMAT_MODE=auto` sends base64 to real OpenAI, float elsewhere. base64 is ~3.6×
smaller on the wire. Both decode identically — switching needs no re-embedding.
- **Changing dim on a populated deployment is not supported in place.** Stand up a new
deployment and migrate out-of-band.
- `VECTOR_STORE_DIMENSIONS` is deprecated; setting it warns and is ignored.

---

## Vector store

| Setting | Default |
|---|---|
| `VECTOR_STORE_TYPE` | `pgvector` (also `turbopuffer`, `lancedb`, `chroma`) |
| `VECTOR_STORE_NAMESPACE` | `honcho` |
| `VECTOR_STORE_RECONCILIATION_INTERVAL_SECONDS` | `300` |
| `VECTOR_STORE_MIGRATED` | `false` (dual-write/cutover flag) |

LanceDB and Chroma need optional build args / extras and are absent from the default image.
Chroma requires a separate server process — embedded persistence is rejected because API and
worker are separate processes.

---

## App / infra

| Setting | Default | Note |
|---|---|---|
| `LOG_LEVEL` | info | |
| `API_WORKERS` | `1` | each worker opens its own pool (10+20 conns by default) |
| `CACHE_ENABLED` | `false` dev / `true` prod compose | needs `CACHE_URL` |
| `AUTH_USE_AUTH` | `false` | if true, needs `AUTH_JWT_SECRET` from `scripts/generate_jwt_secret.py` |
| `METRICS_ENABLED` | `false` | `/metrics` on api:8000 and deriver:9090 |
| `SENTRY_ENABLED` | `false` | |
| `TELEMETRY_ENABLED` | `false` | CloudEvents + Langfuse export |
| `DB_CONNECTION_URI` | — | must use `postgresql+psycopg://` |
| `PAGINATION_COUNT_LIMIT` | `100000` | above it, `total` becomes limit+1 |

Migrations hold a session-level advisory lock → need a direct/session connection, not a
transaction pooler. A Supabase `:6543` port is rewritten to `:5432` automatically.

---

## Client-side (agent) knobs — not server config

These live in the agent's Honcho client config, not in the server. They determine the
observed cost profile:

- dialectic cadence (how often the agent asks Honcho to reason)
- reasoning level per query
- recall mode / search strategy
- session strategy
- observation mode

Changing server config will not change them.
