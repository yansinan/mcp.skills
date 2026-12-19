# X1 → GitHub → Helix + Server Home → LiteLLM 技能同步链

改技能不是改本地文件就完事。这条链有三段，断任何一段 LiteLLM 里的 MCP 工具都看不到更新。

## 拓扑

```
X1: ~/.hermes/skills/local_share/          ← git@github.com:yansinan/mcp.skills.git
       ↓  publish.sh（按路径 add/commit）+ git push
GitHub: yansinan/mcp.skills
       ↓  publish.sh 并行 `git pull --ff-only`（两台同时，各自校验 HEAD==本地）
├─ helix:      ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills/   （主 LiteLLM，nginx /hermes/ 主路由）
└─ serverhome: ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills/   （备 LiteLLM）
       ↓ 容器内 bind mount 到 /mcps，mcp-server.py 递归扫描 skills/ 下含 SKILL.md 的目录
LiteLLM 容器: /mcps/hermes-chores.mcp/skills/  → mcpChores 工具列表
```

关键：`hermes-chores.mcp` 仓库里 `.gitmodules` 声明了 `path = skills` → 同一个 mcp.skills 仓库。所以 X1 的 local_share 和两处 server 的 skills/ 是**同一个仓库的 clone**（实际不止三份，见下）。

### 四份检出，别只对齐一份

同一个仓库在这套环境里有 **四个 clone**，各自独立漂移。只对齐一份，会出现「Hermes 看到的」和「MCP 提供的」不一致：

| # | 路径 | 角色 | 谁在读 |
|---|---|---|---|
| 1 | X1 `~/.hermes/skills/local_share` | Hermes 原生技能 | Hermes 自己的 skill 加载器 |
| 2 | X1 `~/workspace/hermes-chores.mcp/skills` | MCP 源码开发副本 | 本地调试 `mcp-server.py` |
| 3 | helix `~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills` | **线上 mcpChores（主）** + helix Hermes 的 `local_share`（软链） | helix LiteLLM 容器里的 stdio 子进程；helix Hermes 加载器经 `~/.hermes/skills/local_share` 软链 |
| 4 | serverhome `~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills` | **线上 mcpChores（备）** + serverhome Hermes 的 `local_share`（软链） | serverhome LiteLLM 容器里的 stdio 子进程；serverhome Hermes 加载器经 `~/.hermes/skills/local_share` 软链 |

helix / serverhome 的 `~/.hermes/skills/local_share` **是指向各自 `mcps/hermes-chores.mcp/skills` 的符号链接**，不是独立 clone：并行 pull 一次，Hermes 技能与 MCP 工具同时更新，两台不再有第二份要同步的检出。软链必须指向本机路径。Hermes 加载器 `agent/skill_utils.py:iter_skill_index_files` 用 `os.walk(..., followlinks=True)`（带环检测），会遍历软链目录；而 `tools/skills_sync.py:_iter_skill_mds` 的 `root.rglob("SKILL.md")` **不会**下钻软链的分类目录——判断「Hermes 是否发现」只能用前者，别用 rglob 数。验证用 Hermes 自己的 venv python（三台都是 `~/.hermes/hermes-agent/venv/bin/python`；`serverhome` 可能没有 `.venv`）：

```python
import sys; from pathlib import Path
sys.path.insert(0, str(Path.home() / ".hermes/hermes-agent"))
from agent.skill_utils import iter_skill_index_files
paths = list(iter_skill_index_files(Path.home()/".hermes/skills", "SKILL.md"))
print(len(paths), sum("local_share" in p.parts for p in paths))
```

查几份各自落后多少（`HEAD..origin/main` 都应为 0）：

```bash
for d in ~/.hermes/skills/local_share ~/workspace/hermes-chores.mcp/skills; do
  echo "$(git -C $d rev-list --count HEAD..origin/main)\t$d"
done
for h in dr@100.66.66.102 dr@100.66.66.203; do
  ssh $h 'git -C ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills \
    fetch -q origin && git rev-list --count HEAD..origin/main'
done
```

发布走技能内 `scripts/publish.sh`（x1tablet 上 `~/Scripts/mcp-skills-publish` 只是它的软链；别的主机用 `~/.hermes/skills/local_share/hermes/mcp-skills-publish/scripts/publish.sh`），它 push 后**并行** 拉 serverhome + helix 两台，并逐台校验；`--check` 也是并行查两台 + 比对 HEAD。手工对齐一律 fast-forward，**不要** `git checkout .`、`--force`、`submodule update --remote`：

