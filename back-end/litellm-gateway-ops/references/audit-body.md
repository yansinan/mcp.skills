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
    related_skills: [litellm-gateway-ops, hermes-agent, hermes-moa-advisor-mode]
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
`references/audit-honcho-service-model-config.md` for the Honcho env-var map.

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
which upstream is live.

**`api_key` attributes to an *entry point*, not to a consumer.** Grouping on `api_key` only works
when each consumer presents its own key. When a reverse proxy fronts the gateway and rewrites the
header per location — `proxy_set_header Authorization "";` followed by a fixed
`proxy_set_header Authorization "Bearer <key>";` — every consumer behind that location is billed
to that one key and the spend log cannot separate them. Read the topology before attributing:

```bash
grep -nE 'location /|proxy_set_header Authorization' <nginx site conf>
```

Two services sharing one location share one billed key; that is the normal case for a service
that reaches the gateway over the internal network. Attribute those by `model_group` instead, or
by a dedicated location/key if one exists.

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

### 4b. Rank by money, not by tokens

Token share and spend share diverge by an order of magnitude, and only spend answers "what is
costing me". In one measured week a memory service held **2.7% of all tokens but 24.9% of all
spend** — a small call count routed through an expensive path, while a free-tier group held most
of the tokens at zero cost. Compute both columns against the site total before concluding:

```sql
with a as (select sum("total_tokens") tok, sum("spend") spend
           from "LiteLLM_SpendLogs" where "startTime" > now() - interval '7 days'),
     h as (select sum("total_tokens") tok, sum("spend") spend
           from "LiteLLM_SpendLogs"
           where "model_group" like '<prefix>%' and "startTime" > now() - interval '7 days')
select a.*, h.*, round(100.0*h.tok/a.tok,1) pct_tok,
       round(100.0*h.spend/nullif(a.spend,0),1) pct_spend from a,h;
```

Then rank `model_group` by `spend` — not by call count — to find the real cost centre. Mean tokens
per call is the second signal: a group averaging far above its peers (e.g. ~21k tokens/call
against ~2k elsewhere) has oversized prompts, not excessive call volume, and the remedy is context
reduction rather than throttling.

### 4c. Split one alias into per-function aliases to get per-function attribution

When several service functions share one alias, the spend log can only report their sum. The
`messages` column in `LiteLLM_SpendLogs` is **empty** — request bodies are not persisted — so the
traffic cannot be reclassified after the fact either. The clean way to a per-function breakdown is
to give each function its own alias, all pointing at the *same* upstream:

- register N alias groups via `/model/new` (hot, no restart), identical `litellm_params`, only
  `model_name` differing;
- point each function's `*_MODEL_CONFIG__MODEL` at its own alias;
- re-read the spend log grouped by `model_group` — one row per function.

Additive and reversible (`/model/delete`), so it is safe to enable for a measurement window only.
Do this **before** tuning any cadence or reasoning-level knob: without per-function data those
knobs are guesses.

### 4d. Cheaper alternative: per-function proxy paths (no LiteLLM change at all)

When the consumer lets each function set its own base URL, you can get per-function attribution
**without touching the gateway** — give each function its own reverse-proxy sub-path and read the
proxy's access log. For a service whose functions are configured by
`*_MODEL_CONFIG__OVERRIDES__BASE_URL` (Honcho is the canonical case), this is strictly cheaper
than 4c: no `/model/new`, no alias churn, one nginx block plus a `sed` over `.env`.

```nginx
# /litellm/honcho/<slot>/v1/...  ->  gateway /v1/...
location /litellm/honcho/ {
    proxy_set_header Authorization "";
    proxy_set_header Authorization "Bearer <consumer-specific key>";
    rewrite ^/litellm/honcho/[^/]+/(.*)$ /$1 break;   # strip the slot segment
    proxy_pass http://litellm:4000;                    # NOTE: no trailing slash
}
```

- The `rewrite ... break` strips the slot name so the gateway still sees `/v1/chat/completions`.
  `proxy_pass` must have **no trailing slash** — with one, nginx replaces the whole URI instead
  of using the rewritten value, and every request 404s at the gateway.
- Each function's base URL becomes `http://<proxy>/litellm/<service>/<slot>/v1/`.
- A trailing-slash redirect (`location = /litellm/honcho { return 301 ...; }`) avoids the
  single-request 404 that a client gets when it omits the final slash.

