#!/usr/bin/env bash
# PrimarySchoolMathematics 发布脚本 —— 只在 x1tablet 宿主机源码目录运行。
#
# 流程：测试 → 宿主机构建（--base=/math/）→ rsync 到 dewfor + fa → 关闭本仓库 dev server。
# 不启动、不依赖任何容器。dewfor 内存小，禁止在 dewfor 上跑构建。
#
# 用法: scripts/deploy-psm.sh [--skip-tests] [--no-build] [--keep-dev]
# 环境变量:
#   PSM_DEPLOY_HOSTS="dewfor fa"
#   PSM_DEPLOY_PATH="/home/dr/workspace/amberHomework/math"
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

DEPLOY_HOSTS="${PSM_DEPLOY_HOSTS:-dewfor fa}"
DEPLOY_PATH="${PSM_DEPLOY_PATH:-/home/dr/workspace/amberHomework/math}"
RUN_TESTS=1
DO_BUILD=1
STOP_DEV=1

for arg in "$@"; do
  case "$arg" in
    --skip-tests) RUN_TESTS=0 ;;
    --no-build) DO_BUILD=0 ;;
    --keep-dev) STOP_DEV=0 ;;
    -h|--help)
      sed -n '2,13p' "$0"
      exit 0
      ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

if [ "$RUN_TESTS" = 1 ]; then
  echo "== vitest =="
  node node_modules/vitest/vitest.mjs run
fi

if [ "$DO_BUILD" = 1 ]; then
  echo "== vite build --base=/math/ =="
  node node_modules/vite/bin/vite.js build --base=/math/
fi

for f in index.html manifest.webmanifest icons/icon-180.png icons/icon-192.png icons/icon-512.png icons/icon.svg; do
  test -f "dist/$f" || { echo "构建产物缺少 dist/$f" >&2; exit 1; }
done
grep -q 'name="apple-mobile-web-app-capable"' dist/index.html
grep -q 'rel="manifest"' dist/index.html
echo "== dist PWA 资源检查通过 =="

for host in $DEPLOY_HOSTS; do
  echo "== rsync dist/ -> $host:$DEPLOY_PATH =="
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" "mkdir -p '$DEPLOY_PATH'"
  rsync -az --delete --exclude '.DS_Store' dist/ "$host:$DEPLOY_PATH/"
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" \
    "cd '$DEPLOY_PATH' && test -f index.html && test -f manifest.webmanifest && test -f icons/icon-512.png && test -f icons/icon-180.png"
  echo "== $host 同步完成 =="
done

if [ "$STOP_DEV" = 1 ]; then
  found=0
  while IFS= read -r pid; do
    [ -n "$pid" ] || continue
    cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
    [ "$cwd" = "$REPO_ROOT" ] || continue
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cmd" in
      *vite*|*"npm run dev"*|*"yarn dev"*)
        echo "停止 dev 进程 $pid: $cmd"
        kill "$pid" 2>/dev/null || true
        found=1
        ;;
    esac
  done < <(pgrep -f 'vite|npm run dev|yarn dev' || true)
  [ "$found" = 1 ] || echo "本仓库没有运行中的 dev server"
fi

echo "== 发布完成 =="
echo "验证: https://wx.z-core.cn/math/  |  dewfor/fa $DEPLOY_PATH"