```bash
cd <那份 checkout> && git fetch origin && git merge --ff-only origin/main
```

`#2` 常常落后几十个提交（它只在要改 `mcp-server.py` 时才被碰），别被这个数字吓到；它不影响线上，#3/#4 才是线上真相。

### 「对齐到仓库状态」不等于把文件全 checkout 回来

X1 的 `#1` 磁盘文件数长期远少于仓库跟踪数：curator 把技能移到 `~/.hermes/skills/.archive/`，工作树留下 ` D`，这些技能改由 MCP 提供。

执行任何「对齐」前先判定偏离性质：

```bash
git status --porcelain | awk '$1=="D"{print $2}' | xargs -n1 dirname | sort -u | head
ls -d ~/.hermes/skills/.archive/<skill-name>      # 同名目录存在 = curator 归档
```

`.archive/` 里有同名目录 → 这是**故意归档**。此时 `git checkout -- .` 会把上百个技能拉回工作树，和 `.archive` 重复、把 Hermes 的技能表撑爆。正确做法：**只对齐 commit**（`git merge --ff-only`），不动磁盘文件；要不要恢复必须问用户，不要自己决定。

判据一句话：**commit 落后 = 要拉；磁盘缺文件 = 先看 `.archive`，有同名就是归档，不拉。**

## references 附件怎么读（MCP 侧）

`tools/call` 只返回 SKILL.md 正文，`references/*.md` 不是独立工具。MCP 规范的正统做法是
resources，但 **Hermes 客户端不消费 resources**（`tools/mcp/connection.py` 对
`resources/list_changed` 直接 ignored），LiteLLM 侧 resources 也是新特性 → 走工具参数。

mcp-server.py 给所有带附件的技能加三个可选参数：`file`、`list` 与 `grep`（正则搜附件内容，
`路径:行号: 内容`，封顶 60 行 / 每行 200 字符）。
附件 = 技能目录下除 SKILL.md 之外的**全部文件**（references/ scripts/ templates/ assets/ …）。

```bash
curl -s -X POST http://serverhome:4000/mcpChores/mcp \
  -H "x-litellm-api-key: *** $KEY" -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"mcpChores-honcho-memory-ops","arguments":{"list":true}}}'
```

| 调用 | 返回 |
|---|---|
| `arguments: {}` | SKILL.md 正文（和以前一样） |
| `arguments: {"list": true}` | 全部附件清单：相对路径 + 字节数（自动发现，无需先猜文件名） |
| `arguments: {"file": "references/cost-tuning.md"}` | 该附件全文；只写 `cost-tuning.md` 也行（后缀唯一时自动匹配） |
| `arguments: {"grep": "正则"}` | 在所有附件里搜行，回 `路径:行号: 内容`；非法正则回 `isError` 让模型改写法 |
| 文件名不存在 / 含 `../` | `isError: true` + 可用清单（`is_relative_to` 拦住穿越；非文本文件只报大小） |

没有任何附件的技能，`inputSchema` 保持 `{"type":"object","additionalProperties":false}`，
工具列表不会为了附件名膨胀（描述里只列前 4 个 + 总数，其余靠 `list` 自取）。

技能正文统一带一行提示（`SKILL.md` 末尾），让模型知道有这个通道：

```
> mcpChores 调用：`{"list": true}` 列全部附件（references/ scripts/ templates/），`{"file": "references/x.md"}` 读附件（可只写文件名），留空返回本正文。
```

**同一套契约（file / list / grep）已移植到另外两个 MCP 服务**，行为一致：

| 服务 | 服务器脚本 | x1 工作副本 |
|---|---|---|
| mcpChores | `hermes-chores.mcp/mcp-server.py` | `~/workspace/hermes-chores.mcp`（skills 是子模块） |
| mcpSway | `mcpSway/mcpSway-server.py` | `~/workspace/mcpSway`（仓库自带 skills） |
| mcpCode | `mcpCode/mcp-server.py`（仓库 `code.mcp`） | `~/workspace/code.mcp` |

mcpSway 额外保留旧参数 `ref`（等价 file）与 `list_refs`（正文 + 两段清单）以兼容旧调用。
三个服务改完都只需 push + 各服务端 checkout `git pull`（其中 mcpChores 是 helix + serverhome 两台），不用重启 LiteLLM。