Then count per slot straight from the access log — no SQL needed:

```bash
docker logs <proxy-container> --since 30m 2>&1 | grep -o "/litellm/<service>/[a-z-]*/" \
  | sort | uniq -c | sort -rn
```

This yields **call counts per function**, not tokens. Use it to find *which* function is noisy,
then reach for 4c only if you need per-function token/spend (the spend log still records the
alias, so path-level counts and alias-level cost are two different reports and both are useful).

Running both together is the intended end state: unique proxy path (per-function call volume)
+ consumer-specific key (isolates the whole service's spend from the agent's).

### Identifying which key a proxy location injects

The spend log's `api_key` column is the **sha256 of the raw key**, so you can prove a location's
key matches an expected alias without ever printing the secret:

```bash
printf %s "<raw key>" | sha256sum | cut -c1-12     # compare to left("api_key",12) in spend logs
```

Read the raw key from the consumer's env file, hash it, and match against
`LiteLLM_VerificationToken.key_alias` / spend-log prefixes. This is how you confirm "the location
I just edited really bills to the consumer's key, not the agent's".

### 4e. Time-window attribution: "who spent money between 09:00 and 12:00"

A window query is a different task from the weekly ranking, and the weekly #1 is usually *not*
the window's #1. Two extra dimensions matter and neither is `api_key`.

**Attribute by `user_agent` (who actually called).** One gateway key routinely carries several
callers — the agent, a CLI harness, a probe script, a memory service — and `api_key` +
`model_group` only give their sum. The caller identity lives in the spend-log `metadata` JSON:

```sql
select coalesce(left("metadata"->>'user_agent', 45), '(none)') as caller,
       count(*) calls, sum("total_tokens") tok, round(sum("spend")::numeric,4) spend
from "LiteLLM_SpendLogs"
where "startTime" >= '<utc_start>' and "startTime" < '<utc_end>'
group by 1 order by tok desc nulls last;
```

Useful neighbours in the same JSON: `actor_agent_id` (which agent instance), `requester_ip_address`
(which host/container), `user_api_key_alias` (key name), `original_model_group` (alias before
any alias resolution). A user_agent like `AsyncOpenAI/Python 2.36.0` is just the SDK default —
cross it with `model_group` to identify the real service.

**Bucket by hour before concluding.** The same window often contains several unrelated workloads
back to back. Grouping the whole window hides that:

```sql
select to_char("startTime" + interval '8 hours','HH24:00') local_hour,   -- +offset for local
       coalesce(left("metadata"->>'user_agent',24),'(none)') caller,
       count(*) calls, sum("total_tokens") tok, round(sum("spend")::numeric,4) spend
from "LiteLLM_SpendLogs"
where "startTime" >= '<utc_start>' and "startTime" < '<utc_end>'
group by 1,2 having sum("total_tokens") > 0 or sum("spend") > 0 order by 1, 4 desc;
```

A single overnight window resolved into three distinct spenders this way: a memory service's
scheduled batch (~$0.94 over ~2h), a leftover model-selection probe script (~$0.63 over 27 min),
and a long-context CLI session (1.2G tokens but ~$0.36, because most of it rode free upstreams).
Reporting only the window total would have blamed the wrong one.

**Token count and spend can point at different culprits — always rank both.** A CLI session can
show 10x the tokens of everything else while costing a tenth, when its traffic mostly hits free
upstreams (`openai/deepseek-flash`, `qwen auto` at $0). Conversely a low-call, high-priced path
can dominate spend. "Who consumed" needs both columns side by side, per caller.

**Empty-UA zero-token rows are passthrough noise, not consumption.** Rows with `total_tokens = 0`,
`model = 'unknown'`, `call_type = 'pass_through_endpoint'` are proxy health/probe traffic — they
inflate call counts by hundreds per hour and cost nothing. Exclude them
(`having sum("total_tokens") > 0`) before computing shares, or call volume looks alarming.

**A `probe-*` (or similarly named) test group that no longer exists in the model table is a
finished experiment, not an active consumer.** Confirm with
`select model_name, count(*) from "LiteLLM_ProxyModelTable" where model_name like 'probe%' group by 1`
— zero rows means the spend is historical residue and cannot recur.

