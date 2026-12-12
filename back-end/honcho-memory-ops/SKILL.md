---
name: honcho-memory-ops
description: "Use when tuning, costing, or debugging self-hosted Honcho."
version: 1.0.0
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

**Cost concentrates in dream + dialectic, not in the reconciler.** See
`references/cost-tuning.md` before touching anything.

## Config precedence (highest wins)

1. Environment variables
2. `.env` file
3. `config.toml`
4. Built-in defaults

Naming: `{SECTION}_{KEY}`; nest with `__`.
`DIALECTIC_LEVELS__minimal__MODEL_CONFIG__TRANSPORT`, `DERIVER_MODEL_CONFIG__OVERRIDES__BASE_URL`.

Feature prefixes: `DERIVER_` `DIALECTIC_` `SUMMARY_` `DREAM_` `EMBEDDING_` `VECTOR_STORE_`
`AUTH_` `DB_` `CACHE_` `ORGANIZER_` (experimental).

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

## Diagnosing spend / activity

Honcho does not have a built-in per-feature cost meter. Attribute at the gateway:

1. Give Honcho its **own API key** on the gateway so its spend separates from other clients.
2. Give each slot its **own base URL** so proxy access logs show which slot called
   (e.g. `/honcho/dialectic-medium/`, `/honcho/dream-induction/`).
3. Group spend by `model_group` to split chat / deriver / embed.

See `references/cost-tuning.md` for the concrete gateway pattern and the tuning ladder.

## References

Calling this skill through mcpChores (LiteLLM MCP): `tools/call` returns SKILL.md only — pass
`{"file": "<name>.md"}` to read one of the files below.

- `references/automation-loops.md` — deriver / dream / summarizer / reconciler defaults + trigger logic
- `references/configuration-reference.md` — full env var tables per feature
- `references/cost-tuning.md` — where the money goes, tuning ladder, gateway attribution
