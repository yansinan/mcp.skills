---
name: mcp-skills-publish
description: Use when publishing a skill to any of serverhome's MCPs.
---

# 发布技能到 serverhome 的 MCP

serverhome 上跑着多个 MCP（`mcpChores` / `mcpSway` / `mcpCode` / `deepseek-search` / `minimax-search`），**每个都有自己的仓库和服务端目录**。先确定技能属于哪个 MCP（见下节「技能住在哪个 MCP」），再走对应的链。走错了表现是「改完、推送成功、MCP 返回的还是旧内容」。

`mcpChores` 这条链：

```
~/.hermes/skills/<分类>/<name>/         工作副本（Hermes 本地加载）
        ↓  publish.sh（按路径 add）
~/.hermes/skills/local_share/           git 仓库 = hermes-chores.mcp 的 submodule
        ↓  git push origin main
github.com:yansinan/mcp.skills.git
        ↓  publish.sh 并行 pull --ff-only（两台同时，各自校验 HEAD==本地 + 工作树干净）
├─ helix:      ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills   （主 LiteLLM，nginx /hermes/ 主要路由）
└─ serverhome: /srv/dockers/liteLLM.docker/mcps/hermes-chores.mcp/skills  （备 LiteLLM；2026-12-23 目录迁移 workspace→/srv/dockers）
        ↓  容器内 bind-mount 为 /mcps/hermes-chores.mcp/skills
LiteLLM → mcpChores MCP → 每次 tools/list 重新扫描目录，无需重启
```

## 服务端的 Hermes 也读同一份（`local_share` 软链）

helix / serverhome 的 `~/.hermes/skills/local_share` 是指向各自那份 `mcps/hermes-chores.mcp/skills` 的**符号链接**（helix `~/workspace/liteLLM.docker/...`，serverhome `/srv/dockers/liteLLM.docker/...`）（与 MCP 容器 bind-mount 的目录是同一份）。所以并行 pull 一次，两台的 Hermes 技能和 LiteLLM MCP 工具同时更新；不要另建独立 clone 或第二套同步。软链必须指向本机路径，不能指向另一台。

- Hermes 加载器 `agent/skill_utils.py:iter_skill_index_files` 用 `os.walk(..., followlinks=True)`（带软链环检测），**会**遍历软链目录；`tools/skills_sync.py:_iter_skill_mds` 用 `root.rglob("SKILL.md")`，**不**下钻软链的分类目录——判断「Hermes 是否发现」只能用前者，不要用 rglob 数。
- 验收用 Hermes 自己的 venv python（三台都是 `~/.hermes/hermes-agent/venv/bin/python`；`serverhome` 可能没有 `.venv`）：

```python
import sys; from pathlib import Path
sys.path.insert(0, str(Path.home() / ".hermes/hermes-agent"))
from agent.skill_utils import iter_skill_index_files
paths = list(iter_skill_index_files(Path.home() / ".hermes/skills", "SKILL.md"))
print(len(paths), sum("local_share" in p.parts for p in paths))
```

- curator 风险：两台 `curator.enabled: true`；若它把软链目录里的技能挪进 `~/.hermes/skills/.archive`，会弄脏 git 检出并减少 MCP 工具（x1tablet 已发生 26 个）。工作树出现 `D` 先查 `.archive` 里有没有同名目录。

## 用法

```bash
# 真身在技能里（随 local_share/MCP 共享），用技能相对路径或绝对路径都行
S=~/.hermes/skills/local_share/hermes/mcp-skills-publish/scripts/publish.sh
# x1tablet 上的 ~/Scripts/mcp-skills-publish 只是它的软链，方便手敲；别的主机不需要这个软链

$S --check                      # 只校验，不改任何东西
$S --list                       # 列出仓库已登记技能
$S devops/mergerfs-pool         # 发布一个已存在的技能
$S hermes/new-skill other/skill # 发布多个
```

