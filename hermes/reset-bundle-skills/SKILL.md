---
name: reset-bundle-skills
description: "Reset bundle skills or publish one to the shared MCP corpus."
version: 1.2.0
author: hermes-agent-local
license: MIT
metadata:
  hermes:
    tags: [skills, bundle, reset, restore, manifest, maintenance, batch, sync, publish, mcp]
    related_skills: [bundle-skill-restore-all]
---

# 批量重置 bundled skills

## 何时使用

- 用户明确要"批量 reset 所有 bundled skill"
- 升级后大量 bundled skill 被标记 `user_modified`
- 丢弃所有本地改动，恢复到上游 bundled 版本
- 需要恢复前的 dry-run 清单

## 核心原则

1. **bundle 源只读** — 不修改 `skills/` 里的 bundle 内容。
2. **批量 = 逐个 reset 的循环** — Hermes 没有内置 `--all` 子命令。
3. **优先 dry-run** — 先列出目标，再执行恢复。
4. **明确语义**：
   - `--restore` = 删除用户副本 + 重新从 bundle 复制
   - `--no-restore`/`--rebaseline` = 只清 manifest，保留用户副本

## 推荐流程

### 1. 枚举目标清单

```bash
cat ~/.hermes/skills/.bundled_manifest | sed 's/:.*//'
```

### 2. 批量恢复（一个命令完成）

> ⚠️ 70+ skill 顺序跑约 **76–96s**（2026-06-29 实测 72 个 = 76s），
> 前台 terminal 默认 60s 超时。
> **必须用 `terminal(background=true, notify_on_complete=true)`**。

**优先调用现成脚本** —— `scripts/reset_bundled_skills.py` 已经封装了
"读 manifest → 三路分发 → 逐个 reset/repair → 写日志 → DONE 标记"的完整循环。
脚本位于 skill 自带的 `scripts/` 子目录下（绝对路径：
`~/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py`）。
在 background terminal 中直接调用：

```bash
cd /home/dr/.hermes/hermes-agent && \
  PYTHONPATH=/home/dr/.hermes/hermes-agent \
  /home/dr/.hermes/hermes-agent/venv/bin/python \
  /home/dr/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py --restore
# 或 backup 手动循环：见下
```

**脚本的三路分发**（manifest 里的名字不止在 repo `skills/` 树里，逐个 reset 会漏）：

| manifest 条目在哪 | 脚本动作 | 日志标记 |
|---|---|---|
| repo `skills/` 树 | `reset_bundled_skill(restore=...)` | `OK` |
| `optional-skills/` 且副本有漂移 | `restore_official_optional_skill(restore=True)` | `REPAIRED` |
| `optional-skills/` 且副本已逐字节一致 | 只记基线 | `CANONICAL` |
| 上游已删 / hub 装（两边都没有） | 只报告，不动文件 | `NO-SOURCE` |
| manifest 哈希过期但副本仍与上游一致 | 刷新 manifest 哈希 | `REBASELINED` |

如果脚本不可用（路径漂移、文件被误删），手动循环 fallback：

```bash
# ⚠️ background subshell 不会 source ~/.bashrc，必须用绝对路径
# ⚠️ 2026-06-30 实测：/tmp tmpfs 在 x1tablet 上是 7.7G 满，
#    tee 写到 /tmp 会 No space left on device，必须把日志改到 /home
HERMES=/home/dr/.local/bin/hermes
LOG=/home/dr/.hermes/logs/reset-bundle-$(date +%Y%m%d).log
mkdir -p /home/dr/.hermes/logs
for name in $(cat ~/.hermes/skills/.bundled_manifest | sed 's/:.*//'); do
  echo "$(date +%H:%M:%S) $name" >> "$LOG"
  $HERMES skills reset "$name" --restore --yes >> "$LOG" 2>&1
done
echo "$(date +%H:%M:%S) DONE" >> "$LOG"
```

**脚本必须在 hermes-agent 目录下运行**：

