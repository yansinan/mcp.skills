---
name: llm-model-usage-audit
description: "Use when asked which model a slot or service actually uses."
version: 1.0.0
author: Hermes Agent
license: MIT
tags: [litellm, gateway, audit, model, alias, spend-logs, honcho, fleet]
metadata:
  hermes:
    tags: [litellm, gateway, audit, model, alias, spend-logs, honcho, fleet]
    related_skills: [llm-gateway-routing-debug, llm-gateway-upgrade, hermes-agent, hermes-moa-advisor-mode]
---

# LLM Model Usage Audit

Answer one question with evidence: **which upstream model actually serves each configured slot?**

"Is this slot still on deepseek?", "what is Honcho really running on?", "does my fallback ever
fire?", "list every model in use" are all this same task. The deliverable is an inventory with
a verdict per line — not a plan, not a guess.

## When to Use

- The user asks which model a named slot, service, or agent is actually using.
- The user asks what is *still* on a provider they are trying to retire.
- A config change to a model must be justified by current traffic, not by assumption.
- A model's cost, latency, or behaviour must be attributed to the upstream that served it.

## The layer ladder

A configured name is never the upstream. Resolve in this order and report each line with the
layer it came from — the same model name can mean different things at different layers.

| Layer | Where | What it gives |
|---|---|---|
| L1 consumer config | the consumer's own config file | slot -> alias name (e.g. `minimax`) |
| L2 service config | the *service's* container/service config | service slot -> alias name |
| L3 gateway alias | gateway model list | alias -> upstream model id (e.g. `minimax/MiniMax-M3.1-Flash`) |
| L4 runtime truth | gateway `/model/info` + spend logs | which upstream actually served traffic |

**L4 is the only layer that states a fact.** L1–L3 state intent. An inventory that stops at L1
answers the wrong question: it reports the names a human typed, not the models that ran.

## Procedure

### 1. Enumerate every consumer slot (L1)

For a Hermes agent, the slots that pick a model are **not only** `auxiliary.*`:

- `auxiliary.<slot>` — vision, compression, curator, mcp, approval, title_generation, web_extract, …
- `model.default` — the main model
- `fallback_providers[]` — the fallback chain
- `moa.presets.*.reference_models[]` — MoA advisors
- `moa.presets.*.aggregator` — the MoA executor

Miss any one and the answer is wrong: an audit of `auxiliary.*` alone reports "nothing uses
deepseek" while the MoA advisor and the global fallback both run on it.

Read the config; do not trust a prior summary of it. `hermes config get auxiliary` is the
supported read path for `~/.hermes/config.yaml` (see `hermes-agent`), and a plain YAML parse of
the file is fine for enumeration.

### 2. Read the service-side config for every non-Hermes consumer (L2)

A consumer that is not the agent you are running has its own configuration, often in a
container env block rather than a file on your host. Get it from the service itself, not from
your own agent's config:

```bash
ssh <gateway-host> 'docker inspect <container> --format "{{range .Config.Env}}{{println .}}{{end}}" | grep -iE "model|base_url"'
```

A memory/knowledge service is the usual case: its client-side config file holds only peer,
workspace and recall settings and carries **no model field at all**, so searching it for a
model name is a dead end. The model names live in the service's own env namespace. See
`references/honcho-service-model-config.md` for the Honcho env-var map.

### 3. Resolve aliases to upstreams (L3)

Read the gateway's model list on the gateway host and map `model_name` -> `litellm_params.model`:

```bash
ssh <gateway-host> 'grep -n -A14 "model_name: <alias>" ~/workspace/liteLLM.docker/config.yaml'
```

Record **both** the alias and the upstream for every slot — the upstream is what the question
is really about.

### 4. Establish runtime truth (L4)

**Registered deployments.** `GET /model/info` (decrypted) is the router's actual state.

**What actually served traffic.** The gateway's own spend log is the record of record:

```sql
select "model_group" as alias, "model" as upstream, count(*) as calls,
       max("startTime") as last_seen
from "LiteLLM_SpendLogs" group by 1,2 order by calls desc;
```

`model_group` is the alias that was requested; `model` is the upstream that answered. Group by
**both** — one alias can be served by several upstreams over time, and a group alias alone hides
which upstream is live. Attribute traffic to a consumer by grouping on `api_key` as well.

**Resolve each group's live fallback rules.** A group's *configured* upstream is not the model that
is answering right now: when the primary is quota-capped, the fallback carries every request and
the spend log shows the fallback's upstream under the group's name. Read them, do not infer them:

```bash
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:4000/fallback/<alias>
```

