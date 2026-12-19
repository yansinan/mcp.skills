#!/usr/bin/env bash
# publish.sh — 把技能发布到 serverhome 的 mcpChores MCP
#
# 链路： ~/.hermes/skills/<cat>/<name>/  →  local_share(仓库)  →  git push
#        →  serverhome:~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills
#
# 用法：
#   publish.sh <skill-path> [<skill-path> ...]   发布（相对 ~/.hermes/skills 或仓库根）
#   publish.sh --check                           只校验两侧是否一致
#   publish.sh --list                            列出仓库中已登记的技能数
#
# 设计约束（都是踩过的坑）：
#   1. 绝不 git add -A —— curator 会把技能移进 .archive/，工作树比 HEAD 少文件，
#      add -A 会把那些删除一起提交，导致 serverhome 的 MCP 工具成片消失。
#      本脚本只按路径 add，并在提交前检查暂存区是否存在 D 条目，有则中止。
#   2. 推送后必须校验「工作树 SKILL.md 数 == HEAD 登记数」，否则说明有文件丢失。
#   3. LiteLLM 的 mcp-server.py 每次 list_tools 都重新扫描目录，无需重启。

set -euo pipefail

REPO="${SKILLS_REPO:-$HOME/.hermes/skills/local_share}"
SKILLS_ROOT="${SKILLS_ROOT:-$HOME/.hermes/skills}"
REMOTE_HOST="${SKILLS_REMOTE_HOST:-dr@100.66.66.203}"
REMOTE_REPO="${SKILLS_REMOTE_REPO:-/home/dr/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills}"
# 主 LiteLLM 已迁到 helix（2026-12-18），nginx /hermes/ 主要路由到 helix，mcpChores 读的是 helix 那份 checkout
REMOTE_HOST2="${SKILLS_REMOTE_HOST2:-dr@100.66.66.102}"
REMOTE_REPO2="${SKILLS_REMOTE_REPO2:-/home/dr/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills}"
BRANCH="${SKILLS_BRANCH:-main}"

die()  { printf '错误: %s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }

# submodule 的 .git 是文本文件而非目录，用 rev-parse 判断
git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || die "仓库不存在: $REPO"

# ---------- 只读校验 ----------
verify_remote() {
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE_HOST" bash -s -- "$REMOTE_REPO" <<'REMOTE'
R="$1"
git -C "$R" rev-parse --git-dir >/dev/null 2>&1 || { echo "  远端仓库不存在: $R"; exit 1; }
wt=$(find "$R" -name SKILL.md -not -path '*/.git/*' | wc -l)
hd=$(git -C "$R" ls-tree -r --name-only HEAD | grep -c 'SKILL.md$' || true)
dirty=$(git -C "$R" status --porcelain | wc -l)
head=$(git -C "$R" log --oneline -1)
echo "  远端 HEAD   : $head"
echo "  工作树技能数: $wt"
echo "  HEAD 登记数 : $hd"
echo "  未提交条目  : $dirty"
if [ "$wt" -ne "$hd" ]; then echo "  ! 不一致：有技能文件缺失或被删"; exit 2; fi
if [ "$dirty" -ne 0 ]; then echo "  ! 远端工作树不干净"; exit 3; fi
exit 0
REMOTE
}

check_state() {
  local wt hd staged_del
  wt=$(find "$REPO" -name SKILL.md -not -path '*/.git/*' | wc -l)
  hd=$(git -C "$REPO" ls-tree -r --name-only HEAD | grep -c 'SKILL.md$' || true)
  staged_del=$(git -C "$REPO" diff --cached --name-status | grep -c '^D' || true)
  info "  本地 HEAD   : $(git -C "$REPO" log --oneline -1)"
  info "  工作树技能数: $wt"
  info "  HEAD 登记数 : $hd"
  info "  暂存区删除数: $staged_del"
  info "  未提交条目  : $(git -C "$REPO" status --porcelain | wc -l)"
  if [ "$staged_del" -ne 0 ]; then
    die "暂存区存在删除条目，拒绝提交（这会让 serverhome 的 MCP 工具消失）"
  fi
  return 0
}

# ---------- 主流程 ----------
MODE="${1:-}"
case "$MODE" in
  --list)
    step "仓库已登记技能"
    git -C "$REPO" ls-tree -r --name-only HEAD | grep 'SKILL.md$' \
      | sed 's#/SKILL.md$##' | sort | sed 's/^/  /'
    info "  合计: $(git -C "$REPO" ls-tree -r --name-only HEAD | grep -c 'SKILL.md$')"
    exit 0 ;;
  --check)
    step "本地状态"; check_state
    step "远端状态"; verify_remote || die "远端校验失败"
    step "结论"
    if [ "$(git -C "$REPO" log --format=%H -1)" = \
         "$(ssh -o BatchMode=yes "$REMOTE_HOST" "git -C $REMOTE_REPO log --format=%H -1")" ]; then
      info "  两侧提交一致 ✅"
    else
      info "  两侧提交不一致 ⚠️ 需要 push 或 pull"
    fi
    exit 0 ;;
  ""|--help|-h)
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 0 ;;
esac

[ -d "$SKILLS_ROOT" ] || die "技能根目录不存在: $SKILLS_ROOT"

declare -a RELPATHS=()
for arg in "$@"; do
  arg="${arg%/}"
  # 解析出仓库内相对路径
  if [ -f "$REPO/$arg/SKILL.md" ]; then
    rel="$arg"
  elif [ -f "$SKILLS_ROOT/$arg/SKILL.md" ]; then
    # 位于仓库外的技能目录 → 迁移进仓库，保持分类层级
    src="$SKILLS_ROOT/$arg"
    # 若路径首段是分类（如 devops/xxx），保持原样；否则放顶层
    rel="$arg"
    dst="$REPO/$rel"
    [ -e "$dst" ] && die "目标已存在: $dst"
    step "迁移 $src → $dst"
    mkdir -p "$(dirname "$dst")"
    mv "$src" "$dst"
  else
    die "找不到技能: $arg （查过 $REPO/$arg 与 $SKILLS_ROOT/$arg）"
  fi
  RELPATHS+=("$rel")
done

step "暂存（按路径，禁用 -A）"
git -C "$REPO" add -- "${RELPATHS[@]}"
git -C "$REPO" diff --cached --name-status | sed 's/^/  /'

check_state

if [ -z "$(git -C "$REPO" diff --cached --name-only)" ]; then
  info "  没有需要提交的变更"
  NEED_COMMIT=0
else
  NEED_COMMIT=1
fi

if [ "$NEED_COMMIT" -eq 1 ]; then
  step "提交"
  MSG="${SKILLS_COMMIT_MSG:-chore(skills): publish ${RELPATHS[*]}}"
  git -C "$REPO" commit -m "$MSG" | sed 's/^/  /'
fi

step "推送 origin/$BRANCH"
git -C "$REPO" push origin "$BRANCH" 2>&1 | sed 's/^/  /'

step "同步到 serverhome"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE_HOST" \
  "git -C '$REMOTE_REPO' pull --ff-only origin $BRANCH" 2>&1 | sed 's/^/  /'

step "同步到 helix（主 LiteLLM 的 mcpChores 读这份）"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$REMOTE_HOST2" \
  "git -C '$REMOTE_REPO2' pull --ff-only origin $BRANCH" 2>&1 | sed 's/^/  /'

step "校验"
verify_remote || die "远端校验失败"

step "发布完成"
info "  技能: ${RELPATHS[*]}"
info "  MCP 无需重启（mcp-server.py 每次 list_tools 重新扫描）"