⚠️ 2026-06-30 实测：reset_bundled_skills.py 内部 `from tools.skills_sync import`，
依赖 PYTHONPATH。从 skill 自身目录运行会 ModuleNotFoundError。
**必须**同时满足两件事：(a) cd 到 hermes-agent/ 源码树，(b) 把该目录
加进 PYTHONPATH。仅 `cd` 不会自动注入路径，仍会报 ModuleNotFoundError。
必须用 venv 里的 python（系统 python3 通常没装 hermes 的依赖）：

```bash
PYTHONPATH=/home/dr/.hermes/hermes-agent \
  /home/dr/.hermes/hermes-agent/venv/bin/python \
  ~/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py --restore
```

2026-07-02 实测：`python3 reset_bundled_skills.py` → ModuleNotFoundError；
补上 PYTHONPATH 后 72 个 skill 11s 内全部 OK。

### 3. 验证

```bash
LOG=/home/dr/.hermes/logs/reset-bundle-$(date +%Y%m%d).log
tail -1 "$LOG"     # 末行是汇总：DONE restored=N repaired=N canonical=N no_source=N rebaselined=N failed=N

# 各动作分类计数
grep -oE "^(OK|FAIL|REPAIRED|CANONICAL|NO-SOURCE|REBASELINED)" "$LOG" | sort | uniq -c

# Parse 错误 smoke test（必须）—— 重置后任何 skill 的 frontmatter
# 或 references 损坏都会在这里暴露
hermes skills list 2>&1 | grep -iE "error|invalid|warn" | head -10
hermes skills list 2>&1 | wc -l               # 约 100 行（bundled + local + local_share）
```

> ⚠️ **判定成功要看末行 `failed=0`**，不要 grep "Restored" —— 脚本的日志标记是
> `OK`/`REPAIRED`/`CANONICAL`/`NO-SOURCE`/`REBASELINED`，没有 "Restored" 字样。
> `NO-SOURCE` 不是失败，是"上游已删或 hub 装的 skill"，脚本刻意保留其 manifest
> 条目作为 provenance（删掉条目会让副本被误读成用户自建）。
>
> ⚠️ 日志写 `/home/dr/.hermes/logs/`，**不要写 /tmp**（x1tablet 的 /tmp 是 8G tmpfs，可能写满）。

### 3.5 cron `script` 入口（每日技能维护）

定时任务用 `script` 字段时，逻辑本体是技能内的 `scripts/reset_bundled_daily.sh`（跑上面的 `reset_bundled_skills.py --restore`，并输出 `RESET_RC` / `DONE_LINE` / `OK_NAMES` / `FAIL_COUNT` 摘要，stdout 自动注入 agent 上下文）。

Hermes cron 只允许 `script` 填 `$HERMES_HOME/scripts/` 下的**相对文件名**，所以每台主机只放一个两行 shim：

```bash
# ~/.hermes/scripts/reset-bundled-daily.sh（chmod +x）
#!/usr/bin/env bash
exec "$HOME/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_daily.sh" "$@"
```

改逻辑只改技能里的脚本并发布（`mcp-skills-publish`），不要改各主机的 shim。脚本自己探测 `venv/bin/python` 或 `.venv/bin/python`，日志写到 `~/.hermes/logs/reset-bundle-YYYYMMDD.log`。

### 4. （可选）重建 manifest 基线

如果只想清除 manifest 的变更标记而不删除本地副本：

```bash
hermes skills reset <name> --restore --rebaseline
```

> ⚠️ **不存在 `hermes skills sync` 子命令** —— 截至 `hermes` v0.17.0（2026-06），
> `skills` 的子命令是 `browse search install inspect list check update audit
> uninstall reset list-modified diff opt-out opt-in repair-official publish
> snapshot tap config`。Manifest 基线由 `reset --restore` 自身隐式重建，无需额外命令。
> 误用 `hermes skills sync --quiet` 会得到：
> `argument skills_action: invalid choice: 'sync'`

