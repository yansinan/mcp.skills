#!/usr/bin/env bash
# Verify the serverhome Headroom proxy through nginx from a client host.
# Usage: HEADROOM_BASE=https://litellm.tail2e6efb.ts.net/headroom scripts/verify-headroom-via-nginx.sh
set -u
BASE="${HEADROOM_BASE:-https://litellm.tail2e6efb.ts.net/headroom}"

probe() { # label method url [extra curl args...]
  local label="$1" method="$2" url="$3"; shift 3
  local code
  code=$(curl -s -o "$TMP_BODY" -w '%{http_code}' --max-time 60 -X "$method" "$url" "$@")
  printf '%-28s HTTP %s  %s\n' "$label" "$code" "$(head -c 160 "$TMP_BODY")"
}

TMP_BODY=$(mktemp)
trap 'rm -f "$TMP_BODY"' EXIT

probe 'health' GET "$BASE/health"
probe 'models' GET "$BASE/v1/models"
probe 'chat' POST "$BASE/v1/chat/completions" -H 'Content-Type: application/json' \
  -d '{"model":"minimax","messages":[{"role":"user","content":"回复一个字：好"}],"max_tokens":16,"stream":false}'
# Expected: HTTP 404 {"detail":"Not Found"} through nginx — /v1/retrieve is loopback-only upstream.
probe 'retrieve (expect 404)' POST "$BASE/v1/retrieve" -H 'Content-Type: application/json' -d '{"hash":"deadbeef"}'