### 4f. Failure evidence: "were there model-access failures in window X"

Answering this needs the *right* table — the obvious ones are traps.

**SpendLogs carries a `status` column, but its values are text, not HTTP codes.**

```sql
select coalesce(nullif("status",''),'(empty)') st, count(*) n
from "LiteLLM_SpendLogs" group by 1 order by 2 desc;
```

Expect `success` / `failure`. A filter written as `"status" not like '2%'` matches everything
(including `success`) because the column is not numeric — write `"status" = 'failure'` explicitly.
Successful requests dominate the table, so "zero `failure` rows in the window" is a real signal.

**`LiteLLM_ErrorLogs` can exist with a full schema and still be empty forever.** It has
`request_id / startTime / model_group / exception_type / exception_string / status_code` and looks
authoritative, but if nothing ever wrote to it, `count(*) = 0` means *logging is off*, not *no
errors*. Confirm before trusting it:

```sql
select min("startTime")::text, max("startTime")::text, count(*) from "LiteLLM_ErrorLogs";
```

All-NULL with count 0 → switch to the tables below and say the source was unavailable.

**`LiteLLM_DailyGatewayFailedRequests` is the populated failure counter** — one row per
(date, category, route, status_code) with a `failed_requests` tally:

```sql
select * from "LiteLLM_DailyGatewayFailedRequests" order by 1 desc limit 10;
```

Read it for what *type* of failure it was: `401`/`403` = auth/key routing, `404` = wrong route or
deleted group, `400` = bad payload, `5xx` = upstream failure. A handful of 401/404 in a window is
typically probe/auth noise, **not** model-access failure — say which before calling the window
"healthy" or "failing".

**Container logs have a hard retention floor and it is usually the last restart.**

```bash
docker logs <container> --timestamps 2>&1 | head -1 | cut -c1-30   # earliest line available
```

If that timestamp is today's container start, yesterday's logs do not exist — a `docker compose up -d`
for an unrelated env change destroys them. `--since/--until <iso>` then returns nothing and
`grep -c error` prints `0`, which is **not** evidence of zero errors. Say the log window was lost
and fall back to the SQL sources above.

**State the boundary of the evidence.** Spend log + gateway failure counters prove *"the request
reached the gateway and the model returned / did not"*. They cannot prove whether the consumer's
internal logic (parsing, DB write, queue ack) succeeded. If the question is "did the service
break", and its own logs are gone, say so rather than implying a clean bill of health.

**Prevention beats forensics.** For any service whose history you may need to query, mount a log
file with rotation instead of relying on docker's json-file driver:

```yaml
logging:
  driver: json-file
  options: { max-size: "10m", max-file: "3" }
```

Caps growth but **does not survive recreation**; only a bind-mounted file does. And note the
rotation options only take effect after the next `up -d`, so the container currently running
keeps unbounded logs until then.

### 4g. Backfilling a missing price (a group that bills at $0)

A `$0.00` line on a high-volume group means **no price is configured**, not that the provider is
free. Fix the measurement before drawing any cost conclusion, or every later comparison — before
vs after a tuning change, one group vs another — is meaningless.

**`model_info` is plaintext JSONB; only `litellm_params` is encrypted.** The salt key seals the
latter alone. So price fields can be written with a direct SQL `UPDATE` on
`"LiteLLM_ProxyModelTable".model_info` — no API call, no restart:

```sql
-- back up first: this is the only record of the prior state
create table _model_info_backup_<tag> as
select model_id, model_name, model_info from "LiteLLM_ProxyModelTable" where <targets>;

update "LiteLLM_ProxyModelTable"
set model_info = coalesce(model_info,'{}'::jsonb)
                 || '{"input_cost_per_token": <usd/token>,
                      "output_cost_per_token": <usd/token>}'::jsonb
where model_id = '<uuid>';
```

Target by `model_id`, never `model_name`: several groups can point at the same upstream, and only
the deployments whose `litellm_params->>'model'` is the unpriced one need the fix. Do **not** use
`/model/update` — it refuses config-owned models and has dropped the deployment on failure.

**LiteLLM prices in USD per token and cannot express time-of-day rates.** When the provider bills
in CNY with peak/off-peak tiers, collapse it to one weighted number from the *observed* call-time
distribution, not from the sticker price:

