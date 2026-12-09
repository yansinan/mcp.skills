# 三家国产 provider 的联网搜索接入形态

给 LiteLLM 接搜索 MCP 时，先确认上游到底发了什么形态 —— 三家的答案完全不同，照抄会浪费时间。

## 决策表

| Provider | 官方 MCP | 官方搜索 API | 推荐接法 |
|---|---|---|---|
| **StepFun** | ✅ 远程 Streamable HTTP | — | `transport: http` 直连，零本地进程 |
| **DeepSeek** | ❌ 没有（官方组织 47 个仓库零 MCP） | ✅ `POST /v1/tools/search`、`/v1/tools/fetch` | 自己包 80 行 stdio 脚本 |
| **MiniMax** | ❌ 只有 stdio 包，无托管端点 | ✅ `/v1/coding_plan/search`、`/v1/coding_plan/vlm` | 自包含 stdio 脚本（照搬官方包逻辑） |

## StepFun

```yaml
stepfun_search:
  transport: http
  url: https://api.stepfun.ai/step_plan/v1/mcp/web_search/mcp
  static_headers:
    Accept: application/json, text/event-stream
    Authorization: Bearer <STEPFUN_API_KEY>
  allow_all_keys: true
```

- 容器里零进程，`ps -ef | grep mcp` 为空是正常的 —— 服务在 StepFun 自己机器上。
- 握手要 `Accept: application/json, text/event-stream`，缺了报 406。
- host 是 `api.stepfun.ai`；写 `.com` 会 401 `Incorrect API key provided`（看起来像密钥错，其实是打错主机）。
- 工具：`web_search`（参数 `query` 必填、`n` 1..20、`category` ∈ programming/research/gov/business、`use_common_search`）、`web_fetch`（`url`）。

**`use_common_search: true` 是必需项，不是可选优化**：只传 `query` + `n` 会返回 HTTP 200 但 `results: []`。这个空结果看起来像「搜索没结果」，实际是没打开通用检索。

## DeepSeek

官方**没有 MCP**，但有一套独立计费的 Search/Fetch REST API（`https://api.deepseek.com/v1/tools/search`、`/v1/tools/fetch`），返回带 `rerank_score`(0–3)、`authority`(0–4) 的结构化结果，支持 `site:`、`-site:`、引号精确、`lang:zh,en`、`after:`/`before:`。

计费差异很关键：

| 路径 | 计费 |
|---|---|
| 直接调 `/v1/tools/search` | **$0.75 / 1000 次成功请求** |
| 模型走 server-side 工具（`deepseek_web_search`、web tools） | **搜索不另计费，只算 token** |

所以「给模型加搜索」和「给其他模型提供搜索工具」是两件事：前者走 server-side 工具更便宜，后者才需要把 Search API 包成 MCP。

**`deepseek/` vs `openai/` 前缀决定原生工具能不能过**：`model: deepseek/deepseek-flash` 会让 LiteLLM 丢掉 `deepseek_web_search`（日志 `dropping unsupported tool type(s)`）；改成 `openai/deepseek-flash` + 显式 `api_base` 才透传，返回体带 `annotations[0].url_citation`。改前缀时只动 `model:` 一行，`model_name` 保持不变，fallback 和调用方都不用改。

## MiniMax

官方三个相关仓库，**没有一个提供可直连的托管 MCP**：

| 仓库 | 形态 |
|---|---|
| `MiniMax-MCP` | 图片/语音/视频，stdio + SSE，本地起 |
| `MiniMax-Coding-Plan-MCP` | 搜索 + 视觉，只发 `uvx` stdio 包 |
| `minimax_search` | **已 archived**，且要 Serper/Jina 第三方 key |

官方文档明说「推荐使用 MiniMax CLI 替代 MCP，配置更简单」—— 方向是推 CLI，不是托管服务。

接法：照 `minimax-coding-plan-mcp` 的逻辑写 80 行自包含脚本（只用 `mcp` + `requests`），端点 `/v1/coding_plan/search`（payload 字段是 **`q`** 不是 `query`）、`/v1/coding_plan/vlm`，头 `Authorization: Bearer` + `MM-API-Source: Minimax-MCP`。省掉 pip 安装，也避开宿主 venv 挂进容器导致的 ABI segfault。

注意 `MINIMAX_API_BASE` 通常带 `/v1`（`https://api.minimaxi.com/v1`），而 MCP 端点路径本身含 `/v1/...`，拼接前要剥掉尾部 `/v1`，否则 `/v1/v1/...` 404。

## 三个 server 的工具重名

三家都暴露 `web_search`。`/mcp-rest/tools/list` 里每个工具带 `mcp_info.server_name`，按它统计能确认谁注册成功；调用必须带 `server_id`，否则 JSON-RPC 端点按名字路由会串台。

## 一次重启落地三家的实测顺序（可直接照做）

把「改模型前缀」和「加三个 MCP」合并到同一次重启，避免中断两次：

1. **改 config.yaml 的 `model:` 行**（`deepseek/` → `openai/`），`model_name` 不动，fallback 全不用改。
2. **写 stdio 脚本**到挂载目录 `mcps/<name>/mcp-server.py`，每个先 `python3 -m py_compile` 过一遍。
3. **在容器内独立握手验证**（不等重启）：把脚本 `docker cp` 进容器，用一份发送 `initialize`+`tools/list` 的最小 JSON-RPC 客户端跑，确认 `serverInfo.name` 和工具列表都在。这步能提前排掉 90% 的「重启后才发现空工具」。
4. **写 config.yaml 的 mcp_servers**（名字全下划线、stdio 写全 `env`）。
5. **重启前静态校验**：`scripts/validate_mcp_servers_config.py config.yaml`，退出码 1 就别重启。
6. **`docker compose up -d` 不会重建**（config.yaml 是 bind mount，内容变了但容器定义没变）——必须 `docker restart litellm` 或 `docker compose up -d --force-recreate`。
7. **重启后验收三件**：`/health/liveliness`=200 → `/mcp-rest/tools/list` 按 `mcp_info.server_name` 统计（每家 2 个工具）→ 各真调一次。

实测结果：115 个工具 = github 41 + mcpChores 39 + mcpCode 20 + mcpSway 9 + 三家搜索各 2。开着 `LITELLM_ENABLE_MCP_STDIO` 的副作用是那些原本沉睡的 stdio 服务器（mcpSway/mcpCode/mcpChores）会一起复活。

## 验证时容易误判成「失败」的现象

| 现象 | 真实含义 |
|---|---|
| StepFun 返回 HTTP 200 但 `results: []` | 没传 `use_common_search: true`，不是搜索无结果 |
| MiniMax 返回 `MiniMax web_search failed: 2056-已达到 Token Plan 用量上限` | 链路已通，是账户 5 小时窗口额度打满，重置即可 |
| 启动日志 `MCPError: Caller subscription limit reached` | 与工具注册无关的订阅容量提示，工具照常可用 |
| `docker compose up -d` 后配置没生效 | bind mount 文件变化不触发重建，需 `docker restart` |
