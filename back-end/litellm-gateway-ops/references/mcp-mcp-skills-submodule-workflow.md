# mcp.skills — 子模块技能库工作流

技能从本机写到一个 GitHub 仓库，serverhome 的子模块拉取后，LiteLLM 的 mcpChores 自动暴露成 MCP 工具。改一次技能，全 fleet 的 agent 都能读到。

## 链路（实测拓扑，照这个走）

```
X1  ~/.hermes/skills/local_share/        ← mcp.skills 仓库，日常在这里编辑
        │  commit + push
        ▼
GitHub  yansinan/mcp.skills
        │  submodule (path=skills)
        ▼
serverhome  ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills/
        │  mcp-server.py 每次 tools/list 递归扫描 skills/
        ▼
LiteLLM  mcpChores  → /mcps/hermes-chores.mcp/skills/ 暴露为 MCP 工具
```

**路径必须是这两个**（别的地方找不到）：

| 角色 | 真实路径 |
|---|---|
| 源仓库 | `~/.hermes/skills/local_share/`（注意是 `local_share`，不是 `local`） |
| MCP 服务仓库 | `~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/`（在 liteLLM.docker 里面） |
| 子模块 | `~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills/` |
| 容器内挂载 | `/mcps/hermes-chores.mcp/skills/`（`mcps/` 整体挂到 `/mcps`） |

## 日常同步（三步，无重启）

### 1. 源端提交并推送

```bash
cd ~/.hermes/skills/local_share
git add <具体路径>              # 见下方「提交纪律」，永远不要 git add -A
git commit -m '...'
git push origin main
```

### 2. serverhome 子模块拉取

```bash
ssh serverhome 'cd ~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills \
  && git fetch origin && git checkout main && git pull --ff-only origin main'
```

`git -C <子模块> pull --ff-only` 和父仓库里的 `git submodule update --remote skills` 等价；直接进子模块目录 pull 更直观，也避免父仓库的 submodule 配置差异。先 `git log -1` 看两端 hash 是否一致，不一致就是没同步成功。

### 3. 验证（不需要重启 LiteLLM）

**mcpChores 每次 `tools/list` 都重新扫描 `skills/` 目录。** 磁盘文件一更新，下一次工具列举就是新的，不用重启容器。

```bash
ssh serverhome "docker exec litellm python3 -c '
import json,subprocess,sys,time
p=subprocess.Popen([sys.executable,\"/mcps/hermes-chores.mcp/mcp-server.py\"],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
p.stdin.write((json.dumps({\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2025-03-26\",\"capabilities\":{},\"clientInfo\":{\"name\":\"p\",\"version\":\"1\"}}})+chr(10)).encode());p.stdin.flush();time.sleep(3)
p.stdin.write((json.dumps({\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\",\"params\":{}})+chr(10)).encode());p.stdin.flush();time.sleep(5)
p.stdin.close();out,_=p.communicate(timeout=40)
for l in out.decode(\"utf-8\",\"ignore\").splitlines():
  try: m=json.loads(l)
  except: continue
  if m.get(\"id\")==2: print(chr(10).join(sorted(t[\"name\"] for t in m[\"result\"][\"tools\"])))'"
```

工具数变了就算生效。要证到端到端，再用 `/mcp-rest/tools/call` 真调一次新技能。

## 提交纪律：只按路径 add，永远不用 `git add -A`

源仓库的工作树常年带着大量 **未提交的 `D`（删除）** —— curator 会把技能移进 `.archive/` 或迁到别处，工作树因此比 HEAD 少文件。`git add -A` 会把这些删除一并提交，等于把一堆技能从远端仓库里删掉。

```bash
# ✅
git add back-end/litellm-gateway-ops
git add -A back-end/<要删的那个技能>     # 只在明确要删除某个技能时

# ❌ 会把工作树里所有 curator 遗留的 D 一起提交
git add -A
```

提交前自查：`git diff --cached --name-only | grep -v <预期关键词>` 应为空；`git diff --cached --name-status | awk '{print $1}' | sort | uniq -c` 应只有 `A`/`M`/`D`/`R` 且数量对得上。

## 把多个技能合并成一个 umbrella

重构后会变成 git 的 rename（`R100`），历史干净。做法：

1. 新建 `back-end/<umbrella>/`，建 `references/` `scripts/` `templates/`
2. 每个来源技能的正文存成 `references/<前缀>-body.md`，它自己的 references 存成 `references/<前缀>-<原名>.md`
3. **前缀必须加** —— 多个技能会有同名 reference（如都有 `references/database-remediation.md`），不加前缀直接覆盖丢内容
4. scripts 同样加前缀（`scripts/<前缀>-<原名>`），并注意可执行位会变（`mode change 100644 => 100755`，无害）
5. 主 SKILL.md 写成索引：症状 → 去哪张表 / 哪个 reference，每节给核心判断和最小步骤
6. 确认新技能文件齐全后再 `rm -rf` 旧的；然后按路径逐个 `git add`

### 合并后必须自查：不要产生幽灵工具

**mcpChores 把任何含 `SKILL.md` / `index.md` / `README.md` 的目录都注册成一个独立工具。** 所以合并后要确认 references 子目录里没有这三个文件名，否则每份 reference 都会变成一个多余工具：

```bash
find back-end/<umbrella> -mindepth 2 \( -name README.md -o -name index.md \)   # 应无输出
```

## 不成熟 / 已归档的技能

- 留在磁盘上但**不 add**：untracked 文件不会自动 commit，不需要 `.gitignore` 排除
- 要退役某个已发布的技能：`git add -A <该技能目录>`（明确删除）+ commit + push，然后 serverhome pull
- 只在本机工作树删掉、不提交，远端仓库与 serverhome 会一直留着它 —— 这是「本地删了但 mcpChores 还列出来」的唯一原因
