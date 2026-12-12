# Honcho cost tuning

Honcho has **no built-in per-feature cost meter**. Attribute at the gateway, then tune at the
source.

---

## Where the money goes (measure — the ranking is deployment-specific)

Generic prior:

1. **Dream** — batch, fires at idle, large single burst. Grows with the conclusion pool.
2. **Dialectic** — per client query, driven by the agent's cadence, not by Honcho.
3. **Deriver** — every message, small per call but constant.
4. **Embeddings** — many tiny calls, usually free or negligible.
5. **Reconciler** — zero. Never attribute spend to it.

**Do not trust that order. Measure it.** On a mature workspace with an aggressive client
`dialecticCadence` and long assembled context, **dialectic can be 5–6× dream** (observed:
86% vs 13% of `honcho-chat` spend). The reason is per-call prompt size, not call count:
measured p50 ≈ 28k, p99 ≈ 56k, max ≈ 79k prompt tokens per dialectic call, against a whole
database of messages that was only ~2.5M tokens. Each turn re-ships the representation plus
tool-retrieved fragments, so dense conversation multiplies cost while the stored corpus
barely grows.

Split dream from dialectic on the spend table by intersecting `LiteLLM_SpendLogs."startTime"`
with the `dream_runs` run windows (`started_at` → `finished_at`, plus a ~60 s margin). Both
sides are UTC — see the correlation trap in `inspection-queries.md` before writing that join.

### One query is many calls — the amplification effect

A single `POST /peers/{id}/chat` is **not one LLM call**. Measured on a broad "summarise
everything" question at `reasoning_level=medium`: 8–26 sequential LLM calls, total prompt
**~701k tokens**, wall time 43 s. Each tool round re-ships the whole conversation so far, so
prompt grows 14k → 30k → 48k → 50k across rounds. Consequences:

- **Never judge a tuning lever from one A/B query pair.** Tool-round count is chosen by the
  model per query and swings 8–26 between otherwise-identical runs — an order of magnitude
  larger than a per-call knob's effect. Observed: the “smaller” setting (`MAX_TOOL_OUTPUT_CHARS`
  5000) produced *more* tokens than the “larger” (10000) purely from round-count noise. Either
  run the probe N≥5 times and compare medians, or compare a full day of production traffic.
- **Per-round levers only help a little after amplification.** Shrinking tool output 10000→5000
  saves ~1,250 tokens per tool result, and after re-send across later rounds that is roughly
  **3–12% of the whole query** — not the 15–25% a naive per-result estimate implies.
- **Round count, not prompt size per round, is the dominant lever.** Fewer tool iterations or a
  lower reasoning level cuts calls at the source. A client `dialecticCadence` change that halves
  query frequency halves the whole bill — hence it outranks every server-side content trim.

Estimate a per-result saving before trusting it:

```python
def trunc_chars(total, lim):
    return min(total, lim) + (len(f"\n\n[OUTPUT TRUNCATED - showing {lim:,} of {total:,} characters]") if total > lim else 0)
# typical search_memory output: top_k=20 x ~780 chars/msg ≈ 15,600 chars
saved_per_result = (trunc_chars(15600, 10000) - trunc_chars(15600, 5000)) // 4   # ≈ 1250 tokens
resend_rounds = N*(N-1)//2                                                       # early output re-sent in later rounds
```

Rule of thumb: token count and cost rank differently. A group can be ~3% of tokens and ~25%
of spend because it runs on a pricier model. Always report **both** tokens and spend, and
split by the *actual upstream model* (`model` column), not just the logical group name — a
fallback chain can silently move a "cheap" group onto an expensive provider.

---

## Gateway attribution pattern

Goal: Honcho's spend separates from every other client, and per-slot call volume is visible.

**1. Give Honcho its own virtual key** on the gateway. Then all of its calls carry a distinct
key, and you can group by key to get "Honcho total" independent of everything else.

**2. Give each slot its own base URL**, so proxy access logs show which slot called:

