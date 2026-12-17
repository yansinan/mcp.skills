# Onboarding a new consumer to the gateway

A new agent, CLI or service needs two things from the gateway: a base URL and a credential. Pick
both by probing rather than by reading nginx config from memory — several entry points can look
identical and behave differently.

## Find the route that injects the upstream credential

On this gateway several base URLs answer `200` on `/v1/models` while only one answers a real
completion. The model list is intentionally key-free, so a `200` there proves nothing about auth.
Send the same tiny chat body to every candidate, using a random 64-character value as the bearer
token, and keep the route that returns a real completion:

```bash
FAKE=$(python3 -c "import secrets;print(secrets.token_hex(32))")
for base in <candidate-base-urls>; do
  printf '%-55s ' "$base"
  curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $FAKE" \
    -H 'Content-Type: application/json' \
    -d '{"model":"<group>","messages":[{"role":"user","content":"Reply with exactly: PONG"}],"max_tokens":900}' \
    "$base/chat/completions"
done
```

| Result | Meaning |
|---|---|
| `200` with real content | the route injects the real upstream credential — the consumer can use a throwaway placeholder |
| `401` | the route passes the client's token straight through — the consumer needs a real credential |
| `200` with empty `content` | reasoning-backed group exhausted `max_tokens`; print `reasoning_content` before judging |

A route that answers `200` with a bogus token means no production secret has to be duplicated into
the new consumer's config, so there is nothing extra to rotate. Store the placeholder in the
consumer's own env file and reference it by variable name; never paste it into a config value.

Confirm the winning route also handles **streaming** and **tool calls** before committing to it —
an agent needs both, and a route that only passes a plain completion will fail on the first real
turn rather than at configuration time.

## Decide the compat overrides by probing, not by default

Agent harnesses commonly ship "gateway compatibility" switches as blind defaults for OpenAI-compatible
gateways: `supportsDeveloperRole: false`, `maxTokensField: max_tokens`, thinking-format rewrites.
An unnecessary switch is not harmless. It changes the request the gateway receives, and where the
schema treats an explicit value as an override it erases capability the installed catalog would
otherwise supply. Some schemas reject a switch written with an empty value rather than ignoring it,
so "set everything defensively" fails loudly instead of silently.

Send each shape the consumer will really emit, one probe per shape:

| Shape | Probe |
|---|---|
| system prompt as `role: "developer"` | body with a `developer` message |
| output cap field | `max_completion_tokens` instead of `max_tokens` |
| streaming | `"stream": true`, read the SSE prefix |
| tools | a one-function `tools` array, expect `finish_reason: tool_calls` |

Write only the switches a probe proves necessary. A gateway that accepts all four needs no compat
block at all — the absence of a block is the correct configuration, not an omission.

## Verify per entry point, not per install

A version banner proves the binary links; only a real completion proves auth, model routing and tool
calling. Ask for a fixed token (`Respond with exactly: SMOKE_OK`) so the verdict is unambiguous, and
exercise each entry mode the user will actually use — one-shot and interactive/web often resolve
credentials through different paths, and a harness may disable its interactive credential store in
one-shot mode and fall back to launch environment, working directory, then its own home env file.
Check which of those the mode reads before concluding a credential is missing.

## Nginx subpaths: give every channel a `models` path and guard admin paths

When a harness is handed `https://<litellm-host>/<chan>/...` (no `/litellm/` prefix) as its base
URL, the vhost needs the same channel block at the short path too — not only `/litellm/<chan>/`.
An injected-key prefix location forwards `/models` to LiteLLM's `/models` only by luck; add an
explicit regex location so listings work for every channel.

- Share one include (`conf.d/sites/litellm-guard.conf`) between the vhosts, with:
  - `location ~ ^/(?:litellm/)?(?:hermes|dsh|temp|...)/(?:v1/)?models$` → inject the channel key,
    `rewrite ^ /v1/models break;` then `proxy_pass http://litellm:4000;`
    (a regex location cannot carry a URI in `proxy_pass` — rewrite instead),
  - `location ~ ^/(?:litellm/[^/]+|<chan>|...)/(keys?|users?|teams?|credentials?|config|global|cache|budgets?|models?|model_group_alias|audit|spends?)(/|$|_)` → `return 403`.
- Plural matters: `/credentials` is not matched by `credential`; use `credentials?`, `keys?`, `users?`.
- When generating that regex through a shell heredoc, `$` gets escaped into `\$` and the end-anchor
  becomes a literal `$`; verify with `nginx -t` plus a real request, or build it in Python with `chr(36)`.
- `location /` on the vhost passes through with the client's own key; the longer prefix location
  (`/hermes/`) wins for channel routes and injects the key.
- Test matrix, for both hosts: `/models`, `/v1/models`, `/{chan}/models`, `/{chan}/v1/models`,
  `/litellm/{chan}/models` → 200; `/{chan}/key/list`, `/{chan}/model/info` → 403; a chat POST → 200.