```sql
with t as (
  select "startTime" + interval '8 hours' as local_ts, "prompt_tokens", "completion_tokens"
  from "LiteLLM_SpendLogs"
  where "model" = '<upstream>' and "startTime" > now() - interval '30 days'
), c as (
  select *, case when extract(isodow from local_ts) between 1 and 5
                  and ((local_ts::time >= '09:00' and local_ts::time < '12:00')
                    or (local_ts::time >= '14:00' and local_ts::time < '18:00'))
             then true else false end as is_peak
  from t
)
select case when is_peak then 'peak' else 'offpeak' end, count(*),
       sum("prompt_tokens"), sum("completion_tokens")
from c group by 1;
```

Weight prompt and completion **separately** — their peak shares genuinely differ, and an overnight
batch can be ~99% off-peak on input while its output volume lands in business hours. Convert with a
live FX rate and state the basis (weights + rate + source) wherever the number is recorded; a
weighted price is an estimate, and the weights are what make it auditable later.

**A subscription plan has two valid prices, and they answer different questions — pick by ask.**
Allowance plans (a Token/Credit plan that deducts per call by converting the call's list-rate
cost into Credits) can be priced two ways:

| Semantic | Price | "spend" then means | Use when |
|---|---|---|---|
| list-rate equivalent | the provider's pay-as-you-go rate | allowance consumed | ask is "how fast is the quota draining" |
| cash amortised | `plan_price × allocation / monthly_credits`, per Credit | money actually paid | ask is "what does this cost me / 报销" |

**Establish which billing regime the plan is on before computing anything.** The same Chinese
provider sells the *same* plan name on a domestic and an international platform with different
currencies, different Credit conversions, and different tier tables. Reading the wrong platform's
docs produced a figure ~27× too high in one pass (a domestic `¥1 = 1M Credits` conversion applied
to an overseas plan whose real rate was `$1 ≈ 7M Credits`). Confirm from the platform the API key
was issued on — check the plan/pricing page for that platform's own docs domain, not the vendor's
home site — and state the conversion rate you used alongside the number.

**Credits, not tokens, are the unit that matters — derive cash per Credit, then per token.**

```
cash_per_credit = plan_price_usd × allocation / monthly_credit_allowance
credits_per_token = tokens(M) × list_rate(usd/M) / 1e6 × credits_per_usd
token_price_usd  = credits_per_token × cash_per_credit × peak_weight
```

`allocation` is the share of the subscription to attribute to this consumer — the user states it
(e.g. "报销按 90%"), do not invent it. `peak_weight` is the observed-traffic-weighted peak
multiplier from the query above, because these plans commonly deduct **2× Credits** in business
hours and LiteLLM cannot express a time-of-day rate.