- 参数是**相对 `~/.hermes/skills` 或仓库根的路径**。
- **不要手敲 git 序列。** 这套流程存在的唯一理由就是「每次都重新摸索太费 token」——需要新行为时改 `scripts/publish.sh`，不要在会话里临时拼 `git add/commit/push` + ssh pull。脚本改动本身就是一次正常发布。（这条针对 `mcpChores`，它有脚本；其它 MCP 没有脚本，按下节的显式命令走。）
- 技能若还在仓库外（如 `devops/xxx`），脚本会先 `mv` 进仓库再提交。
- 提交信息可用 `SKILLS_COMMIT_MSG` 覆盖，默认 `chore(skills): publish <paths>`。
- **在 helix 本机发布时**，默认第二个 target `dr@100.66.66.102`（本机自己，ssh 到本机常因 known_hosts / 无私钥失败）由脚本按本机 IP/hostname 自动跳过，不必再设 `SKILLS_REMOTE_TARGETS`（本机 `~/.hermes/skills/local_share` 已是该检出的软链/工作树）。
- **push 被拒（non-fast-forward）且本地是 detached HEAD**（submodule）：`git fetch origin main && git rebase origin/main && git push origin HEAD:main`；push 失败时脚本不会做远端 pull，需手动补：`ssh dr@100.66.66.203 "git -C /srv/dockers/liteLLM.docker/mcps/hermes-chores.mcp/skills pull --ff-only origin main"`，再比两边 `git log --oneline -1` 一致。
- **线上验收**：`tool_call mcpChores_<技能名下划线> {"grep": "..."}` —— `grep` / `file` 只扫**附件**（references 等），**不扫 SKILL.md 正文**；验证正文改动直接不带参调用看返回内容。

## 它替你做的校验

| 检查 | 为什么 |
|---|---|
| 提交前查暂存区有无 `D` 条目，有则**直接中止** | 见下方第一条坑 |
| 推送后比对远端「工作树 SKILL.md 数 == HEAD 登记数」 | 数量不等说明有技能丢失 |
| 校验远端 `git status` 干净 | 有未提交变更说明上次 pull 不完整 |
| `--check` 比对两侧 commit hash | 一眼看出是否同步 |

**`--check` 输出里「本地工作树技能数 < HEAD 登记数」是正常状态，不是故障。** 本机 curator 把技能移进 `.archive/`，本地看到 14/40 这类数字属预期；判据是「暂存区删除数 == 0」和「未提交条目」中是否有意外变更。远端的判据才是「工作树 == HEAD」，脚本自动查。不要为了让本地数字相等而 `git checkout` 恢复文件，那会把归档技能重新灌回工作树。

## 技能住在哪个 MCP —— 先定位再发布

`skill_manage` 只能改**当前 profile** 里的技能。MCP 提供的技能（`skills_list` 里叫 `mcp<Server>_<name>`，`skill_view` 返回的 `path` 指向 `~/workspace/<repo>/skills/...`）不在 profile 里，`skill_manage` 会拒：`Skill '<name>' not found in active profile 'default'`。**被拒 ≠ 不能改**——直接改它的检出文件，然后走对应的发布链。

三步定位，别猜：

```bash
# 1 本地检出在哪、属于哪个仓库
find ~/workspace -maxdepth 4 -type d -name "<skill>"
git -C <检出目录> remote -v                     # 得到 github 仓库地址与分支

# 2 serverhome 上服务端读哪个目录
ssh dr@100.66.66.203 'ls -d /srv/dockers/liteLLM.docker/mcps/*/'
ssh dr@100.66.66.203 'grep -A6 "<mcp名>:" /srv/dockers/liteLLM.docker/config.yaml'
#    args 形如 [/mcps/<mcp名>/<server>.py]  =>  宿主目录 /srv/dockers/liteLLM.docker/mcps/<mcp名>/
#    docker-compose 的 ./mcps:/mcps 把它映射成容器里的 /mcps

# 3 那个目录是不是 git 检出（决定怎么同步）
ssh dr@100.66.66.203 'cd /srv/dockers/liteLLM.docker/mcps/<mcp名> && git remote -v && git log --oneline -1'
```

