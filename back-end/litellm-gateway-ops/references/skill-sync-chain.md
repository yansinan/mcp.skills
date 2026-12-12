# X1 → serverhome → LiteLLM 技能同步链

改技能不是改本地文件就完事。这条链有三段，断任何一段 LiteLLM 里的 MCP 工具都看不到更新。

## 拓扑

```
X1: ~/.hermes/skills/local_share/          ← git@github.com:yansinan/mcp.skills.git
       ↓ git push
GitHub: yansinan/mcp.skills
       ↓ git pull（作为 submodule）
serverhome: ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills/
       ↓ 容器内 bind mount 到 /mcps，mcp-server.py 递归扫描 skills/ 下含 SKILL.md 的目录
LiteLLM 容器: /mcps/hermes-chores.mcp/skills/  → mcpChores 工具列表
```

关键：`hermes-chores.mcp` 仓库里 `.gitmodules` 声明了 `path = skills` → 同一个 mcp.skills 仓库。所以 X1 的 local_share 和 serverhome 的 skills/ 是**同一个仓库的两个 clone**。

## references 附件怎么读（MCP 侧）

`tools/call` 只返回 SKILL.md 正文，`references/*.md` 不是独立工具。MCP 规范的正统做法是
resources，但 **Hermes 客户端不消费 resources**（`tools/mcp/connection.py` 对
`resources/list_changed` 直接 ignored），LiteLLM 侧 resources 也是新特性 → 走工具参数。

mcp-server.py（2026-12-12 起）给所有带附件的技能加两个可选参数：`file` 与 `list`。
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
| 文件名不存在 / 含 `../` | `isError: true` + 可用清单（`is_relative_to` 拦住穿越；非文本文件只报大小） |

没有任何附件的技能，`inputSchema` 保持 `{"type":"object","additionalProperties":false}`，
工具列表不会为了附件名膨胀（描述里只列前 4 个 + 总数，其余靠 `list` 自取）。

技能正文统一带一行提示（`SKILL.md` 末尾），让模型知道有这个通道：

```
> mcpChores 调用：`{"list": true}` 列全部附件（references/ scripts/ templates/），`{"file": "references/x.md"}` 读附件（可只写文件名），留空返回本正文。
```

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

### 2. 推送

```bash
git commit -m 'refactor(skills): ...'
git push origin main
```

### 3. serverhome 拉取子模块

```bash
ssh serverhome 'cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills \
  && git fetch origin && git checkout main && git pull --ff-only origin main'
```

**不要**在 `hermes-chores.mcp` 层跑 `git submodule update --remote` —— 那会移动父仓库的指向，而父仓库不是这次要改的东西。直接在 skills/ 里 pull 更简单可控。

### 4. 验证（不能只看文件在不在）

验证要**走该 server 的原生 MCP 端点** `/{server}/mcp`，不要用 `/mcp-rest/tools/call` —— 对 stdio server 它不保证可用（可能回 `Tool config not found`）。容器内跑：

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

改代码前先在本地用协议流自测，别拿线上当试验场：把 patched `mcp-server.py` 拷到 scratch，在里面 `ln -s <技能库> skills`，喂 `initialize` → `tools/list` → `tools/call` 三段 JSON-RPC，覆盖正常取值、`../SKILL.md` 穿越（应 `isError`）、不存在的文件名（应返回可用清单）三种情况。

## 技能放哪个分类目录

按性质选分类：后端服务运维（LiteLLM / Honcho / Headroom / 花费审计）→ `back-end/`；Hermes 自身运维 → `hermes-chores/`；桌面/Wayland → `sway/`。

**工具名就是目录名**（`back-end/honcho-memory-ops` → 工具 `honcho-memory-ops`），所以给技能改名等于给工具改名，所有调用方会断。搬技能只搬目录、不改名。

## 子模块落后是常态

serverhome 的 skills/ 不会自动更新，只有人手动 pull。查落后多少：

```bash
ssh serverhome 'cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills && git fetch -q && git rev-list --count HEAD..origin/main'
```

数字 > 0 就说明 LiteLLM 看到的是旧技能。
