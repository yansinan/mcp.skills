---
name: mcp-skills-publish
description: Use when publishing a skill to serverhome's MCP. One scripted command.
---

# 发布技能到 serverhome 的 MCP

技能要在 serverhome 的 `mcpChores` MCP 里可用，必须走完这条链：

```
~/.hermes/skills/<分类>/<name>/         工作副本（Hermes 本地加载）
        ↓  publish.sh（按路径 add）
~/.hermes/skills/local_share/           git 仓库 = hermes-chores.mcp 的 submodule
        ↓  git push origin main
github.com:yansinan/mcp.skills.git
        ↓  git pull --ff-only
serverhome:~/workspace/liteLLM.docker/mcps/hermes-chores.mcp/skills
        ↓  容器内 bind-mount 为 /mcps/hermes-chores.mcp/skills
LiteLLM → mcpChores MCP → 每次 tools/list 重新扫描目录，无需重启
```

## 用法

```bash
S=~/.hermes/skills/local_share/hermes/mcp-skills-publish/scripts/publish.sh

$S --check                      # 只校验，不改任何东西
$S --list                       # 列出仓库已登记技能
$S devops/mergerfs-pool         # 发布一个已存在的技能
$S hermes/new-skill other/skill # 发布多个
```

- 参数是**相对 `~/.hermes/skills` 或仓库根的路径**。
- 技能若还在仓库外（如 `devops/xxx`），脚本会先 `mv` 进仓库再提交。
- 提交信息可用 `SKILLS_COMMIT_MSG` 覆盖，默认 `chore(skills): publish <paths>`。

## 它替你做的校验

| 检查 | 为什么 |
|---|---|
| 提交前查暂存区有无 `D` 条目，有则**直接中止** | 见下方第一条坑 |
| 推送后比对远端「工作树 SKILL.md 数 == HEAD 登记数」 | 数量不等说明有技能丢失 |
| 校验远端 `git status` 干净 | 有未提交变更说明上次 pull 不完整 |
| `--check` 比对两侧 commit hash | 一眼看出是否同步 |

## 三条必须记住的坑

**1. 永远不要 `git add -A`。**
x1tablet 的工作树里，curator 会把技能移进 `.archive/`，于是工作树比 HEAD 少几十个文件（实测：工作树 14 个 / HEAD 40 个 / 110 个未提交变更其中 107 个是 `D`）。`add -A` 会把这一百多个删除一起提交，推上去之后 **serverhome 的 MCP 工具成片消失**。脚本只按路径 `add -- <paths>`，并在提交前检查暂存区。

**2. `.git` 是文件不是目录。**
`local_share` 是 `hermes-chores.mcp` 的 submodule，`.git` 是一行 `gitdir:` 文本。判断仓库是否存在必须用 `git -C <dir> rev-parse --git-dir`，不能用 `[ -d "$dir/.git" ]`。

**3. 改完不需要重启 LiteLLM。**
`mcp-server.py` 的 `handle_list_tools()` 每次都重新调用 `load_entries(CONTENT_DIR)`，没有任何缓存。重启 LiteLLM 会影响整个机群的模型路由，纯属多余。验证方式：

```bash
ssh dr@100.66.66.203 'cd /home/dr/workspace/liteLLM.docker/mcps/hermes-chores.mcp && \
  python3 -c "import importlib.util as u; s=u.spec_from_file_location(\"m\",\"mcp-server.py\"); \
  m=u.module_from_spec(s); s.loader.exec_module(m); \
  print(len(m.load_entries(m.CONTENT_DIR)))"'
```

## 相关文件

- `scripts/publish.sh` —— 本技能的执行体，5.5 KB bash，无外部依赖
- serverhome 侧配置：`~/workspace/liteLLM.docker/config.yaml` 的 `mcpChores` 段
  （`transport: stdio`，`args: [/mcps/hermes-chores.mcp/mcp-server.py]`）
- compose 挂载：`~/workspace/liteLLM.docker/docker-compose.yml` 的 `./mcps:/mcps`