已知的两类链：

| MCP | 本地检出 | 仓库 | 服务端目录 |
|---|---|---|---|
| `mcpChores` | `~/.hermes/skills/local_share` | `yansinan/mcp.skills.git` | `mcps/hermes-chores.mcp/skills` |
| `mcpSway` / `mcpCode` 等 | `~/workspace/<mcp名>` | `yansinan/<mcp名>.git` | `mcps/<mcp名>/skills` |

`mcpChores` 走 `scripts/publish.sh`；第二类是**普通 git 检出**（常常还是 liteLLM.docker 的 submodule），同步就是推送 + 服务端 pull：

```bash
git add <只点名的路径>                    # 禁 -A
git commit -m "..."
git push origin master

ssh dr@100.66.66.203 'cd /srv/dockers/liteLLM.docker/mcps/<mcp名> && \
  git fetch origin --quiet && \
  { [ "$(git rev-parse --abbrev-ref HEAD)" = HEAD ] && git checkout master --quiet || true; } && \
  git pull --ff-only origin master'
```

submodule 的 HEAD 常是 detached，`git pull` 会直接失败——先判 `--abbrev-ref HEAD` 返回 `HEAD` 再切分支。

**验证线上，不要验证磁盘。** 服务端读的是它自己那份 checkout：

```
tool_call <mcp>_<skill>        # 看返回内容里有没有你新写的那句
```

**要不要重启服务，用代码判断不要猜：**

```bash
grep -nE "def load_entries|lru_cache|rglob|glob" /srv/dockers/liteLLM.docker/mcps/<mcp名>/<server>.py
```

`rglob` / `load_entries` 出现在请求处理路径里 ⇒ 每次重扫、不缓存、**pull 完即生效**。重启 LiteLLM 是全机群动作（影响所有模型路由），没有缓存证据不要做。

## 必须记住的坑

**1. 永远不要 `git add -A`。**
x1tablet 的工作树里，curator 会把技能移进 `.archive/`，于是工作树比 HEAD 少几十个文件（实测：工作树 14 个 / HEAD 40 个 / 110 个未提交变更其中 107 个是 `D`）。`add -A` 会把这一百多个删除一起提交，推上去之后 **serverhome 的 MCP 工具成片消失**。脚本只按路径 `add -- <paths>`，并在提交前检查暂存区。

**2. `.git` 是文件不是目录。**
`local_share` 是 `hermes-chores.mcp` 的 submodule，`.git` 是一行 `gitdir:` 文本。判断仓库是否存在必须用 `git -C <dir> rev-parse --git-dir`，不能用 `[ -d "$dir/.git" ]`。

**3. 改完不需要重启 LiteLLM。**
`mcp-server.py` 的 `handle_list_tools()` 每次都重新调用 `load_entries(CONTENT_DIR)`，没有任何缓存。重启 LiteLLM 会影响整个机群的模型路由，纯属多余。验证方式：

```bash
ssh dr@100.66.66.203 'cd /srv/dockers/liteLLM.docker/mcps/hermes-chores.mcp && \
  python3 -c "import importlib.util as u; s=u.spec_from_file_location(\"m\",\"mcp-server.py\"); \
  m=u.module_from_spec(s); s.loader.exec_module(m); \
  print(len(m.load_entries(m.CONTENT_DIR)))"'
```

**4. 一次 push 会顺带送出早前会话遗留的未推送提交。**
脚本只 add 你点名的路径，但 `git push` 推的是整条分支。本机一旦积压了未推送的提交，这次「发布一个技能」就会把它们一起送上远端——表现是远端 pull 出来的 diff 比预期大得多，而 `--check` 的 hash 比对完全正常。push 前先看 `git log --oneline origin/main..HEAD` 确认范围，并在回报里说明实际发布了几个提交；否则用户会以为只有自己点的那一个。

