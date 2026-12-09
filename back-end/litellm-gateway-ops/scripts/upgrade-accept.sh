#!/usr/bin/env bash
# LiteLLM 验收脚本 —— 对任意 LiteLLM 端点跑同一套检查
# 用法: ./accept.sh <base_url> [expected_model_count] [env_file]
#   例: ./accept.sh http://127.0.0.1:4001 79 ./.env
set -uo pipefail

BASE="${1:-http://127.0.0.1:4001}"
EXPECTED_MODELS="${2:-}"
ENVFILE="${3:-./.env}"
PASS=0
FAIL=0
declare -a RESULTS

ok()   { PASS=$((PASS+1)); RESULTS+=("PASS  $1"); }
bad()  { FAIL=$((FAIL+1)); RESULTS+=("FAIL  $1  -- $2"); }

KEY=$(python3 - "$ENVFILE" <<'PY'
import re, sys
for line in open(sys.argv[1]):
    m = re.match(r'^LITELLM_MASTER_KEY=(.*)$', line.strip())
    if m:
        print(m.group(1).strip().strip('"').strip("'"))
        break
PY
)
[ -z "$KEY" ] && { echo "no LITELLM_MASTER_KEY in $ENVFILE"; exit 2; }
AUTH="Authorization: Bearer $KEY"

echo "=== LiteLLM acceptance: $BASE ==="

# 1. liveliness
if curl -sf -m 10 "$BASE/health/liveliness" >/dev/null; then ok "1 liveliness"; else bad "1 liveliness" "no 200"; fi

# 2. readiness + db
READY=$(curl -s -m 10 "$BASE/health/readiness" || echo '{}')
RSTATUS=$(echo "$READY" | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin); print(d.get('status','')+'|'+str(d.get('db','')))
except Exception: print('ERR|')
" 2>/dev/null || echo 'ERR|')
case "$RSTATUS" in
  "healthy|connected") ok "2 readiness (db connected)";;
  "healthy|Not connected") ok "2 readiness (no db configured)";;
  *) bad "2 readiness" "$RSTATUS / $(echo "$READY" | head -c 100)";;
esac

# 3. model groups
MODELS=$(curl -s -m 25 -H "$AUTH" "$BASE/v1/models")
COUNT=$(echo "$MODELS" | python3 -c "import sys,json;print(len(json.load(sys.stdin).get('data',[])))" 2>/dev/null || echo 0)
if [ -n "$EXPECTED_MODELS" ]; then
  [ "$COUNT" = "$EXPECTED_MODELS" ] && ok "3 model groups ($COUNT)" || bad "3 model groups" "got $COUNT expected $EXPECTED_MODELS"
else
  [ "$COUNT" -gt 0 ] && ok "3 model groups ($COUNT)" || bad "3 model groups" "empty"
fi

# 4. text chat on representative groups
chat() { # model -> content
  curl -s -m 120 -H "$AUTH" -H 'Content-Type: application/json' \
    -d "{\"model\":\"$1\",\"messages\":[{\"role\":\"user\",\"content\":\"只回答两个字：正常\"}],\"temperature\":0,\"max_tokens\":1500}" \
    "$BASE/v1/chat/completions" \
  | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin); c=d['choices'][0]['message']
    print((c.get('content') or c.get('reasoning_content') or '').strip()[:40])
except Exception as e:
    print('ERR:'+str(e)[:60])
"
}
for m in minimax deepseek deepseek-v4-flash; do
  out=$(chat "$m")
  case "$out" in
    ERR:*|"") bad "4 text/$m" "$out";;
    *) ok "4 text/$m -> $out";;
  esac
done

# 5. vision on deepseek-v4-flash (two-tone image, left half blue)
IMG=$(python3 - <<'PY'
import base64, struct, zlib
W = H = 320
rgb = bytearray()
for y in range(H):
    rgb.append(0)
    for x in range(W):
        rgb += bytes((30, 80, 220)) if x < W // 2 else bytes((230, 40, 40))
def chunk(t, d):
    return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
png = (b'\x89PNG\r\n\x1a\n'
       + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
       + chunk(b'IDAT', zlib.compress(bytes(rgb)))
       + chunk(b'IEND', b''))
print(base64.b64encode(png).decode())
PY
)
vis() {
  curl -s -m 180 -H "$AUTH" -H 'Content-Type: application/json' \
    -d "{\"model\":\"$1\",\"messages\":[{\"role\":\"user\",\"content\":[{\"type\":\"text\",\"text\":\"图片左右两半颜色不同。左半边是什么颜色？只回答颜色词。\"},{\"type\":\"image_url\",\"image_url\":{\"url\":\"data:image/png;base64,$IMG\"}}]}],\"temperature\":0}" \
    "$BASE/v1/chat/completions" \
  | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin); c=d['choices'][0]['message']
    print((c.get('content') or c.get('reasoning_content') or '').strip()[:30])
except Exception as e:
    print('ERR:'+str(e)[:60])
"
}
for m in deepseek-v4-flash minimax; do
  out=$(vis "$m")
  case "$out" in
    *蓝*) ok "5 vision/$m -> $out";;
    ERR:*|"") bad "5 vision/$m" "$out";;
    *) bad "5 vision/$m" "wrong answer: $out";;
  esac
done

# 6. embedding (retry: the dashscope deployment behind this group is quota-dead in prod too)
EMB_OK=""
EMB_DIM=""
EMB_ERR=""
for i in 1 2 3; do
  EMB=$(curl -s -m 60 -H "$AUTH" -H 'Content-Type: application/json' \
    -d '{"model":"embedding","input":"hello"}' "$BASE/v1/embeddings")
  EMB_DIM=$(echo "$EMB" | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin)
    e=d.get('data')
    print(len(e[0]['embedding']) if isinstance(e,list) and e else 'ERR')
except Exception: print('ERR')
")
  if [ "$EMB_DIM" != "ERR" ]; then EMB_OK="$i"; break; fi
  EMB_ERR=$(echo "$EMB" | head -c 90)
done
if [ -n "$EMB_OK" ]; then
  [ "$EMB_OK" = "1" ] && ok "6 embeddings (dim $EMB_DIM)" \
                      || ok "6 embeddings (dim $EMB_DIM, flaky: ok on try $EMB_OK/3 — pre-existing dashscope quota)"
else
  bad "6 embeddings" "$EMB_ERR"
fi

# 7. metrics endpoint (auth required; 307 redirect to the trailing-slash route is normal)
MCODE=$(curl -sL -o /dev/null -m 15 -w '%{http_code}' -H "$AUTH" "$BASE/metrics")
MSIZE=$(curl -sL -m 15 -H "$AUTH" "$BASE/metrics" | wc -c)
case "$MCODE" in
  200) ok "7 /metrics (${MSIZE} bytes)";;
  *)   bad "7 /metrics" "http=$MCODE";;
esac

# 8. MCP servers reachable (status recorded, not asserted hard)
for srv in mcpChores mcpCode mcpSway; do
  code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' -X POST -H "$AUTH" -H 'Content-Type: application/json' \
        -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"accept","version":"1"}}}' \
        "$BASE/$srv/mcp")
  RESULTS+=("INFO  8 mcp/$srv http=$code")
done

echo
printf '%s\n' "${RESULTS[@]}"
echo
echo "TOTAL: pass=$PASS fail=$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
