# Honcho automation loops — exact defaults

Verified against honcho `3.8.0` (`/app/src/config.py` inside the container) and the official
docs. Defaults change between releases — re-verify with the `docker exec grep` commands in
SKILL.md before relying on any number here.

All four loops live in the **deriver** process. `api` runs none of them.
`DERIVER_SCHEDULER` (default `deriver`) decides which process owns the scheduling loops;
setting it to `api` moves them, and startup jitter only applies when it is `deriver`.

---

## 1. Deriver — queue consumption

Consumes the message queue and extracts `explicit` + `deductive` conclusions. This is the
everyday baseline cost: one work unit per message.

| Setting | Default |
|---|---|
| `DERIVER_ENABLED` | `true` |
| `DERIVER_WORKERS` | `1` |
| `DERIVER_SCHEDULER` | `deriver` |
| `DERIVER_POLLING_SLEEP_INTERVAL_SECONDS` | `1.0` |
| `DERIVER_POLLING_BACKOFF_ENABLED` | `true` |
| `DERIVER_POLLING_SLEEP_MAX_INTERVAL_SECONDS` | `30.0` |
| `DERIVER_POLLING_BACKOFF_MULTIPLIER` | `2.0` |
| `DERIVER_POLLING_STARTUP_JITTER_SECONDS` | `30.0` |
| `DERIVER_POLLING_JITTER_RATIO` | `0.5` |
| `DERIVER_STALE_SESSION_TIMEOUT_MINUTES` | `5` |
| `DERIVER_QUEUE_ERROR_RETENTION_SECONDS` | `2592000` (30 d) |
| `DERIVER_RECEIPT_RETENTION_SECONDS` | `518400` (6 d) |
| `DERIVER_DEDUPLICATE` | `true` |
| `DERIVER_MAX_INPUT_TOKENS` | `25000` |
| `DERIVER_REPRESENTATION_BATCH_WORK_UNIT_TARGET_TOKENS` | `512` |
| `DERIVER_REPRESENTATION_BATCH_TARGET_INPUT_TOKENS` | `1024` |
| `DERIVER_REPRESENTATION_BATCH_MAX_AGE_SECONDS` | `1800` |
| `DERIVER_FLUSH_ENABLED` | `false` |
| `DERIVER_BACKLOG_METRICS_POLL_INTERVAL_SECONDS` | `30` |

**Batching matters for cost.** Work units below the token thresholds wait until they age out
(`BATCH_MAX_AGE_SECONDS`, 30 min) or cross the threshold. `FLUSH_ENABLED=true` bypasses the
threshold and processes immediately — lower latency, more calls.

Adaptive polling: idle → sleep grows 1s → 30s (×2 each cycle), snaps back to 1s on work.
This is why an idle Honcho is quiet but a burst of messages drains in seconds.

---

## 2. Dream — batch consolidation

Two specialists run in sequence, over `(workspace, observer, observed)`:

- **Deduction** — knowledge updates (delete stale, add current), logical implications,
  contradiction resolution, peer-card updates.
- **Induction** — patterns across ≥2 conclusions: behavioral tendencies, preferences, traits,
  correlations. Confidence scales with supporting observations.

| Setting | Default |
|---|---|
| `DREAM_ENABLED` | `true` |
| `DREAM_DOCUMENT_THRESHOLD` | `50` (new explicit docs since last dream) |
| `DREAM_IDLE_TIMEOUT_MINUTES` | `60` |
| `DREAM_MIN_HOURS_BETWEEN_DREAMS` | `8` |
| `DREAM_ENABLED_TYPES` | `["omni"]` |
| `DREAM_MAX_TOOL_ITERATIONS` | `20` (card-refresh dreams) |
| `DREAM_DEDUCTION_MAX_TOOL_ITERATIONS` | `12` |
| `DREAM_INDUCTION_MAX_TOOL_ITERATIONS` | `10` |
| `DREAM_BRIEF_MAX_NEW_CONCLUSIONS` | `50` |
| `DREAM_BRIEF_MAX_NEW_CONCLUSION_TOKENS` | `8000` |
| `DREAM_NOTES_MAX_TOKENS` | `3000` |
| `DREAM_HISTORY_ENABLED` | `true` |
| `DREAM_HISTORY_RETENTION_DAYS` | unset → kept forever |