## 发布一个新 skill 到 serverhome 的 mcpChores

用户说「总结技能，放到 local_share，同步到 mcp」时的完整链路。**先读这一节，不要靠猜路径。**

### 1. 找到 mcpChores 实际消费的目录

它**不在** `~/workspace/hermes-chores.mcp` —— 那是 x1tablet 上的父仓库，serverhome 上没有这个目录。真实链路是 LiteLLM 容器内的 stdio MCP：

```bash
# config.yaml 里 mcpChores → args: [/mcps/hermes-chores.mcp/mcp-server.py]
grep -n -A4 'mcpChores' ~/workspace/liteLLM.docker/config.yaml
# docker-compose.yml 里：- ./mcps:/mcps   → 宿主机就是 LiteLLM 目录下的 mcps/
```

所以 serverhome 上的 skills 检出固定在：

```
~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills
```

⚠️ **不要在 serverhome 上跑递归 `find /home/dr`** —— 目录太大，会吃满一次 180s 超时白等一轮。按上面两条命令直接定位。

### 2. 迁移 + 提交（x1tablet 侧）

把 skill 目录移进 `~/.hermes/skills/local_share/<分类>/<name>/`（分类目录不存在就建），然后**逐路径 add**：

```bash
cd ~/.hermes/skills/local_share
git add <分类>/<name>
git diff --cached --name-status | grep -c '^D'   # 必须是 0
git commit -m "feat(<分类>): add <name> skill"
git push origin main
```

工作树里那上百个 ` D` 是 curator 把 skill 搬进 `.archive/` 留下的，不是本次改动 —— **不要 `git add -A`**（见下方表格）。

### 3. serverhome 侧拉取

```bash
S=~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills
git -C "$S" pull --ff-only origin main
git -C "$S" status --porcelain | wc -l    # 应为 0
```

### 4. 验证 MCP 已能看见 —— **不需要重启 LiteLLM**

`mcp-server.py` 的 `handle_list_tools()` **每次请求都重新** `load_entries(CONTENT_DIR)`，没有任何缓存（`grep -nE 'cache|lru_cache' mcp-server.py` 无命中），所以拉完即生效。不要为此重启 LiteLLM —— 那会连带影响全队的模型路由。

不用 MCP 客户端也能验，直接 import 那个脚本：

```bash
cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp && python3 -c "
import importlib.util
spec = importlib.util.spec_from_file_location('m','mcp-server.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
es = m.load_entries(m.CONTENT_DIR)
print('技能总数:', len(es))
print('命中:', [e['name'] for e in es if 'SEARCH' in e['name']])
"
```

三方数字必须一致：`len(es)` == `find "$S" -name SKILL.md -not -path '*/.git/*' | wc -l` == `git -C "$S" ls-tree -r --name-only HEAD | grep -c 'SKILL.md$'`。不一致就是有 skill 没推上去或被误删。

## 常见坑

