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

**`use_common_search` 不是所有账户/版本的硬性必需项**：实测只传 `query` 即可返回
9 条结果。若遇到 HTTP 200 但 `results: []`，再尝试加 `use_common_search: true` ——
它能解决一部分空结果，但**不要把它当成「不传就必然为空」的前提**，也不要在探针里
默认加上，否则测不到上游的真实默认行为。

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

**确认过：三家都没有现成的可用托管端点**，MiniMax 侧也没有现成的第三方 HTTP 镜像。唯一能直连的远程 MCP 是 StepFun 自己的。

接法：照 `minimax-coding-plan-mcp` 的逻辑写 80 行自包含脚本（只用 `mcp` + `requests`），端点 `/v1/coding_plan/search`（payload 字段是 **`q`** 不是 `query`）、`/v1/coding_plan/vlm`，头 `Authorization: Bearer` + `MM-API-Source: Minimax-MCP`。省掉 pip 安装，也避开宿主 venv 挂进容器导致的 ABI segfault。

**官方包只有 stdio，没有参数能切到 HTTP**：入口函数是 `minimax_mcp.server:main` → `mcp.run()`（默认 stdio），命令行参数只有 `--print/--api-key/--config-path`，没有 transport 开关。所以「装个官方包加个参数就行」不成立 —— 要 HTTP 传输得自己写一个几行的 wrapper 调 `mcp.run(transport="streamable-http", ...)`，而写了 wrapper 就不如直接写成 stdio 脚本。

**但先查容器自带什么再决定要不要包容器**：LiteLLM 镜像已自带 `mcp` 2.3.0 + `requests`，两者正好覆盖这两个脚本的全部依赖，**零安装、零常驻进程**。如果确实要独立成 streamable-http 服务，最小形态是 `python:3.12-slim` + 一个 pip 包 ≈ 184MB（实测），里面约 42 个 Python 包（含 pip），主要是 MCP 协议栈 + HTTP 传输栈：`mcp`/`mcp-types`/`pydantic`/`starlette`/`uvicorn`/`sse-starlette`/`anyio`/`httpx`/`jsonschema`/`cryptography`/`typer`/`rich`，加上官方包自己的 `requests` 与 `python-dotenv`。

注意 `MINIMAX_API_BASE` 通常带 `/v1`（`https://api.minimaxi.com/v1`），而 MCP 端点路径本身含 `/v1/...`，拼接前要剥掉尾部 `/v1`，否则 `/v1/v1/...` 404。

## 三家同题对照实测（选型用）

上面三节讲的是**接法形态**；要选哪家当默认搜索后端，必须**同题同时实测**。

### 绕开 LiteLLM 直连上游，才能测到真实延迟

要测上游**本身**的延迟与结果质量，必须绕开 LiteLLM：容器里已带三家 key
（`DEEPSEEK_API_KEY` / `MINIMAX_API_KEY` / `STEPFUN_API_KEY`），`docker cp` 脚本进容器
直调上游，拿到的是真实延迟与真实结果。

```bash
scp bench.py serverhome:/path/ && ssh serverhome \
  'docker cp /path/bench.py litellm:/tmp/bench.py && docker exec litellm python3 /tmp/bench.py "<query>"'
```

**但要分清「403」到底是不是授权问题** —— 最常见的成因是 scoped URL 写错了：LiteLLM
的 scoped 路由是 `/{server_name}/mcp`（**没有 `/mcp/` 前缀**），写成
`/mcp/<server>/mcp` 一律 403，且 master key 与业务 key 表现一样。实测同一把 key：
`/mcp/deepseek_search/mcp` → 403，`/deepseek_search/mcp` → 200 带 2 个工具。
**改对 URL 后三家全部可调**（`allow_all_keys: true` 已写在 config.yaml 里），
这时没必要再绕开 LiteLLM 测。

所以：**要测上游真实延迟** → 绕开进容器直调；**要验证「这个 key 能不能用它」** →
用聚合端点 `POST /mcp/` 先 `initialize` 再 `tools/list`，它返回该 key 有权访问的
全部 server 的工具（实测 113 个，含三家搜索），**完全不需要 per-server 授权**。

**StepFun 返回的是纯 JSON-RPC，不是 SSE** —— 只解析 `data:` 行会得到「0 结果」的
假象。先 `json.loads()` 整个 body，失败再回退到 SSE 逐行解析。

### 实测结果

同一查询 `Hermes Agent webui 性能优化`：

| | 延迟 | 结果数 | 特征 |
|---|---|---|---|
| **DeepSeek** | **551 ms** | 8 | 带 `rerank_score` / `date` / `authority` 分级；命中上游 repo 的 commit 与 issue |
| **MiniMax** | 1326 ms | 10 | 中文内容最丰富，但 **URL 编码损坏**（`%2a%2a%2a%2a%2a:***@gitee.com`） |
| **StepFun** | 3813 ms | 9 | 最慢，但命中 GitHub issue 这类长尾；需先 `initialize` 拿 session id |

**结论：DeepSeek 明显最优** —— 快 2.4 倍于 StepFun，且是唯一提供官方排序分数与
发布日期的。选型建议：默认 DeepSeek，需要中文长尾时补 MiniMax。

### 延迟之外还要数 domain 重叠

三家对同一查询返回的 domain 交集只有 1 个（`github.com`），意味着**三家互补、
不是冗余** —— 可以同时挂上做 fallback，而不是只留一家。

**两家各自的坑**：
- **MiniMax 的 URL 可能编码损坏**。若下游要直接用这个 URL，必须先解码，否则链接不可点。
- **StepFun 的响应是纯 JSON-RPC**，`Accept: application/json, text/event-stream` 之外
  还要能吃 `json.loads(body)` 的整体结构。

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
| MiniMax 返回 `MiniMax web_search failed: 2056-已达到 Token Plan 用量上限` | 链路已通，是账户 5 小时窗口额度打满，重置即可。用户当前套餐是 **M Plan**；API 错误文案仍沿用「Token Plan」
| 启动日志 `MCPError: Caller subscription limit reached` | 与工具注册无关的订阅容量提示，工具照常可用 |
| `docker compose up -d` 后配置没生效 | bind mount 文件变化不触发重建，需 `docker restart` |
