# Hermes 通过 LiteLLM MCP Gateway 接入的模式

## 把某台 Hermes 的 mcp_servers 对齐 LiteLLM 清单（实操）

1. 拿权威清单：`GET https://litellm.tail2e6efb.ts.net/hermes/v1/mcp/server`（经 nginx 是 200，不用进容器；`/hermes/v1/mcp/tools`、`/v1/mcp/access_groups`、`/v1/mcp/server/health` 同理）。和该机 `~/.hermes/config.yaml` 的 `mcp_servers` 键做集合差。
2. 补条目，URL 统一 `https://litellm.tail2e6efb.ts.net/hermes/<name>/mcp`，`enabled: true`，`timeout: 30`（搜索类 MCP 沿用 `connect_timeout: 30.0`）。
3. 直连上游的条目也算不对齐：`github` 的 `https://api.githubcopilot.com/mcp/` + `headers.Authorization` 改成网关路由 `.../hermes/github/mcp` 并删掉 headers（鉴权由 nginx 注入，LiteLLM 侧自己带 token）。
4. 改配置时先备份成 `config.yaml.bak.<时间戳>` 再改；文件被 write_file/patch 拒，用 python 正则精确替换那个键块。校验不要用 `import yaml`（系统 python 常没有），用 `hermes config get mcp_servers.<name>`。
5. 单点连通：`hermes mcp test <name>` → 看 `✓ Connected` 与 `✓ Tools discovered: N`；接网关的 github 是 41 个工具（直连时数量不同）。
6. 生效：Hermes 只在 gateway 启动时注册 MCP（`~/.hermes/logs/agent.log` 的 `MCP: registered N tool(s) from M server(s)`，平时不重打，所以别指望热加载）。远程机重启 gateway 后 grep 该行验收。**本机**（当前会话就由这个 gateway 承载）：绝不要当场重启，否则回复发不出去——用 `systemd-run --user --on-active=420s` 排一个延迟的 gateway 重启（定时器至少留 5 分钟），并在回复里告诉用户何时会断几秒；或让用户自己发 `/reload mcp`。

当 LiteLLM 托管的 MCP 服务器包含的是 skill/文档类文件（如 mcpSway 技能库），Hermes 客户端有四种接入方式。按推荐优先级排列。

## 方式对比

| 方式 | 原理 | 适用场景 | 推荐度 |
|------|------|----------|--------|
| **A. Hermes external_dirs** (skills 加载) | 将 mcpSway/skills/ 加入技能搜索路径 | SKILL.md 原生文件 | ⭐⭐⭐⭐⭐ |
| **B. Hermes mcp_servers stdio** (本地进程) | 通过 stdio 直接启动 mcpSway-server.py | MCP 协议必须、文件在本地 | ⭐⭐⭐⭐ |
| **C. Hermes mcp_servers HTTP** (经 LiteLLM) | 通过 HTTP 连接到 LiteLLM 的 MCP 端点 | 需要经过 LiteLLM 统一鉴权/日志 | ⭐⭐⭐ |
| **D. 直接文件读取** (read_file / search_files) | 直接用文件工具读取 | 一次性查阅 | ⭐⭐⭐ |

## 方案 A：external_dirs（Hermes 技能系统最优选）

**原理**：mcpSway/skills/ 存放的是标准 SKILL.md 文件，Hermes 的技能引擎直接加载。

```yaml
# ~/.hermes/config.yaml
skills:
  external_dirs:
    - /home/dr/workspace/mcpSway/skills
```

**优点**：
- 零网络、零 Auth、零额外进程
- SKILL.md 的 frontmatter (tags/description/version) 完整保留
- 技能文件更新即时生效（Hermes 下次启动时）
- 使用已有的 `skill_view` / `skills_list` 接口

**条件**：mcpSway 仓库需要在 Hermes 可访问的本地路径。

## 方案 B：Hermes 原生 MCP 客户端 → 本地 stdio

```yaml
# ~/.hermes/config.yaml
mcp_servers:
  mcpSway:
    command: python3
    args: ["/home/dr/workspace/mcpSway/mcpSway-server.py"]
```

**工具命名**：`mcp_mcpSway_waybar-config`
**条件**：Hermes 已安装 `mcp` Python 包（pip install mcp）

## 方案 C：Hermes 原生 MCP 客户端 → LiteLLM HTTP

```yaml
mcp_servers:
  mcpSway:
    url: "http://serverhome:4000/mcpSway/mcp"
    headers:
      x-litellm-api-key: "Bearer sk-..."
```

**条件**：
- LiteLLM 在运行且网络可达
- LiteLLM API key 有该服务器的访问权限
- Hermes 安装的 mcp 包支持 StreamableHTTP

## 决策树

```
内容是什么？
├── SKILL.md 文件 → 方案 A（external_dirs）最优
├── 通用 MCP 协议工具（API、数据库、文件系统）
│   ├── 本地执行 → 方案 B（stdio）
│   └── 远程或需要统一鉴权 → 方案 C（HTTP via LiteLLM）
```