**5. 改了本地检出，线上可能一点没变；而且服务端有两份 checkout。**
同一个技能常在两处有副本：profile 里的工作副本、以及某个 MCP 仓库里的检出；服务端还有自己的 checkout。本地字节数变大、`git status` 干净、push 成功——都不代表 MCP 返回的是新版本。**主 LiteLLM 已迁到 helix（2026-12-18），nginx `/hermes/` 主路由到 helix，mcpChores 实际读的是 helix 那份检出（`dr@100.66.66.102:~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills`），不是 serverhome。** 只 pull serverhome 会出现「推送成功但线上还是旧内容」（实测：serverhome 38e0970 / helix 2ea77d2）。`scripts/publish.sh` 已改成推送后**并行** pull 两台（后台 ssh + `wait`，两台各自校验 HEAD==本地、工作树 == HEAD 登记数、工作树干净；单台失败不阻断另一台、最后汇总非零退出）。目标列表默认 `dr@100.66.66.203|…` + `dr@100.66.66.102|…`，可用 `SKILLS_REMOTE_TARGETS="host|repo;host|repo"` 覆盖。手工发布时两台都要 `git pull --ff-only origin main` 并用 `git log --oneline -1` 对比 commit。唯一判据仍是调用那个技能工具看返回内容。相应地，**也不要因为「MCP 大概缓存了」就去重启 LiteLLM**：先 grep 服务端有没有缓存（上节），没有缓存证据的重启是全机群的无效动作。

**6. 103 个「curator 归档」旧技能在本地用 skip-worktree 隐藏了。**
本地工作树缺 103 个文件（curator 早先挪到 `~/.hermes/skills/.archive/`），但 HEAD 里仍在；而 serverhome 的 mcpChores 检出还停在旧提交、**仍在用它们提供服务**——删除一 commit、push 一同步，那批 MCP 工具就会集体消失。
所以本机对这 103 条打了 `skip-worktree`：`git ls-files -v | grep -c '^S'` → 103，`git status` 才干净。
- 别 `git add -A`（会把它们当删除提交）
- 别 `git checkout -- ` / `git reset --hard`（会还原文件或清掉标记）
- 查看：`git ls-files -v | grep '^S'`；撤销单条：`git update-index --no-skip-worktree <path>`

**7. serverhome 的目录迁移（2026-12-23）。**
`serverhome:~/workspace/liteLLM.docker` 已整体迁到 `/srv/dockers/liteLLM.docker`（`publish.sh` 默认 target 已同步更新）。迁移后 serverhome 的 `mcps/hermes-chores.mcp/skills` 一度只是普通拷贝、没有 `.git`，表现为 `publish.sh` 报错 `couldn't find remote ref main`（pull 打到了外层 liteLLM.docker 仓库）。修法：在该目录 `git init -b main && git remote add origin git@github.com:yansinan/mcp.skills.git && git fetch origin && git reset --mixed origin/main && git config core.fileMode false && git branch --set-upstream-to=origin/main main`——`core.fileMode false` 必需（该文件系统文件全为 755，否则 200+ 个 mode change 让远端校验「工作树干净」永远失败）。

## 相关文件

- `scripts/publish.sh` —— 本技能的执行体，5.5 KB bash，无外部依赖
- serverhome 侧配置：`/srv/dockers/liteLLM.docker/config.yaml` 的 `mcpChores` 段
  （`transport: stdio`，`args: [/mcps/hermes-chores.mcp/mcp-server.py]`）；其它 MCP（`mcpSway` / `mcpCode` / `deepseek-search` / `minimax-search`）在同一文件里各有段落，`args` 直接给出容器内路径
- compose 挂载：`/srv/dockers/liteLLM.docker/docker-compose.yml` 的 `./mcps:/mcps`