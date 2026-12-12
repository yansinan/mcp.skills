# Honcho cost tuning

Honcho has **no built-in per-feature cost meter**. Attribute at the gateway, then tune at the
source.

---

## Where the money goes (ranked)

1. **Dream** — batch, fires at idle, biggest single burst. Grows with the conclusion pool.
2. **Dialectic** — per client query, driven by the agent's cadence, not by Honcho.
3. **Deriver** — every message, small per call but constant.
4. **Embeddings** — many tiny calls, usually free or negligible.
5. **Reconciler** — zero. Never attribute spend to it.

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
| `DREAM_DOCUMENT_THRESHOLD` | 50 → 100 | roughly halves dream frequency |
| `DREAM_MIN_HOURS_BETWEEN_DREAMS` | 8 → 24 | hard cap at ~1 dream/day |
| `DREAM_ENABLED_TYPES` | narrow the list | fewer specialists per cycle |
| `DREAM_*_MAX_TOOL_ITERATIONS` | 12/10 → lower | caps the agent loop per dream |
| cheap model on `DREAM_*_MODEL_CONFIG` | light tier | biggest single saving; dream tolerates a weaker model better than dialectic max |
| cheap model on dialectic `minimal`/`low` | light tier | cuts the per-conversation baseline |
| agent's dialectic cadence | every 2 → every 5 turns | client-side; usually the largest dialectic saving |
| `DERIVER_REPRESENTATION_BATCH_*` | raise | fewer, larger calls |
| `DERIVER_FLUSH_ENABLED` | keep `false` | `true` trades cost for latency |

`DREAM_ENABLED=false` exists but throws away consolidation — prefer tuning over disabling.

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