### Trigger logic (all must hold, then one more wait)

1. ≥ `DOCUMENT_THRESHOLD` new **explicit** docs since last dream (dreamer output does not count —
   otherwise the threshold feeds on itself).
2. ≥ `MIN_HOURS_BETWEEN_DREAMS` since last dream.
3. Not already pending or in progress (dedup).
4. Then an **idle timer** of `IDLE_TIMEOUT_MINUTES` starts. **Any new message cancels it and
   resets the timer.** Only after a full quiet window is the dream enqueued.

**This is the single most important behaviour for cost.** A busy daytime user never lets the
idle timer finish, so the day's threshold-crossing dreams pile up and fire in one burst the
moment the user goes quiet — i.e. overnight. Symptom: near-zero daytime `honcho-chat` traffic
and a large midnight cluster. Move it deliberately, don't be surprised by it.

Dreams are also manually triggerable via API; manual runs bypass threshold+cooldown but still
dedup.

**Dream cost grows over time**: each dream reads the existing conclusion pool, so as the pool
grows the same number of dreams costs more. A rising baseline with unchanged settings is this.

---

## 3. Summarizer — every N messages

Event-driven, not timer-driven. Enqueued as messages accumulate; runs in the same background
queue so it never adds latency to a write.

| Setting | Default |
|---|---|
| `SUMMARY_ENABLED` | `true` |
| `SUMMARY_MESSAGES_PER_SHORT_SUMMARY` | `20` |
| `SUMMARY_MESSAGES_PER_LONG_SUMMARY` | `60` |
| `SUMMARY_MAX_TOKENS_SHORT` | `1000` (docs) |
| `SUMMARY_MAX_TOKENS_LONG` | `4000` (docs) |
| `SUMMARY_MAX_INPUT_TOKENS` | must be ≥ 2× the larger output cap |

Recursive compression: each summary takes the prior summary of its type + all messages since,
so coverage stays exhaustive without re-reading history. One slot per type per session — new
replaces old. `get_context` splits the budget ~60% recent messages / 40% summary.

---

## 4. Reconciler — no LLM, no cost

| Task | Interval | Setting |
|---|---|---|
| `sync_vectors` | 5 min | `VECTOR_STORE_RECONCILIATION_INTERVAL_SECONDS` (`300`) |
| `cleanup_queue` | 12 h | hardcoded `QUEUE_CLEANUP_INTERVAL_SECONDS = 12 * 3600` |

Deletes expired queue rows and reconciles the vector index. Never calls a model — never
attribute spend to it. Internal infrastructure tasks are also excluded from queue-status counts.

---

## Dialectic — not a loop, client-driven

Dialectic is **not** autonomous. The client (agent) calls it. Its cost profile is therefore
driven by client behaviour, typically a cadence setting like "every N turns".

Five levels, each with its own model and iteration cap:

| Level | MAX_TOOL_ITERATIONS | MAX_OUTPUT_TOKENS |
|---|---|---|
| minimal | 1 | 250 |
| low | 5 | inherits global (8192) |
| medium | 2 | inherits |
| high | 4 | inherits |
| max | 10 | inherits |

Global: `DIALECTIC_MAX_OUTPUT_TOKENS=8192`, `DIALECTIC_MAX_INPUT_TOKENS=100000`,
`DIALECTIC_HISTORY_TOKEN_LIMIT=8192`, `DIALECTIC_MAX_QUERY_LENGTH=10000`.

Note `low` allows **more** tool iterations than `medium` — not a typo, but verify per release.
