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

mcp-server.py（2026-12-12 起）给带 `references/*.md` 的技能加可选参数 `file`：

```bash
curl -s -X POST http://serverhome:4000/mcpChores/mcp \
  -H "x-litellm-api-key: *** $KEY" -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"mcpChores-honcho-memory-ops","arguments":{"file":"cost-tuning.md"}}}'
```

约定：

| 调用 | 返回 |
|---|---|
| `arguments: {}` | SKILL.md 正文（和以前一样） |
| `arguments: {"file": "cost-tuning.md"}` | 该技能 `references/cost-tuning.md` 全文 |
| 文件名不存在 / 含 `../` | `isError: true` + 可用清单（穿越被 `is_relative_to` 拦住） |

没有任何 references 的技能，`inputSchema` 保持 `{"type":"object","additionalProperties":false}`，
工具列表不会为了附件名膨胀（描述里只列前 5 个 + 总数）。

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

mcpChores 是 stdio 服务，LiteLLM 会缓存工具列表。真正的验证是**走 LiteLLM 的 REST 接口列工具 + 真调一次**：

```bash
# 列工具，按 server_name 过滤
docker exec litellm python3 -c "
import os,json,urllib.request
H={'Authorization':'Bearer '+os.environ['LITELLM_MASTER_KEY']}
d=json.loads(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:4000/mcp-rest/tools/list',headers=H)).read())
for t in d.get('tools',[]):
    if (t.get('mcp_info') or {}).get('server_name')=='mcpChores' and 'litellm' in t.get('name',''):
        print(t['name'], (t.get('mcp_info') or {}).get('server_id'))"

# 真调一次，确认返回的是技能正文而不是错误
curl -s -X POST http://127.0.0.1:4000/mcp-rest/tools/call \
  -H "Authorization: Bearer ***" -H 'Content-Type: application/json' \
  -d '{"server_id":"<上一步的 server_id>","name":"<skill-name>","arguments":{}}'
```

**不需要重启 LiteLLM** —— 工具列表是按需拉取的，文件更新后下一次 `tools/list` 就能看到。这一点和 `mcp_servers` 配置变更（必须重启）不同。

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

## 子模块落后是常态

serverhome 的 skills/ 不会自动更新，只有人手动 pull。查落后多少：

```bash
ssh serverhome 'cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills && git fetch -q && git rev-list --count HEAD..origin/main'
```

数字 > 0 就说明 LiteLLM 看到的是旧技能。
