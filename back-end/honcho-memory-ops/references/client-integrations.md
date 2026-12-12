# Honcho client integrations — cadence config & what costs money

Honcho is the server; each **client** decides how often it asks. Clients are independent and
store their settings in separate files — a fix applied to one client's file does not touch
another's.

## Which client is dominant? Measure first

The client you are chatting from is not necessarily the one burning tokens. Count explicit
docs per collection and check recency:

```sql
select observer, observed, explicit_count,
       to_char(newest_explicit_at + interval '8 hours','MM-DD HH24:MI') newest
from collections order by explicit_count desc limit 10;
```

`dsh|dsh` showing the largest count and the newest timestamp means the DSH workload dominates,
even while you are talking through Hermes. Tune the dominant one first.

---

## Hermes client

File: `~/.hermes/honcho.json`

```jsonc
{
  "hosts": {
    "hermes": {
      "peerName": "dr",
      "aiPeer": "hermes@x1tablet",
      "workspace": "hermes",
      "dialecticCadence": 2,          // every N turns triggers peer.chat() — the cost lever
      "dialecticReasoningLevel": "medium",
      "observationMode": "directional",
      "recallMode": "hybrid",
      "sessionStrategy": "per-session"
    }
  },
  "baseUrl": "http://<host>:8000"
}
```

`dialecticCadence` sits at the **top level of the host block**, not under an `injection`
object. It gates the automatic `peer.chat()` LLM call; raising it is the biggest single
lever because each dialectic call re-assembles ~25k prompt tokens.

---

## DSH client (`@honcho-ai/dsh-honcho`)

File: `~/.honcho/config.json` — the **shared** integration file that dsh-honcho,
claude-honcho, and codex-honcho all read. Behaviour config lives under `hosts.dsh`; the
plugin's own `cordis.patch.yml` carries only plumbing (`configPath`, `apiKeyRef`, `host`,
`enabled`) — do NOT look for cadence there.

```jsonc
"hosts": {
  "dsh": {
    "workspace": "hermes",
    "observationMode": "directional",
    "sessionStrategy": "per-session",
    "injection": {
      "sessionStart": ["directives", "summary", "peerCard"],
      "perTurn": ["userContext", "dialectic"],
      "tools": true,
      "searchTopK": 10,
      "searchMaxDistance": 0.6,
      "maxConclusions": 15,
      "maxRenderedConclusions": 4,
      "contextTokens": 1500,
      "cadence": { "dialectic": 2, "ttlSeconds": 300 },
      "dialectic": { "reasoning": "medium", "maxChars": 600 }
    },
    "capture": { "saveMessages": true, "saveToolUse": false,
                 "writeFrequency": "async", "noisePatterns": [] },
    "messageUpload": { "maxUserTokens": 6000, "maxAssistantTokens": 6000 }
  }
}
```

### What costs LLM money vs what does not

| Key | Triggers Honcho LLM spend? | Notes |
|---|---|---|
| `cadence.dialectic` | **YES — the only big one** | every N turns fires `peer.chat()`; halve frequency → ~halve this line |
| `perTurn: ["userContext"]` | **No** | refreshes via server `session.context()` — DB query + embedding, no LLM |
| `cadence.ttlSeconds` | No | TTL for the above non-LLM context refresh; 300 s is fine |
| `searchTopK`, `searchMaxDistance`, `maxConclusions`, `contextTokens` | No | shape how much text is injected into the *client's* prompt, not Honcho LLM calls |
| `injection.dialectic.reasoning` | YES | but non-monotonic — see below |
| `injection.dialectic.maxChars` | No | client-side truncation of the returned answer |
| `messageUpload.max*Tokens` | Indirect | caps message size fed to the deriver |

### Reasoning level is NOT monotonic in cost

Measured from the running container's `settings.DIALECTIC.LEVELS`:

| Level | Tool iterations | Rank |
|---|---:|---|
| `minimal` | 1 | cheapest (but caps output at 250 tokens — quality drop) |
| **`medium`** | **2** | 2nd cheapest — the usual good default |
| `high` | 4 | |
| **`low`** | **5** | ⚠️ **more expensive than `medium`** — never “lower” medium→low to save |
| `max` | 10 | most expensive |

So `medium` is already near-optimal. Moving to `low` in the belief that “low = cheap”
multiplies tool rounds by 2.5×. Only `minimal` is cheaper than `medium`, and it trades away
answer length. Confirm on the live container, never from the level name:

```sh
docker exec honcho-api-1 /app/.venv/bin/python -c "
from src.config import settings
for lvl,s in settings.DIALECTIC.LEVELS.items():
    print(f'{lvl:8} iters={s.MAX_TOOL_ITERATIONS:3} max_out={s.MAX_OUTPUT_TOKENS}')
"
```

### Applying a DSH change

```sh
# 1. back up (file is 600; keep it that way)
cp -a ~/.honcho/config.json ~/.honcho/config.json.bak.$(date +%Y%m%d-%H%M%S)-<reason>
# 2. edit the JSON (strict JSON — a comment or trailing comma makes the WHOLE file
#    silently revert to defaults)
# 3. verify through the plugin's own loader, not a lint
cd ~/.dsh/profiles/web/node_modules/@honcho-ai/dsh-honcho/lib
node --input-type=module -e "import {loadConfig} from './core-shim.js'; \
  const r=loadConfig({configPath:undefined}); console.log(r.injection.cadence.dialectic)"
# 4. restart the client (reads config once at startup)
systemctl --user restart dsh-web.service
# 5. confirm no config warnings in the log
journalctl --user -u dsh-web.service --since '2 minutes ago' --no-pager \
  | grep -iE 'unsupported|renamed|ignored|invalid'
```

Web UI returns `401` without a token — that is normal, not a failure signal.

### `sessionStrategy` — a memory-quality knob, NOT a cost lever

The plugin source warns that `per-session` **discards memory on every restart** and that
Honcho's own guidance is not to split sessions too thin (the background Deriver needs one
session to accumulate enough material to reason over). `per-directory` / `per-repo` /
`git-remote` are the wider alternatives. Changing it alters behaviour, so treat it as a
deliberate memory-quality choice, not a silent optimisation.

**It does not change Honcho LLM spend — do not reach for it as a cost fix.** Two mechanisms
prove this, both readable in `@honcho-ai/dsh-honcho/lib/index.js`:

- Dialectic frequency is gated by a `turnCount` declared **inside `apply()`** (plugin-process
  scope), so it keeps incrementing across session switches. `per-session` does not reset it,
  so the cadence-based `peer.chat()` count is identical under every strategy.
- Summary fires on **message count per session** (`SUMMARY.MESSAGES_PER_SHORT_SUMMARY=20`,
  `MESSAGES_PER_LONG_SUMMARY=60`), not on session count. Fragmenting into many tiny sessions
  therefore produces *fewer* summaries, not more — a 1–3-message session never reaches the
  threshold. Measured on a real workspace, ~27% of sessions had ≤3 messages and no summary.

So if someone proposes changing `per-session` to cut spend, the correct answer is: it won't,
and it can only reduce summary generation. Change the cadence instead.