## 同步步骤

### 1. X1 提交（**禁止 `git add -A`**）

local_share 工作树常年有大量未提交变更，其中多数是 curator 把文件移到 `.archive/` 留下的 `D` 状态。`git add -A` 会把这些删除一并提交，**让 serverhome 上的 MCP 工具集体消失**。

按路径逐个 add，然后核对暂存区只含本次目标：

```bash
cd ~/.hermes/skills/local_share
git add back-end/<skill-name>                    # 新增/修改
git add -A back-end/<old-skill-name>             # 明确要删的旧技能
# 核对：不应出现任何非本次目标的文件
git diff --cached --name-only | grep -v '<your-keyword>'   # 应为空
```

### 2. 推送（先看会带上什么）

**`git push` 推的是整个分支，不只是你这次的提交。** local_share 常年被 curator 自动提交，「ahead N」里混着尚未推送的提交 —— 一次 push 会把它们全部发布到 serverhome 的技能库。推之前逐条查它们有没有删除：

```bash
git log --oneline origin/main..HEAD          # 这次会一并推上去的提交
for c in $(git rev-list origin/main..HEAD); do
  d=$(git show --diff-filter=D --name-only --format= $c)
  [ -n "$d" ] && { echo "^^ $c 含删除，先核对再推"; echo "$d"; }
done
git push origin main
```

只有「纯内容编辑」的提交可以顺带推；含 `D` 的必须逐个确认是本次要删的旧技能，否则 `git revert` 掉它再推。

### 3. 两端拉取（Helix + Server Home，publish.sh 已并行代劳）

```bash
# 两台都要（顺序无所谓，可并行）：
for h in dr@100.66.66.102 dr@100.66.66.203; do
  ssh $h 'cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills \
    && git fetch origin && git pull --ff-only origin main'
done
```

技能内 `scripts/publish.sh` 会 push 后并行做这一步并校验 HEAD==本地。

**不要**在 `hermes-chores.mcp` 层跑 `git submodule update --remote` —— 那会移动父仓库的指向，而父仓库不是这次要改的东西。直接在 skills/ 里 pull 更简单可控。

### 4. 验证（不能只看文件在不在）

验证要**走该 server 的原生 MCP 端点** `/{server}/mcp`，不要用 `/mcp-rest/tools/call` —— 对 stdio server 它不保证可用（可能回 `Tool config not found`）。

从宿主机快速看工具数（不 exec 容器，先确认「有没有这个工具」时够用）：

```bash
curl -s -m 90 -X POST "http://serverhome.tail2e6efb.ts.net/litellm/hermes/mcpChores/mcp" \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

返回可能是裸 JSON，也可能是 SSE（每行 `data:` 前缀）——两种都要兼容，正则取第一个 `{...}` 再 `json.loads`。

容器内跑（最权威；也是唯一能验 references 通道的方式）：

```bash
docker exec -i litellm python3 - <<'PY'
import json, os, urllib.request
U = "http://127.0.0.1:4000/mcpChores/mcp"
H = {"x-litellm-api-key": "Bearer " + os.environ["LITELLM_MASTER_KEY"],
     "Content-Type": "application/json",
     "Accept": "application/json, text/event-stream"}

def rpc(method, params, rid):
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
    q = urllib.request.Request(U, data=json.dumps(body).encode(), headers=H)
    raw = urllib.request.urlopen(q, timeout=60).read().decode("utf-8", "replace")
    for line in raw.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(raw)

rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                   "clientInfo": {"name": "probe", "version": "1"}}, 1)
tools = rpc("tools/list", {}, 2)["result"]["tools"]
print("工具数", len(tools), [t["name"] for t in tools if "<skill>" in t["name"]])
print(rpc("tools/call", {"name": "mcpChores-<skill>", "arguments": {"file": "<ref>.md"}}, 3)
      ["result"]["content"][0]["text"][:80])
