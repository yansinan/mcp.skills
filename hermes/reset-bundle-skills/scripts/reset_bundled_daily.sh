#!/usr/bin/env bash
# 每日技能维护 · 步骤 1：bundled skills 批量重置（cron `script` 字段入口的代码本体）
#
# 本体放在 reset-bundle-skills 技能里，随 local_share / MCP 共享到所有主机。
# Hermes cron 的 `script` 字段只接受 $HERMES_HOME/scripts 下的相对文件名，
# 所以各主机只放一个 exec shim（见 SKILL.md）：
#   ~/.hermes/scripts/reset-bundled-daily.sh
#     → exec "$HOME/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_daily.sh" "$@"
set -uo pipefail

DAY=$(date +%Y%m%d)
LOG="${RESET_BUNDLE_LOG:-$HOME/.hermes/logs/reset-bundle-${DAY}.log}"
TREE="$HOME/.hermes/hermes-agent"
GEN="$HOME/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py"
# 回退：直接跑技能目录里的副本（尚未部署 local_share 软链时）
[ -f "$GEN" ] || GEN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/reset_bundled_skills.py"

PY=""
for cand in "$TREE/venv/bin/python" "$TREE/.venv/bin/python"; do
  if [ -x "$cand" ]; then PY="$cand"; break; fi
done

mkdir -p "$(dirname "$LOG")"
start=$(date +%s)

if [[ -z "$PY" || ! -f "$GEN" ]]; then
  echo "RESET_RC=127 elapsed=0s LOG=$LOG"
  echo "FATAL: missing python or generator (PY=${PY:-none} GEN=$GEN)"
  exit 0
fi

( cd "$TREE" && PYTHONPATH="$TREE" timeout 900 "$PY" "$GEN" --restore ) >"$LOG" 2>&1
rc=$?

echo "RESET_RC=$rc elapsed=$(( $(date +%s) - start ))s LOG=$LOG"
echo "DONE_LINE: $(grep '^DONE' "$LOG" | tail -1)"
echo "FAIL_LINES (up to 10):"
grep '^FAIL' "$LOG" | head -10
echo "REPAIRED: $(grep '^REPAIRED' "$LOG" | head -10 | tr '\n' ' ')"
echo "OK_NAMES: $(grep '^OK' "$LOG" | awk '{print $2}' | tr '\n' ' ')"
echo "FAIL_COUNT: $(grep -c '^FAIL' "$LOG" || true)"