**Always cross-check consumed Credits against the monthly allowance — the sticker price may not be
the real outlay.** If 30-day usage works out to N × the monthly allowance (e.g. 9.2G Credits used
against a 1.6G plan = 5.8 months' worth), the user is either buying booster packs or being
downgraded at the cap; the effective monthly cost is then far above the headline plan price. Report
that ratio — it is often the single most actionable number in the whole audit, and it is invisible
if you only report a per-token price.

**Say which semantic you wrote.** A five-figure "spend" on a $9.99 subscription reads as money that
was never charged; a near-zero "spend" on a fixed-fee plan reads as free when the fee is real.
Whichever you pick, name it in the report and in the SQL comment.

**Verify via `/model/info`, then via a SECOND real call.** The router caches `model_info`, so
re-read the deployment rather than trusting the `UPDATE`. Expect a confusing intermediate state
where `/model/info` already reports the new numbers while a call issued in the same minute still
books the **old** price — the first post-write request can land before the cache turns over. So:
fire one warm-up call, wait, fire a **second** call, and verify against the second one's spend row.
Confirm the arithmetic explicitly (`prompt_tokens × in_price + completion_tokens × out_price`
should equal the recorded `spend` to the digit); that is the only proof the router is using your
numbers rather than a stale copy. Spend rows also flush asynchronously (~20–30 s) — poll instead of
concluding the price did not take.

**Do not compare `usd_per_1M_tokens` across groups with different prompt/completion ratios.** Two
groups pointing at the *same* upstream can show a 5× difference in blended unit price purely
because one is prompt-heavy and the other generates more output (a memory service at ~3.7%
completion against an agent at ~1.2%). Before calling a group "expensive per token", check whether
the gap is price or shape — otherwise you tune the wrong lever.

**`cache_hit` is unreliable, so input prices at the miss rate.** The column reads `false`/`null`
even on workloads that clearly enjoy prefix caching. A backfilled figure is therefore an *upper
bound* on the input side; say so when the magnitude matters.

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
  upstreams behind the same group; api key alone cannot tell a fallback from the primary — and it
  cannot separate two consumers sitting behind one proxy location with an injected key.
- **`LiteLLM_SpendLogs.messages` is empty.** Request bodies are not stored, so a workload can
  never be classified after the fact by reading prompt text. Design the alias split up front.
- **`curl http://127.0.0.1/<path>` can hit the WRONG server block and return a bare nginx 404.**
  A host with several vhosts (a `default_server` on another port, other `server_name`s) will match
  a different block for `127.0.0.1` than for the real hostname, so a perfectly correct location
  looks broken — including known-good paths you did not touch. Always pin the Host header when
  probing a route locally: `curl -H "Host: <server_name>" http://127.0.0.1/<path>`. Test one
  known-good sibling path first; if that 404s too, the problem is the vhost, not your edit.
- **The proxy access log is often a symlink to `/dev/stdout`.** `ls -la /var/log/nginx/` shows
  it, and it means the only way to read it is `docker logs`; bound the read with `--since` because
  an unbounded `docker logs` on a busy proxy times out. `access_log off` on some blocks means a
  route you added gets no log lines at all — check before blaming the config.
- **`startTime` is a bare `timestamp` in UTC, not a timezone-aware column.** `AT TIME ZONE` on it
  double-shifts and prints the wrong wall-clock hour (a 09:00 local window showed as 17:00). Convert
  by adding the offset explicitly: `"startTime" + interval '8 hours'` for UTC+8, and derive the
  window boundaries in UTC (`09:00` local = `01:00` UTC) when writing the `where` clause.
- **Cast before `round()` in Postgres.** `round(double precision, integer)` does not exist;
  `round(sum("spend")::numeric, 3)` is the safe form.
- **Budget caps live on the virtual key, not the model group.** `LiteLLM_VerificationToken`
  carries `key_alias`, `key_name`, `max_budget`, `budget_duration`, `rpm_limit`, `tpm_limit`,
  `max_parallel_requests`, `spend` — there is no `soft_budget` column. Read it to see which
  consumers already have a cap and which are unmetered.
- **A `$0.00` spend line is a broken price field, not a free provider.** `input_cost_per_token`
  `None` in `/model/info` means nothing is being recorded; the vendor still bills. Backfill the
  price (4g) before quoting any total, and never migrate traffic onto a group you have only
  verified is *unpriced* rather than genuinely free.
- **`model_info` is plaintext but `litellm_params` is encrypted** — the two halves of the same DB
  row have different rules. Read or write prices via `model_info` (SQL is fine); read anything
  else through `/model/info`, because a direct read of `litellm_params` returns ciphertext.
- **Read the gateway's own record, never the model's self-report.** Models invent identities and
  the response `model` field is the group name, not the upstream.
- **A passthrough proxy layer is not a model boundary.** A compression proxy in front of the
  gateway forwards the same alias, so "the slot points at proxy X" says nothing about which model
  served it — resolve through to L4.

## Support files

- `scripts/spend_log_alias_audit.sh` — run ON the gateway host: prints registered deployments per
  alias from `/model/info`, then alias/upstream call counts and last-seen from the spend log.
  Takes optional `[days]` and `[alias_pattern]` arguments.
- `scripts/audit-spend_window_by_caller.sh` — run ON the gateway host for the 4e workflow: given a
  UTC start/end, prints spend attributed by `user_agent` (who), by key (entry), by alias+upstream,
  and an hour×caller sequence, plus a clock sanity row. Takes `<start_utc> <end_utc> [offset]`.
- `references/audit-honcho-service-model-config.md` — the Honcho env-var namespace (which variable
  controls which Honcho function), how to read the current values, how its aliases reach the
  gateway, why all its LLM slots bill to the agent's key instead of a Honcho key, and its
  scheduled-automation cadence (deriver polling / dream gates / reconciler intervals) with the
  idle-gate explanation for overnight spend.