```
DERIVER_MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/honcho/deriver/v1/
SUMMARY_MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/honcho/summary/v1/
DIALECTIC_LEVELS__medium__MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/honcho/dialectic-medium/v1/
DREAM_INDUCTION_MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/honcho/dream-induction/v1/
DREAM_DEDUCTION_MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/honcho/dream-deduction/v1/
EMBEDDING_MODEL_CONFIG__OVERRIDES__BASE_URL=http://gateway/honcho/embed/
```

On the proxy, one location that injects the Honcho key and strips the slot segment:

```nginx
location /honcho/ {
    proxy_set_header Authorization "";
    proxy_set_header Authorization "Bearer <honcho virtual key>";
    rewrite ^/honcho/[^/]+/(.*)$ /$1 break;     # drop the slot name
    proxy_pass http://<upstream>;
}
```

Then: call counts per slot from access logs, spend per key from the gateway's spend table.

**Access logs are short-lived.** Under `json-file max-size=10m max-file=3` the proxy keeps only
~30 MB, i.e. hours at busy volume. `docker logs nginx --since 24h` can therefore silently return
a truncated / empty window and undercount slots. Use access logs only for a recent sanity check
("which slots are alive right now"); for anything 24h or longer, derive per-slot volume from the
gateway spend table instead, and treat a suspiciously low access-log count as rotation, not as
absence.

**Watch for header stomping.** If an existing proxy location force-overwrites `Authorization`
with another client's key, every service behind it silently shares that key's spend and
per-key attribution is impossible. Verify the key a location actually injects by hashing it
and comparing the prefix against the gateway's key table — not by trusting the config's intent.

**Watch for a second blocker:** even with keys separated, if every slot shares one model group
name, you get "Honcho total" but not "which slot". Distinct group names (or distinct base-URL
paths, as above) are required to split down to the slot.

---

## Tuning ladder (cheapest change first)

| Lever | Change | Effect |
|---|---|---|
| `DREAM_IDLE_TIMEOUT_MINUTES` | 60 → 15 | dreams run in daytime instead of piling into one midnight burst (same total cost, spread out — helps if you want predictable load, not lower cost) |
| `DREAM_DOCUMENT_THRESHOLD` | 50 → 100 | **usually a no-op — verify before spending effort on it.** The gate is the per-collection cumulative `explicit_count`, not daily growth. A mature workspace has 2k–8k explicit docs per collection, already 20–150× above either value, so raising the threshold changes nothing. Real dream cadence is instead `MIN_HOURS_BETWEEN_DREAMS` × number of active collections. Check `collections.explicit_count` first (see `inspection-queries.md`); only tune the threshold on a fresh, low-volume workspace |
| `DREAM_MIN_HOURS_BETWEEN_DREAMS` | 8 → 24 | hard cap per collection; the lever that actually moves dream frequency on a mature workspace |
| `DREAM_ENABLED_TYPES` | narrow the list | fewer specialists per cycle |
| `DREAM_*_MAX_TOOL_ITERATIONS` | 12/10 → lower | caps the agent loop per dream |
| cheap model on `DREAM_*_MODEL_CONFIG` | light tier | biggest single saving; dream tolerates a weaker model better than dialectic max |
| cheap model on dialectic `minimal`/`low` | light tier | cuts the per-conversation baseline |
| agent's dialectic cadence | every 2 → every 4–5 turns | client-side (`dialecticCadence` in `honcho.json`); **usually the single largest lever** — dialectic is typically the dominant cost at ~25k prompt per call, so halving cadence halves that line |
| `SESSION_HISTORY_MAX_TOKENS` | 4096 → lower / 0 | shrinks the recent-message slice injected into every dialectic call; 0 disables the injection |
| `MAX_TOOL_OUTPUT_CHARS` | 10000 → 5000 | halves each tool result inside the prompt, but **end-to-end effect is only ~3–12%** — each result is only partially re-sent and most prompts sit below the 10k ceiling; can drop document detail. Verify with the amplification model above, not a single A/B |
| `DIALECTIC_MAX_INPUT_TOKENS` | 100000 → lower | hard ceiling on assembled dialectic context; only bites if it is already near the limit |
| `DERIVER_REPRESENTATION_BATCH_*` | raise | fewer, larger calls |
| `DERIVER_FLUSH_ENABLED` | keep `false` | `true` trades cost for latency |

