#!/usr/bin/env bash
# publish.sh — 把技能发布到 mcpChores（LiteLLM MCP）
#
# 链路： ~/.hermes/skills/<cat>/<name>/  →  local_share(仓库)  →  git push
#        →  **并行** pull 到 Helix + Server Home 两处在线检出
#           helix:      ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills
#           serverhome: /srv/dockers/liteLLM.docker/mcps/hermes-chores.mcp/skills
#        （serverhome 2026-12-23 目录迁移 workspace -> /srv/dockers）
#        （主 LiteLLM 在 helix、备在 serverhome；nginx /hermes/ 主要路由到 helix。
#          只更新一台会出现「推送成功但线上还是旧内容」）
#
# 用法：
#   publish.sh <skill-path> [<skill-path> ...]   发布（相对 ~/.hermes/skills 或仓库根）
#   publish.sh --check                           只读校验：本地 + 两台远端是否一致
#   publish.sh --list                            列出仓库中已登记的技能数
#
# 环境变量：
#   SKILLS_REMOTE_TARGETS="host|repo;host|repo"  覆盖远端目标（默认 serverhome + helix）
#   SKILLS_REMOTE_HOST / SKILLS_REMOTE_REPO / SKILLS_REMOTE_HOST2 / SKILLS_REMOTE_REPO2
#                                                 单点覆盖（兼容旧调用）
#   SKILLS_COMMIT_MSG                            提交信息，默认 chore(skills): publish <paths>
#   SKILLS_BRANCH / SKILLS_REPO / SKILLS_ROOT     覆盖仓库/分支
#
# 设计约束（都是踩过的坑）：
#   1. 绝不 git add -A —— curator 会把技能移进 .archive/，工作树比 HEAD 少文件，
#      add -A 会把那些删除一起提交，导致 MCP 工具成片消失。
#      本脚本只按路径 add，并在提交前检查暂存区是否存在 D 条目，有则中止。
#   2. 推送后必须校验每台「工作树 SKILL.md 数 == HEAD 登记数」、工作树干净、HEAD == 本地 HEAD。
#   3. LiteLLM 的 mcp-server.py 每次 list_tools 都重新扫描目录，无需重启。
#   4. 两台远端的 pull 和校验并发执行（背景 ssh + wait），单台失败不阻断另一台，最后汇总报错。

set -euo pipefail

REPO="${SKILLS_REPO:-$HOME/.hermes/skills/local_share}"
SKILLS_ROOT="${SKILLS_ROOT:-$HOME/.hermes/skills}"
BRANCH="${SKILLS_BRANCH:-main}"

# 远端目标列表：host|repo;host|repo
if [ -n "${SKILLS_REMOTE_TARGETS:-}" ]; then
  TARGETS_STR="$SKILLS_REMOTE_TARGETS"
else
  _h1="${SKILLS_REMOTE_HOST:-dr@100.66.66.203}"
  _r1="${SKILLS_REMOTE_REPO:-/srv/dockers/liteLLM.docker/mcps/hermes-chores.mcp/skills}"
  _h2="${SKILLS_REMOTE_HOST2:-dr@100.66.66.102}"
  _r2="${SKILLS_REMOTE_REPO2:-/home/dr/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills}"
  TARGETS_STR="${_h1}|${_r1};${_h2}|${_r2}"
fi
IFS=';' read -r -a TARGET_ENTRIES <<< "$TARGETS_STR"

# 跳过「本机」目标：ssh 到自己常因 known_hosts / 无私钥失败，
# 且本机 skills 目录就是该检出的工作树，pull 本身就多余。
# 匹配依据是本机所有 IP + hostname（如 helix: 100.66.66.102 / 192.168.1.102）。
_LOCAL_IDS=" $(hostname -I 2>/dev/null) $(hostname 2>/dev/null) "
_FILTERED=()
for _t in "${TARGET_ENTRIES[@]}"; do
  _h="${_t%%|*}"; _h="${_h#*@}"
  case "$_LOCAL_IDS" in
    *" $_h "*) printf 'info: 跳过本机目标 %s\n' "$_t" >&2 ;;
    *) _FILTERED+=("$_t") ;;
  esac
done
TARGET_ENTRIES=("${_FILTERED[@]}")
[ "${#TARGET_ENTRIES[@]}" -gt 0 ] || { printf '错误: 无远端目标\n' >&2; exit 1; }

t_host() { printf '%s' "${1%%|*}"; }
t_repo() { printf '%s' "${1#*|}"; }