| 问题 | 正确做法 |
|------|----------|
| 把 `--yes` 当成 reset 参数 | reset 参数是 `--restore` |
| 前台跑 70+ skill 循环超时 | 用 `terminal(background=true, notify_on_complete=true)` |
| 恢复后 bundle 版本还在 user_modified | 重建 manifest：`hermes skills reset --restore --rebaseline` |
| 误以为 `--all` 存在 | Hermes 只支持逐个 reset，外部循环是唯一批量方式 |
| `hermes skills sync --quiet` 想重建 manifest | 不存在 `sync` 子命令；`reset --restore` 已隐式重建 |
| 批量循环里 `hermes: command not found` | 即使 `~/.bashrc` 有 `export PATH="$HOME/.local/bin:$PATH"`，**background subshell 也不会 source 它** —— 用绝对路径 `HERMES=/home/dr/.local/bin/hermes` 或显式 export |
| **忽略 `scripts/reset_bundled_skills.py` 现成脚本，自己重写 shell 循环** | skill 目录里已有封装好的 Python 脚本。先看 `scripts/`，再看 `references/`，最后才手写循环。脚本路径：`~/.hermes/skills/local_share/hermes/reset-bundle-skills/scripts/reset_bundled_skills.py`（绝对路径以 `~/.hermes/skills/local_share/hermes/reset-bundle-skills/` 为准，bundle 路径会随版本变化） |
| **误以为 `related_skills: daily-system-maintenance` 是已存在的 skill** | 那是个 planned umbrella，从未落地。**四步曲 cron 直接注入 prompt，不依赖该 skill**。已把 `related_skills` 指向 `bundle-skill-restore-all`（本技能的反向指针） |
| **耗时估算偏差**：实际 72 个 = 76s（不是 ~96s） | 用 `notify_on_complete=true` 后台跑，不要前台 60s 死等 |
| **`tee` 写到 /tmp 报 `No space left on device`** | x1tablet 上 /tmp 是 8G tmpfs，cron 启动时可能 100% 满（用户不可见文件撑满）。**永远把循环日志写到 `/home/dr/.hermes/logs/reset-bundle-YYYYMMDD.log`**，不要写 /tmp |
| **`cd hermes-agent` 后仍报 `ModuleNotFoundError: No module named 'tools'`** | 2026-07-02 实测：`cd` 不会自动把 cwd 加进 `sys.path`，`from tools.skills_sync import` 仍找不到模块。**必须显式 `PYTHONPATH=/home/dr/.hermes/hermes-agent`**，并且用 venv 里的 python：`/home/dr/.hermes/hermes-agent/venv/bin/python`。系统 `python3` 缺少 hermes 依赖也会失败 |
| **reset_bundled_skills.py 报 `ModuleNotFoundError: No module named 'tools'`** | 脚本内部 `from tools.skills_sync import`，必须 `cd /home/dr/.hermes/hermes-agent && python3 ...` 运行。从 skill 自身目录或 cron cwd 跑都会失败 |
| **reset_bundled_skills.py 报 `ImportError: cannot import name 'reset_bundled_skill' from 'tools.skills_sync'`**（2026-11-27 实测） | `reset_bundled_skill` 已从 `tools.skills_sync` 移到 `tools.skills_sync_bundled_ops`。脚本里拆成两行 import：`from tools.skills_sync import _discover_bundled_skills, _get_bundled_dir` + `from tools.skills_sync_bundled_ops import reset_bundled_skill` |
| **批量 reset 大量返回 `FAIL bundled_missing`**（2026-11-27 实测） | 该 skill 在 repo `skills/` 树里没有副本（只存在于 `optional-skills/`）。`reset` 只能解析 repo 树内的路径 → 改用 `hermes skills repair-official <name> --restore --yes` 恢复，会自动备份到 `~/.hermes/skills/.restore-backups/official-optional-<ts>` |
| **reset 只跑一遍不够**：manifest 里的可选 skill 不在 bundle 目录 | 遍历 `.bundled_manifest` 全部名字（`sed 's/:.*//'`），而不是只跑 `_discover_bundled_skills(bundled_dir)` 返回的子集——后者只覆盖 repo 内的 44 个 |
| **`bundled_missing` 不是失败，是"这个 skill 在 optional-skills/ 里"**（2026-11-29 实测） | manifest 53 条里只有 13 条在 repo `skills/` 树，21 条在 `optional-skills/`。`reset_bundled_skill()` 返回 `bundled_missing` 时改调 `restore_official_optional_skill(name, restore=True)` 即可，**21 条全部恢复且与上游逐字节一致**。只有既不在 repo 树也不在 optional 的才是真失败（2026-11-29：19 条，全是 hub 装的或上游已删） |
| **`hermes skills sync --quiet` 报 `invalid choice: 'sync'`** | 2026-11-29 再次确认：不存在 `sync` 子命令。重建 manifest 基线用 `hermes skills reset <name> --restore --rebaseline`，或直接 `reset --restore`（隐式重建）。见下方"关于 `hermes skills sync`" |
| **`git add -A` 会连带提交 curator 的删除**（2026-12-04 实测） | `local_share` 工作树长期有 **120 个 ` D` 状态**文件（curator 搬走的 skill，在 `~/.hermes/skills/.archive/` 里仍存活，且 serverhome 的 mcpChores live submodule 还在用）。`git add -A` 会把这 120 个删除一起提交并推上远端 → serverhome 的 MCP 工具集体消失。**正确做法**：先 `git status --short \| grep -vE "^ ?D"` 确认只有 ` M` 行，再逐路径 `git add <path>`。提交后用 `git show --name-status --format="" HEAD \| grep -c "^D"` 自验 == 0 |
| **`git diff --stat` 会把 120 个删除混进统计** | 看改动量必须用 `git diff --stat -- <具体路径>` 或先过滤 ` D` 行，否则行数统计被删除量淹没，看不出真实改动规模 |
| **`repair-official` 成功但你的 grep 判成失败**（2026-11-30 实测） | 成功文案是 `Official optional skill repair complete.`（不是 "Restored"/"ok"）。若用 `grep -qiE 'restored\|✓\|ok\|success\|repaired'` 判定，21 条真成功会被误判为 FAIL。判定用**精确两分法**：有 `Official optional skill repair complete.` = 成功；有 `Official optional skill not found:` = 真失败；两者都没 = 看别的错误 |
| **`.restore-backups` 里的 SKILL.md 会漏进 `hermes skills list`**（2026-11-30 实测，2026-12-01 已修） | `agent/skill_utils.py` 的 `EXCLUDED_SKILL_DIRS` 含 `.archive`/`.curator_backups` 但**不含 `.restore-backups`** → 备份里的 skill 会被当成活跃 skill 上报，污染 skill prompt。判断：`hermes skills list \| grep restore-backups` 有输出即为中招。**修法**：把 `".restore-backups"` 加进 `EXCLUDED_SKILL_DIRS` —— 一举同时解决 phantom skill 上报**和**备份目录逐日套娃（备份目录被排除后不再被 `_move_to_restore_backup` 扫到，新备份不会把旧备份再包一层）。⚠️ **这个补丁目前只是 hermes-agent 工作树里的未提交改动**（`cd ~/.hermes/hermes-agent && git diff -- agent/skill_utils.py` 可见 4 行新增），`hermes update` 会把它连同 detached HEAD 一起重置掉 → 抹掉后 `hermes skills list` 立刻重新上报 phantom skill、备份目录重新开始套娃。**每次升级后都要重新打这个补丁** |
| **删 manifest 条目 = 毁掉 provenance**（2026-12-01 实测） | manifest 条目是"这个副本源自上游"的唯一记录。`--rebaseline` 若对 optional / no-source 名字执行 `del manifest[name]`，副本就会退化成用户自建 skill（`list-modified` 不再追踪它）。**正确做法**：副本仍与上游逐字节一致时，刷新 manifest 哈希（`REBASELINED`），**不删条目** |
| **每次 repair-official 都会把旧备份再套一层**（2026-11-30 实测） | `restore_official_optional_skill()` 的 `backup_root` 固定在 `<skills>/.restore-backups/official-optional-<ts>/`，而 `_move_to_restore_backup()` 移动的是**上一次备份目录里的同名 skill**（`_iter_active_skill_mds` 也会扫到备份目录）→ 目录逐日嵌套变深。实测 8 个备份目录已产生 13 层 `.restore-backups` 嵌套。清理时只删最外层一层即可，别递归删 |
| **要判断"是否真的被改过"，用 `hermes skills list-modified` 而不是比对文件** | 2026-11-29 实测：`list-modified` 输出 *"No user-modified bundled skills — everything tracks upstream"*。手工 diff 会因为 manifest 记的是 hash、目录路径推导方式不同而误报 drift（踩过两次假报警：`DIFFERS` ×13、`MISSING` ×31） |
| **改 skill 前先确认它不是远端 submodule 的一部分** | `~/.hermes/skills/local_share` 的 remote `git@github.com:yansinan/mcp.skills.git` 同时是 `~/workspace/hermes-chores.mcp` 的 **git submodule**（`.gitmodules: path=skills`），且 serverhome 的 `mcpChores` MCP 直接 `stdio` 跑 `/mcps/hermes-chores.mcp/mcp-server.py`（它扫 `skills/` 目录）。工作树里的删除如果提交上去，会让 serverhome 的 mcpChores live submodule 丢文件。判断方法：`git ls-tree -r --name-only origin/main \| wc -l` 对比提交前后的文件数 |
| **`local_share` 工作树比 HEAD 少几十个文件 ≠ 要删**（2026-11-30 实测） | curator 会把 skill 搬到 `~/.hermes/skills/.archive/`，导致 local_share 工作树出现大量 ` D`。这些 skill **在 serverhome 的 mcpChores 里仍在服役**（实测 `docker exec litellm ls /mcps/hermes-chores.mcp/skills/` 能看到 `browser-content-extraction`/`skill-curation`/`user-preferences`/`back-end` 等）。**提交必须逐路径 `git add <file>`，禁用 `git add -A`** —— 否则会把这 30 个 skill 从远端删掉，serverhome 的 MCP 工具随之消失 |
| **ccr 把 terminal 输出压成空字符串** | `df -h`、`ls -la /tmp/` 等长输出可能被 headroom ccr 压到 <1KB。绕道：把输出 redirect 到 `/home/dr/.hermes/_chk.txt`，用 `read_file` 读出，或 `split -l 1` 拆成单行文件逐行 read |
| **cron 里 `notify_on_complete=true` 不可用**（2026-12-02 实测） | 一次性 runner（cron job / `hermes -z` / Kanban worker）收不到异步完成通知：`terminal` 返回 `notify_unsupported: ... one-shot runner ...`。**仍要用 `background=true`**（前台 60s 必超时），改用 `process_manage(action='wait'|'poll')` 取结果，或直接读脚本自己写的日志文件（`/home/dr/.hermes/logs/reset-bundle-YYYYMMDD.log`） |
| **cron 里 `execute_code` 被拒**（2026-12-02 实测） | 无人在场时 `execute_code` 被 `approvals.cron_mode` 拦截：`BLOCKED: execute_code runs arbitrary local Python ... Cron jobs run without a user present to approve it`。**cron 脚本一律用 `terminal` 工具**，别写 `from hermes_tools import terminal` 的 Python 包装 |
| **cron 提示词里写死的 `/tmp` 日志路径和 `hermes skills sync`**（2026-12-05 实测） | 定时任务 prompt 常沿用旧写法：`/tmp/reset-bundle-$(date +%Y%m%d).log`（x1tablet /tmp 满 → 写失败）和 `hermes skills sync --quiet`（子命令不存在 → `invalid choice: 'sync'`）。**以本技能为准**：日志写 `/home/dr/.hermes/logs/`，基线重建靠 `reset --restore` 隐式完成 |
| **cron 里 `background=true` 跑脚本比预期快得多**（2026-12-05 实测） | 53 条 manifest 用现成脚本 `--restore` 全程 **<10s**（不是 skill 早期记的 76–96s —— 那是逐个 fork `hermes` CLI 的 shell 循环耗时）。Python 脚本直接调 `tools.skills_sync*` 函数，省掉 53 次进程启动。用脚本时 `background=true` 只是保险，不是必需 |
| **判定成功不要看 `grep -c Restored`**（2026-12-05 再次确认） | 提示词模板里写的 `grep -c "Restored" /tmp/reset-bundle-*.log` 在真实日志里**永远返回 0** —— 脚本标记只有 `OK`/`REPAIRED`/`CANONICAL`/`NO-SOURCE`/`REBASELINED`。唯一可信判据是末行 `failed=0` |
| **每条 `hermes` 命令都先吐一行 `hermes: a source update is unfinished; run 'hermes update' from a shell to finish it`**（2026-12-06 实测） | 残留的 0 字节锁文件 `~/.hermes/.hermes-update-in-progress.lock`（实测 mtime 11-11）+ `~/.hermes/.hermes-update-paused-gateways.lock`（11-20）导致的。**不影响 reset**（2026-12-06：53 条 manifest 全部 `failed=0`），只是噪音，别把它当成 reset 失败。要清掉需由用户执行 `hermes update`；**cron 里不要自作主张跑 update**（会改 agent 自身代码、且工作树有未提交补丁，见上一行） |
| **cron 里 `git push` 到 main 被审批层拦截**（2026-12-11 实测） | `approvals.cron_mode` 拦截远端写：`BLOCKED: Command writes to a remote repository (git push to main/master ...)`。**不是网络故障** —— `git ls-remote origin main` 同时能成功返回，SSH 认证是好的。cron 里**不要绕道**（`--receive-pack`、改 remote URL、裸 `git push` 到临时分支都不行，且被明令禁止换路线重试）。正确做法：**本地 commit 保留**，简报里写明「commit 已落地，push 待用户执行」并给出 `git push origin main`。本地 `git commit` 本身不被拦 |
| **cron prompt 里的旧指令会误导，别照抄**（2026-12-13 实测） | 本技能 cron 的 prompt 模板写的是 `grep -c "Restored"` 判成功、`hermes skills sync --quiet` 重建基线、日志写 `/tmp`、70+ skill 需 76–96s —— **四条全是旧的**。以本技能正文为准：判成功看末行 `failed=0`；`sync` 子命令不存在（基线由 `reset --restore` 隐式重建）；日志写 `/home/dr/.hermes/logs/`；用 `scripts/reset_bundled_skills.py` 时 53 条 <10s 跑完 |
| **恢复后必查 `.restore-backups` 补丁是否还在**（2026-12-13 实测） | `agent/skill_utils.py` 的 `EXCLUDED_SKILL_DIRS` 加 `".restore-backups"` 是**未提交的工作树改动**，`hermes update` 会连同 detached HEAD 一起重置掉。每次跑完 reset 后验：`cd ~/.hermes/hermes-agent && git diff --stat -- agent/skill_utils.py` 应显示 4 行新增；`hermes skills list \| grep -c restore-backups` 应为 0（>0 说明补丁被抹、phantom skill 已回来） |
| **53 条 manifest 的三路分布是稳定的，别把它当异常**（2026-12-13 实测） | 53 条里 **13 条在 repo `skills/` 树**（→ `OK`）、**21 条在 `optional-skills/`**（→ `CANONICAL`，副本与上游逐字节一致）、**19 条两边都没有**（→ `NO-SOURCE`，上游已删或 hub 装）。脚本刻意保留这 19 条的 manifest 条目作 provenance。**`NO-SOURCE` 不是失败**，只要末行 `failed=0` 就是全绿。不要为了「消灭 NO-SOURCE」去删 manifest 条目 —— 那会让副本退化成用户自建 skill |
| **`local_share` 提交必须逐路径 `git add`**（2026-12-11 再次实测） | 工作树有 **103 个 `D`** 是 curator 把 skill 搬去 `.archive/` 留下的，不是本次改动。`git add -A` 会把 103 个删除一起提交 → serverhome 的 mcpChores MCP 工具集体消失。**正确流程**：`git add <具体路径>` 逐个加 → `git diff --cached --name-status \| grep -c "^D"` 自验 == 0 → commit。提交后仍应剩下那 103 个 `D` 未提交（这是正常的） |
| **提交后用「文件数只增不减」证明没误删**（2026-12-13 实测） | 比 `git status` 更硬的自验：`git ls-tree -r --name-only origin/main \| wc -l` 与 `git ls-tree -r --name-only HEAD \| wc -l` 对比。2026-12-13 实测 207 → 213（+6 新文件），且 `git diff --name-status origin/main..HEAD` 只有 `A`/`M` 行、**零 `D`** —— 证明 serverhome 端 mcpChores 的 MCP 工具不会消失。单纯看「`grep -c "^D"` == 0」只看当前 commit，换个基线（origin/main）再比一次更可靠 |
| **cron 的 `deliver` 目标必须实测能用，别照抄模板**（2026-12-13 实测） | `deliver: all` 在本机解析出**零个**目标（所有插件的 home chat_id 都为空）→ 简报从未送达，**连续 32 次投递全失败**（2026-11-12 起）。`deliver: origin` 也失败：origin 平台是 `webui`，而 `Platform('webui')` 不是合法平台（`Unknown or unregistered plugin platform: webui`）。**唯一实测可用的是 `deliver: inbox`** —— 把该次运行的文件进 Hermes Inbox，`state.db` 里该 session 带上 `cron_inbox` 标记，可读可回。**改投递目标后必须实跑一次验证** `deliveries.db` 的 `status='delivered'` |
| **cron prompt 里的模型名会与实际运行模型脱节**（2026-12-13 实测） | prompt 写死「模型 subscripe / provider custom:headroom」，但 job 实际跑的是 `cheep`/`custom:litellm` —— `usage_audit.jsonl` 里 12-08 起就全是 `cheep`。简报照抄模板会**连续 5 天报告错误的模型名**。**正确做法**：prompt 不写死模型名，改为让 agent 从 `~/.hermes/cron/jobs.json` 读该 job 的真实 `model` 字段；查不到就写「未确认」，不许猜 |
| **改 cron 的模型要同时改 job 的 pin 和 prompt**（2026-12-13 实测） | 两者是**独立**的：prompt 只是文字，改它不会改运行时模型。真正决定模型的是 job 的 `model`/`provider` 字段（`hermes cron edit <id> --model X --provider Y`）。改完用 `resolve_runtime_provider(requested=..., target_model=...)` 验一次 provider/base_url/model 是否如预期，别只信 `--edit` 的成功回执 |
| **`subscripe` 与 `cheep` 是不同模型，别当别名**（2026-12-13 实测） | LiteLLM 上游实测：`subscripe` → `minimax/MiniMax-M4`，`cheep`/`cheap` → `minimax/MiniMax-M3.1-Flash`。**计费差别巨大**：SpendLogs 里 M4 累计 **850 次调用 / 90M prompt token，spend = $0**（缓存命中率高，83M 是 cached）；M3.1-Flash **9000 次 / 1.01B token，spend = $27.47**。要长文档任务（prompt 动辄 10M+ token）就别换成按量计费的别名 |
| **旧脚本 import 已迁走的符号 → 改转发 shim，不删文件**（2026-12-13 实测） | `local_share/hermes-chores/bundle_skill_restore_all/scripts/restore_all.py` import `tools.skills_sync.reset_bundled_skill`，该符号 2026-11-27 已移到 `tools.skills_sync_bundled_ops` → 脚本**必然 ImportError、完全跑不起来**。安全红线不许删用户文件，所以正确修法是把它改成**转发 shim**（`runpy.run_path` 调 canonical 脚本 + 打 deprecation 提示 + 映射旧 flag `--check`→`--dry-run`）。**改完必须实跑验证**：`python3 restore_all.py --dry-run` 应输出 53 个 manifest 名字。**注意路径深度**：`parents[2]` 是 `hermes-chores/`、canonical 在 `parents[3]/hermes/...` —— 写完先跑一遍，别靠推理 |

> `hermes skills sync` 不存在；`reset --restore` 已隐式重建 manifest。只需清变更标记时用 `hermes skills reset <name> --restore --rebaseline`。

## 参考文件

- `references/batch-reset-bundled-skills.md`：行为边界和语义说明

> mcpChores 调用：`{"list": true}` 列全部附件（references/ scripts/ templates/），`{"file": "references/x.md"}` 读附件（可只写文件名），留空返回本正文。