Report a degraded slot as **"primary <X>, currently served by <Y> via fallback"** — reporting only
the configured primary states intent and overstates migration progress, which is the exact error an
audit exists to prevent.

**Prove the cause with the provider's own quota endpoint.** "Served by the fallback" is a symptom;
the budget is usually the reason, and the vendor's quota passthrough says so without guessing. A
gateway often exposes one per vendor; read it directly rather than inferring from the error:

```bash
curl -s '<gateway>/quota/<vendor>'    # e.g. {"...remaining_percent":0, "status":2}
```

`remaining_percent: 0` with a reset clock is what turns "this alias serves deepseek" into "this
alias is MiniMax but its window is exhausted, resetting in N minutes". State both the configured
upstream and the temporary fallback, and name the reset time — an exhausted-window fallback is not
a misconfiguration and does not need a config edit.


Run `scripts/spend_log_alias_audit.sh` on the gateway host for both halves in one shot. It reads
the master key from the `LITELLM_MASTER_KEY` environment variable, so export that variable on
the gateway host first (the gateway's own env file holds it, quoted).

### 5. Report

Per slot: the configured alias, the resolved upstream, the runtime-verified upstream, call
count and last-seen time. Then a verdict list — the slots that are still on the provider the
user wants retired — and a separate list of anomalies found along the way.

Say plainly when a slot has **zero** calls: a configured slot with no traffic is not
"using" a provider, and reporting it as such overstates the exposure.

## Pitfalls

- **A duplicated `model_name` in the gateway model list registers only ONE deployment.** LiteLLM
  keys router targets by group name, so a second YAML entry under the same name never becomes a
  target — the YAML reads like two-upstream redundancy that does not exist at runtime. Count
  deployments in `/model/info`, never entries in the YAML.
- **The gateway YAML is intent; the router is truth.** A config edit does not reach the running
  router without an apply or a restart, so the file can describe a group the router never had. The
  reverse also holds: a *DB* row is not truth either when `config.yaml` declares the same
  `router_settings` key — the file owns the key and the DB value is ignored forever. See
  `llm-gateway-routing-debug` for the ownership rule and the `/fallback` read path.
- **"Migrated" must mean served-by, not pointed-at.** A slot whose alias resolves to the new
  upstream but whose primary is quota-capped is still running on the old model through the
  fallback. Check `/fallback/<alias>` plus the spend log before reporting a slot as moved, or the
  audit certifies a migration that never happened.
- **A credential-backed deployment can fail to register and retry forever.** Entries using
  `litellm_credential_name: <name>` and DB-stored rows whose model string lacks a provider
  prefix are rejected at upsert, and the router retries on a timer — the log then fills with the
  same error every 30 seconds. Symptom: a group whose traffic all lands on one upstream while
  the YAML lists two, plus a repeating upsert error naming a model with no provider prefix.
- **`/v1/models` lists aliases only and can never show the upstream.** Use `/model/info` for
  deployments and the spend log for what answered.
- **Run gateway SQL from a file, never as a quoted one-liner through SSH.** Nested quoting
  mangles the SQL into syntax errors (a `%s` placeholder survives as literal `%s`). Write the
  query locally, `scp` it, `docker cp` it into the database container, then `psql -f`.
- **The gateway database role is the compose `POSTGRES_USER`,** not `postgres` and not the
  database name. Read it from the compose file or the container env.
- **The master key in the gateway env file may be quoted and may not look like a key.** Strip
  the quotes before using it; a mangled key returns an auth error that reads like "no models
  configured".
- **A consumer's own config file may hold no model fields at all.** For a memory service the
  client config carries peer/workspace settings only; the models live in the service container's
  env. Searching the client config for a model name proves nothing.
- **Attribute by alias *and* upstream *and* api key together.** Alias alone cannot separate two
  upstreams behind the same group; api key alone cannot tell a fallback from the primary.
- **Read the gateway's own record, never the model's self-report.** Models invent identities and
  the response `model` field is the group name, not the upstream.
- **A passthrough proxy layer is not a model boundary.** A compression proxy in front of the
  gateway forwards the same alias, so "the slot points at proxy X" says nothing about which model
  served it — resolve through to L4.

## Support files

- `scripts/spend_log_alias_audit.sh` — run ON the gateway host: prints registered deployments per
  alias from `/model/info`, then alias/upstream call counts and last-seen from the spend log.
  Takes optional `[days]` and `[alias_pattern]` arguments.
- `references/honcho-service-model-config.md` — the Honcho env-var namespace (which variable
  controls which Honcho function), how to read the current values, and how its aliases reach the
  gateway.