die()  { printf '错误: %s\n' "$*" >&2; exit 1; }
info() { printf '%s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }

# submodule 的 .git 是文本文件而非目录，用 rev-parse 判断
git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || die "仓库不存在: $REPO"

# ---------- 远端原语（单主机） ----------
remote_pull() {
  local host="$1" repo="$2"
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" \
    "git -C '$repo' pull --ff-only origin $BRANCH"
}

remote_verify() {
  local host="$1" repo="$2"
  ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" bash -s -- "$repo" "${EXPECT_SHA:-}" <<'REMOTE'
R="$1"; EXPECT="${2:-}"
git -C "$R" rev-parse --git-dir >/dev/null 2>&1 || { echo "  远端仓库不存在: $R"; exit 1; }
wt=$(find "$R" -name SKILL.md -not -path '*/.git/*' | wc -l)
hd=$(git -C "$R" ls-tree -r --name-only HEAD | grep -c 'SKILL.md$' || true)
dirty=$(git -C "$R" status --porcelain | wc -l)
sha=$(git -C "$R" log --format=%H -1)
echo "  远端 HEAD   : $(git -C "$R" log --oneline -1)"
echo "  工作树技能数: $wt"
echo "  HEAD 登记数 : $hd"
echo "  未提交条目  : $dirty"
[ "$wt" -eq "$hd" ] || { echo "  ! 不一致：有技能文件缺失或被删"; exit 2; }
[ "$dirty" -eq 0 ] || { echo "  ! 远端工作树不干净"; exit 3; }
if [ -n "$EXPECT" ] && [ "$sha" != "$EXPECT" ]; then
  echo "  ! HEAD 与本地不一致（本地 ${EXPECT:0:7}）"; exit 4
fi
exit 0
REMOTE
}

remote_head_compare() {
  local host="$1" repo="$2"
  local sha
  sha=$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" "git -C '$repo' rev-parse HEAD" 2>/dev/null) || {
    echo "  ! 取不到远端 HEAD"; exit 1
  }
  if [ "$sha" = "$EXPECT_SHA" ]; then
    echo "  HEAD 与本地一致 (${sha:0:7})"
  else
    echo "  HEAD 不一致：远端 ${sha:0:7} ≠ 本地 ${EXPECT_SHA:0:7}"
    exit 4
  fi
}

# ---------- 并行执行：每个 target 一个后台 ssh，统一收集结果 ----------
# stage_parallel <fn> [extra...] —— fn(host, repo, extra...)
stage_parallel() {
  local fn="$1"; shift
  local tmp; tmp=$(mktemp -d)
  local pids=() i=0 t host repo
  for t in "${TARGET_ENTRIES[@]}"; do
    host=$(t_host "$t"); repo=$(t_repo "$t")
    ( "$fn" "$host" "$repo" "$@" ) >"$tmp/$i.out" 2>&1 &
    pids+=($!)
    i=$((i+1))
  done
  local rc_all=0 i=0 rc
  for t in "${TARGET_ENTRIES[@]}"; do
    rc=0
    wait "${pids[$i]}" || rc=$?
    info "--- $(t_host "$t") ---"
    sed 's/^/  /' "$tmp/$i.out"
    if [ "$rc" -ne 0 ]; then
      info "  ! $(t_host "$t") 失败 (rc=$rc)"
      rc_all=1
    fi
    i=$((i+1))
  done
  rm -rf "$tmp"
  return "$rc_all"
}

# ---------- 本地状态 ----------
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
    die "暂存区存在删除条目，拒绝提交（这会让 MCP 工具消失）"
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
    step "远端状态（并行）"
    if ! EXPECT_SHA="" stage_parallel remote_verify; then
      die "远端校验失败（结构/干净性）"
    fi
    step "提交比对（并行）"
    EXPECT_SHA="$(git -C "$REPO" rev-parse HEAD)"
    if stage_parallel remote_head_compare; then
      info "  两侧提交一致 ✅"
    else
      info "  两侧提交不一致 ⚠️ 需要 push 或 pull"
    fi
    exit 0 ;;
  ""|--help|-h)
    sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'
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

step "同步到 Helix + Server Home（并行 pull）"
if ! stage_parallel remote_pull; then
  die "远端并行同步失败"
fi

step "校验（并行）"
EXPECT_SHA="$(git -C "$REPO" rev-parse HEAD)"
if ! stage_parallel remote_verify; then
  die "远端校验失败"
fi

step "发布完成"
info "  技能: ${RELPATHS[*]}"
info "  已并行同步: $(for t in "${TARGET_ENTRIES[@]}"; do printf '%s ' "$(t_host "$t")"; done)"
info "  MCP 无需重启（mcp-server.py 每次 list_tools 重新扫描）"