`DREAM_ENABLED=false` exists but throws away consolidation — prefer tuning over disabling.

---

## A `$0.00` spend line is a measurement gap, not a saving

Before quoting any total, check whether the models in it actually have prices:

```sh
# for each group: are input/output costs configured?
curl -s http://127.0.0.1:4000/model/info -H "Authorization: Bearer $KEY" \
  | python3 -c "import json,sys
for m in json.load(sys.stdin)['data']:
    mi = m.get('model_info') or {}
    print(m['model_name'], mi.get('input_cost_per_token'), mi.get('output_cost_per_token'))"
```

`None` for both means the gateway records every call at `$0.0000` regardless of volume. A group
can show hundreds of millions of tokens and zero spend purely because nobody entered a price.
The provider is still billing you.

Consequences:

- Any "Honcho costs $X" figure computed from a spend table is a **lower bound** until every
  contributing model has a price. Say so explicitly rather than presenting it as the total.
- Before recommending "move this slot to the free group", confirm the group is genuinely free
  rather than merely unpriced. Otherwise you move real spend from a visible pocket to an
  invisible one and think you saved money.
- Fixing it is cheap: set `input_cost_per_token` / `output_cost_per_token` in the group's
  `model_info` (plaintext JSONB — direct SQL works; `litellm_params` is the encrypted half). Do
  that before tuning, or you cannot measure the effect of the tuning. Full procedure for a
  CNY-billed or peak/off-peak provider, and for allowance-plan groups whose "spend" is quota
  rather than cash: `litellm-gateway-ops` → `references/audit-body.md` §4g.

---

## Same upstream model, different unit price ⇒ cache behaviour

When two groups point at the **identical** upstream model (check the `model` column, not the
name) but show very different `spend / tokens`, it is almost never a pricing error. Compute
unit price and compare the completion share:

```sql
select model_group, count(*) calls,
       sum(prompt_tokens) p, sum(completion_tokens) c,
       round(100.0*sum(completion_tokens)/nullif(sum(total_tokens),0),1) comp_pct,
       round((sum(spend)/nullif(sum(total_tokens),0)*1000000)::numeric,3) usd_per_1m
from "LiteLLM_SpendLogs"
where model = '<the shared model>'
  and "startTime" > now() - interval '7 days'
group by 1;
```

A large unit-price gap with the same price table means one caller is landing prefix-cache hits
and the other is not. Interactive clients reuse a stable system prompt, so later turns bill at
cached-input rates. Background reasoning does not: deriver, summary, dialectic and dream all
assemble a fresh context per call, so **Honcho structurally cannot benefit from prompt caching**
and will always look more expensive per token than chat traffic on the same model.

Use this when choosing where to spend effort: a slot whose unit price is far above its peers on
the same model will not improve via caching — only by changing the model or sending less context.

---

## Sanity checks before declaring "X is burning tokens"

1. Split by **caller** (user agent / client), not just model group. A harness or a batch job
   is frequently the real consumer, not the service you suspect.
2. Split by **process** grouping (chat vs deriver vs embed) — embed is many calls, ~0 cost.
3. Check **per-call prompt size**, not only call count. A handful of 500k-token calls costs more
   than thousands of 1k-token calls.
4. Check the **fallback chain**: a group pointed at a cheap model can still land on an
   expensive one when the primary is rate-limited. Look at the `model` column, not the group.
5. Exclude `pass_through` / health-check rows — they can be the majority of call count at
   zero tokens and will skew any "calls" ranking.
6. Pull a **24h hourly profile** before concluding. The peak is often not where you assumed.