PY
```

验收三条：① 工具数 = `find skills -name SKILL.md -not -path './.archive/*' | wc -l`；② 新技能在列表里且 schema 带 `file`；③ `arguments:{}` 与 `arguments:{"file":"<ref>.md"}` 都返回正文（后者证明 references 通道通）。

**不需要重启 LiteLLM** —— 工具列表和工具正文都是按需读取；`mcp-server.py` 的代码改动同样在下一次请求就生效（stdio 子进程按需拉起）。这一点和 `mcp_servers` 配置变更（必须重启）不同。

## 坑

| 现象 | 原因 | 处理 |
|---|---|---|
| serverhome 上有技能，但 LiteLLM 列表里没有 | 子模块没拉 / 拉的是旧 commit | 比对两边 `git log -1 --format='%h'` |
| 拉完多出几个已删技能 | X1 提交时漏了删除，远端还跟踪着 | 在 X1 `git ls-tree -d HEAD back-end/` 看远端还有哪些 |
| 一条命令里既有新增又有 rename | git 自动识别为重命名（R100），属正常 | 看 `git diff --cached --name-status` 的 R 行 |
| mcpChores 工具数突然少很多 | 有人 `git add -A` 提交了批量删除 | 立即 `git revert`，见上方禁止事项 |
| 合并出新技能后，旧技能仍出现在工具列表 | 旧目录在远端仓库**仍被跟踪**，本地的 `D` 状态不属于本次提交 | 确认内容已并入后，单独 `git add -A <old-skill-path>` 提交一次删除 |

**删除旧技能要单独确认远端状态。** 本地 `git status` 里的 `D` 可能早就有（curator 移走留下的），不属于本次改动；若只 `git add` 了新路径，远端仍然跟踪旧目录，serverhome 拉下来后旧技能继续注册。先查远端：

```bash
git ls-tree -d --name-only HEAD back-end/     # 远端 back-end 下实际有哪些
```

发现已并入但未删的名字，再 `git add -A back-end/<old-name>` 单独提交。

## 改 mcp-server.py（父仓库，不是子模块）

技能内容在子模块 `skills/`，`mcp-server.py` 在父仓库 `hermes-chores.mcp`。两者分开发布：

```bash
# X1：父仓库工作树里长期有 M .gitmodules / M skills，只 add 目标文件
cd ~/workspace/hermes-chores.mcp
git add mcp-server.py && git diff --cached --name-status   # 只应出现这一行
git commit -m 'feat(mcp-server): ...' && git push origin main

# serverhome：父仓库 fast-forward 只更新工作树文件
ssh serverhome 'cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp \
  && git fetch -q origin && git merge --ff-only origin/main'
```

`git merge --ff-only` **不会**把子模块工作树切回父仓库 pin 的旧 commit（那会一次性回退所有技能），技能更新仍然单独在 `skills/` 里 `git pull`。别在这层跑 `git submodule update` / `--remote`。

改代码前先在本地用协议流自测，别拿线上当试验场：把 patched `mcp-server.py` 拷到 scratch，在里面 `ln -s <技能库> skills`，喂 `initialize` → `tools/list` → `tools/call` 三段 JSON-RPC，至少覆盖：正常正文、`{"list": true}` 清单、读 `scripts/` 下的文件、裸 basename、
向上跳一层的越界路径（应 `isError`）、不存在的文件名（应返回可用清单）、二进制文件（应只报大小）、
`{"grep": "常见词"}` 能出命中、`{"grep": "(["}` 非法正则回 `isError`。
线上验收直接用 `scripts/mcp-skill-attachments-probe.py`（容器内执行，`MCP_SERVER` / `MCP_SKILL` / `MCP_ARGS` 可覆盖）。

## 技能放哪个分类目录

按性质选分类：后端服务运维（LiteLLM / Honcho / Headroom / 花费审计）→ `back-end/`；Hermes 自身运维 → `hermes-chores/`；桌面/Wayland → `sway/`。

**工具名就是目录名**（`back-end/honcho-memory-ops` → 工具 `honcho-memory-ops`），所以给技能改名等于给工具改名，所有调用方会断。搬技能只搬目录、不改名。

**把本地技能搬进这个库要用 `mv`，不要 copy。** `local_share` 本身就在 `~/.hermes/skills/` 下，
搬进去后 Hermes 仍按 `local_share/<分类>/<名>` 加载它 —— 既进 MCP，也不丢本地可用性，不需要在
`devops/` 之类的地方留副本（留副本 = 两份定义分叉）。

## 子模块落后是常态

helix / serverhome 的 skills/ 都不会自动更新，只有人手动 pull —— 所以 LiteLLM 看到的技能可能比仓库旧很多。
查法见上面「四份检出，别只对齐一份」。
