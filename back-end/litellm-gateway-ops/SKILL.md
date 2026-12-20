---
name: litellm-gateway-ops
description: "Operate and troubleshoot the LiteLLM gateway."
version: 2.5.0
author: Hermes Agent
license: MIT
tags: [litellm, gateway, proxy, mcp, routing, upgrade, audit, openai-api, llm]
metadata:
  hermes:
    tags: [litellm, gateway, proxy, mcp, routing, upgrade, audit, openai-api, llm]
    related_skills: [hermes-agent, nginx-subpath-publishing, hermes-moa-advisor-mode, honcho-memory-ops]
---

# LiteLLM 网关运维（合并版）

自建 LiteLLM Proxy 的全生命周期操作手册：接入 MCP、排查路由问题、安全升级、审计模型用量、选对 API 端点。

**这个技能是索引。** 每节先给判断依据和最小步骤，需要深挖时看 `references/` 下对应文件。

## When to Use

- 接入/排查 MCP、改模型或 fallback 链、升级 LiteLLM 版本、审计用量/成本、选 API 端点；
- 把 config.yaml 的配置段迁到 DB（共享 DB 热加载），或给模型补官网能力（vision / thinking / reasoning_effort 档位）；
- 任何「直连好走网关坏 / 某槽位实际用什么模型 / 谁在烧钱 / 额度怎么配」的问题。

## 先定位你在哪个问题域

| 症状 / 任务 | 去哪 |
|---|---|
| 要给 LiteLLM 加 MCP 服务器（StepFun/DeepSeek/MiniMax/自建） | §1 + `references/mcp-body.md` |
| 要用 **DB** 注册/更新 MCP（不走 config.yaml）、改 `allow_all_keys`、LiteLLM 与 MCP 不同主机/netns | §1「DB 注册 MCP」+ `references/mcp-db-registration.md` |
| 要挂/排查 **LiteAdmin MCP**（官方管理 MCP：MCP 服务器 CRUD、Skills Hub、keys/models；只暴露 65 个 op 怎么办） | §1 + `references/manage-litellm-with-ai-agents.md` |
| MCP 注册成功但工具列表为空 / 工具调不通 | §1 的三条致命坑 |
| 要把技能加进 / 搬进 mcpChores（含 references 怎么读） | §1 的「技能库」段 + `references/skill-sync-chain.md` |
| 模型直连正常、走网关就坏（图片丢失、参数被丢、空流） | §2 + `references/routing-body.md` |
| 要换模型版本 / 改 fallback / 换调用方配置 | §2 的「改哪个层」表 + `references/routing-model-group-version-bump.md` |
| 要把 fallback 链分层（先跳 A、A 再跳 B）/ 把组改名但旧名继续可用 | §2 的「fallback 链与组别名」+ `references/routing-fallback-chain-and-alias.md` |
| `vision_analyze` 看不懂图 / 带图请求 200 但答「图片没有提供」或瞎猜 | §2「vision 排查」+ `references/routing-fallback-chain-and-alias.md` 的多模态链一节 |
| 要做「Token Plan 额度用尽自动转第二个 Token Plan、原生只作最后兜底」的双层阶梯 | `references/two-tier-token-plan-ladder.md` |
| 要把 config.yaml 的模型全部镜像进 DB（后续热改） | §2 的「config → DB 模型镜像」+ `references/model-config-to-db-migration.md` |
| 要把 config.yaml 的 `router_settings`/`litellm_settings`/`general_settings`/资源段迁到 DB，或把模型 `model_info` 对齐官网能力（vision / thinking / reasoning_effort 档位） | §2 的「配置与能力对齐」+ `references/model-config-to-db-migration.md` |
| 要清理 free 组 / 找免费模型 / 换 Honcho embedding | `references/model-free-and-embedding-audit.md` |
| 要接入生图模型（Qwen-Image / StepFun） | `references/image-generation-provider-onboarding.md` |
| 要按 Provider 余额/预算做路由、查 MiniMax 额度窗口、从网关读各家实时余额/额度（`/balance/deepseek`、`/quota/*`、`/spend/gemini`；复用 dsh-balance 而不是重写）；或 402/429 说额度用完但余额还有（provider 的 project 月度上限，拿 SpendLogs user_agent 归因）；或备用 balance 后端是否被用（计数/下线）/ qwen-quota-bridge 迁主机 / 旁路验证 / bl CLI 兜底失效排查 | `references/provider-quota-and-budget-routing.md` |
| 要选 Google Gemini 模型 / 对比 Google AI 订阅与 API 价格 | `references/google-gemini-model-catalog-and-pricing.md` |
| 要升级 LiteLLM 版本 | §3 + `references/upgrade-body.md` |
| 问「某个槽位/服务实际用的是哪个模型」 | §4 + `references/audit-body.md` |
| 问「谁在烧 token / 谁在花钱」，或某个服务消耗异常 | §4 的「按钱排序」+ `references/audit-body.md` 的 4b/4c |
| 问「某个时间段（某天某小时）是谁在消费」/ 查某次费用尖峰 | §4 的「按时间窗归因」+ `references/audit-body.md` 的 4e |
| 问「某模型原生流量」/ 同名转售模型（Qwen Token Plan 的 DeepSeek）怎么区分 / 多主机（Hermes/DSH/cron）谁在直连 | §4 + `references/audit-body.md` 的 4h |
| 要按功能拆分归因（同一别名被多个槽位共用） | §4 + `references/audit-body.md` 的 4c/4d |
| 要把某个服务的花费从其他消费者中隔离出来（共用一个注入 key） | §4 的「计量隔离」+ `references/audit-body.md` 的 4d |
| 要确认「某服务是否彻底不再使用某 provider」/ 查失败记录 | §4 的「彻底不用 X 模型」+ `references/audit-body.md` 的 4f |
| 某个组花费一直记 $0 / 要给它补价格 / 供应商按人民币计且分高峰闲时 / 订阅套餐（Token·Credit Plan）怎么折算 | §4 + `references/audit-body.md` 的 4g |
| 要做 LiteLLM 整体配置体检 / 提优化建议（未用凭据、零流量组、缺价、mode 缺失、重复组、错误聚合、管理端点暴露） | §4 + `references/audit-body.md` 的 4i |
| 问「某服务的自动化任务有哪些」/ 为什么凌晨花钱最多 | §4 的「夜间尖峰多是空闲门控批处理」+ `references/audit-honcho-service-model-config.md` 的 Scheduled automation |
| 要迁移网关主机（serverhome → helix）/ 查「还有哪些客户端指向旧 host」/ 统一全舰队客户端入口 | §4 的「客户端入口盘点」+ `references/client-endpoint-inventory.md` |
| 选 chat/completions vs responses，或查端点弃用时间 | §5 + `references/api-body.md` |

---

## §1 MCP 接入（最常踩，先看三条致命坑）

**三条会让配置「看起来对」但整台服务器起不来的坑：**

| 坑 | 错误写法 | 正确做法 |
|---|---|---|
| **server 名不能含 `-`**（SEP-986） | `stepfun-search` | `stepfun_search`。带连字符 → 整个 proxy 启动失败 + 崩溃循环，`/health` 全程 404 |
| **stdio 默认关闭** | 什么都不设 | proxy 进程环境里 `LITELLM_ENABLE_MCP_STDIO=true`。写 config.yaml/DB 里**全部无效** |
| **stdio 不继承容器 env** | 只配 `args` | 必须逐项写 `env:`（`build_stdio_env()` 为空时用最小默认环境，`os.environ[X]` 直接 KeyError → `MCPError`） |

另有两个静默坑：`os.environ/` 在 `mcp_servers` 里**不插值**（要写实值或启动前渲染模板）；远程 MCP 的静态头字段是 `static_headers`（不是 `headers`）。

**接入形态决策**（三家国产 provider 实测）：

- 上游有托管远程 MCP（StepFun）→ `transport: http` 直连，容器零进程
- 上游只有 stdio 包（MiniMax）或只有 REST API（DeepSeek）→ 先查容器自带什么：
  `docker exec <c> python3 -c "import mcp, requests"`。**LiteLLM 镜像自带 mcp 2.3.0 + requests 且没有 pip** —— 能写成零新依赖就写自包含 stdio 脚本，别加容器。

现成脚本：`scripts/mcp-deepseek_search_mcp.py`、`scripts/mcp-minimax_search_mcp.py`。
重启前静态校验：`scripts/mcp-validate_mcp_servers_config.py <config.yaml>`，退出码 1 别重启。

**scoped MCP 403 先查 URL：** 正确路径是 `/{server_name}/mcp`，不是 `/mcp/{server_name}/mcp`。完整授权机制与三种根因见下「MCP 访问授权的真实机制」。

三家搜索 provider 同题对照实测（延迟 + 结果质量 + domain 重叠）：`references/mcp-provider-search-mcp-landscape.md`；
现成探针：`scripts/search_provider_bench.py`（在容器内跑，直接调三家上游）。

**`docker compose up -d` 不会因 config.yaml 内容变化而重建**（bind mount），必须 `docker restart` 或 `--force-recreate`。

**但技能库不同：改 `mcps/hermes-chores.mcp/skills/` 下的技能不用重启。** mcpChores 每次 `tools/list` 都重新扫目录，文件一落地下一次列举就是新的。技能从 X1 到 LiteLLM 的完整同步链（含提交纪律、分类约定、父仓库与子模块分开发布、验收脚本）：`references/skill-sync-chain.md`。

**技能附件不走 MCP resources，走工具参数。** `tools/call` 只返回正文；附件（技能目录下除正文外的**全部文件**：references/ scripts/ templates/）靠三个可选参数取：

| 参数 | 用途 |
|---|---|
| `{"list": true}` | 全部附件清单（相对路径 + 字节数）——模型不用先猜文件名 |
| `{"file": "references/x.md"}` | 单个附件全文；可只写 `x.md`（后缀唯一时自动匹配） |
| `{"grep": "正则"}` | 附件内容检索，`路径:行号: 内容`，封顶 60 行、每行 200 字符 |

别为 resources 做实现——Hermes 客户端不消费它（`tools/mcp/connection.py` 对 `resources/list_changed` 直接 ignored），模型也看不到；加 `inputSchema` 属性才是模型真能调到的那个口。schema 里附件名不要全量列（工具列表每轮进上下文），列前 4 个 + 总数即可，完整清单靠 `list` 自取。`file` 必须做 `is_relative_to(技能目录)` 校验（拦越界路径与符号链接），二进制只报大小别抛异常；`grep` 的非法正则回 `isError: true` 让模型改写法。现成验收脚本：`scripts/mcp-skill-attachments-probe.py`。

**这套契约三个自建 stdio 服务共用：mcpChores、mcpSway、mcpCode。** 它们是三个独立仓库（`~/workspace/hermes-chores.mcp`、`~/workspace/mcpSway`、`~/workspace/code.mcp`），能力要一起改——只改 mcpChores 会留下两个残缺服务。移植时保留旧参数（mcpSway 的 `ref` / `list_refs` 映射到 `file` / 正文+两段清单），旧调用方不断。

**合并/拆分技能时注意：mcpChores 把任何含 `SKILL.md` / `index.md` / `README.md` 的子目录都注册成一个独立工具。** 所以把多个技能并成一个时，references 里**不能**留 `README.md` 或 `index.md`，否则一次合并会在工具列表里凭空多出几个条目。合并前先跑：

```bash
find <new-skill-dir> -mindepth 2 \( -name README.md -o -name index.md \)
```

输出非空就重命名后再推。

**MCP 访问授权的真实机制（2026-12-09 实测，v1.112.1）**：
- 三家搜索 MCP（`deepseek_search` / `minimax_search` / `stepfun_search`）历史上写在 **config.yaml 的 `mcp_servers:`**（内存 config 记录，`is_config: true`）；2026-12-20 已全部迁入 DB（`is_config: false`），config.yaml 里不再有 `mcp_servers:`。无论哪种来源，都**不需要给 API key 单独授权**（`allow_all_keys: true` 即可）。
- 授权开关是 `allow_all_keys: true`（config.yaml 每个 server 下写），等价于 LiteLLM 源码 `MCPServerManager.get_allow_all_keys_server_ids()` → 绕过 per-key 限制。
- **URL 形式很关键**：scoped 路径是 `/{server_name}/mcp`（**没有 `/mcp/` 前缀**），如 `http://serverhome/litellm/hermes/deepseek_search/mcp`。写成 `/mcp/deepseek_search/mcp` 会得到 403 `The key is not allowed to access the requested MCP servers`。这是 `/mcp/{name}/mcp` vs `/{name}/mcp` 两种路由，容易踩。
- 聚合端点 `POST /mcp/`（先 `initialize` 再 `tools/list`）返回**所有** key 有权访问的 server 的工具（实测 113 个，含三家搜索工具），完全不需要 per-server 授权。
- 403 的三种真实原因：①URL 路径写错；②该 server 没写 `allow_all_keys: true`；③key 绑定了 agent 且 agent 的 `object_permission.mcp_servers` 不含它（错误信息会明确提示走 `PATCH /v1/agents/{agent_id}`）。
- Hermes 侧只要在 `~/.hermes/config.yaml` 的 `mcp_servers:` 里加 `url: http://serverhome/litellm/hermes/<name>/mcp` 就能直接用这三家搜索。
- **站规：所有应用端的 MCP 一律从 LiteLLM 获取，不要在 nginx 给某个 MCP 单开直连路由让客户端绕过 LiteLLM。** 核对：`hermes config get mcp_servers`——Hermes 现状全部是 `https://litellm.tail2e6efb.ts.net/hermes/<name>/mcp`（唯一例外是直连外部 provider 的 `github` → `https://api.githubcopilot.com/mcp/`）。新增 MCP 要走：注册进 `mcp_servers` → 客户端指向 `https://litellm.tail2e6efb.ts.net/hermes/<name>/mcp` → 不在客户端里直接写 nginx 的 MCP 端口。
- 改 `mcp_servers` 前先 `docker inspect <litellm容器> --format '{{range .Mounts}}{{.Source}}->{{.Destination}} {{end}}'` 确认容器实际挂载的 config 文件在哪台主机（多主机各有 repo 副本时，改错副本白改）。
- **Hermes 首次连接 LiteLLM 远程 MCP 可能先报 `Not Found`，不一定是真失败。** v0.23.6 的 HTTP client 会先走 legacy handshake，被 LiteLLM 拒绝后自动重试 `server/discover`（2026-07-28 stateless server），随后注册工具。实测 `hermes mcp test` 可能先失败、agent 日志显示 `legacy handshake rejected (Not Found) — retrying via server/discover`，约 10–30 秒后 `registered 6 tool(s)`。验收要看 `~/.hermes/logs/agent.log` 的 `registered ... tool(s)` 或 `revived — session healthy again`，不要只凭第一次测试的退出码。

**三家搜索实测差异（2026-12-09，同一查询）**：DeepSeek 551ms / 带 `rerank_score`+`date`+authority 分级，最快；MiniMax 1.3s / 中文最全但**返回的 URL 有编码损坏**（`%2a%2a%2a%2a%2a:***@gitee.com`），且必须带 `MM-API-Source: Minimax-MCP` 头；StepFun 3.8s / **返回纯 JSON-RPC 而非 SSE**（按 SSE 解析会失败），需先 `initialize` 取 session id，且官方脚本需传 `use_common_search` 否则结果为空。

### DB 注册 MCP（不走 config.yaml，热生效）

`config.yaml: mcp_servers:` 与 DB 表 `"LiteLLM_MCPServerTable"`（serverhome `litellm_db`，库 `llmproxy`）是两套路径；`GET /v1/mcp/server` 回显 `is_config: false` + UUID `server_id` = DB 行，**改 DB 行走管理 API，不改 config.yaml、不用重启**。helix 的 litellm 经 `litellm-dbtunnel` 连同一个库 → 任一台改 DB 两台生效。

- 管理 API（容器内 `http://127.0.0.1:4000` + `Authorization: Bearer $LITELLM_MASTER_KEY`）：`GET/POST/PUT /v1/mcp/server`（PUT 必带 `server_id`，返回 **202**）、`DELETE /v1/mcp/server/{server_id}`、`GET /v1/mcp/server/health`（逐 server_id 真健康检查）、`POST /mcp-rest/test/connection`、`/mcp-rest/tools/list|call`。公共 https 管理口有 403 收口 → 进容器打 127.0.0.1。
- **`allow_all_keys` 是授权总闸**：DB 行常是 `false` + 空 `mcp_access_groups` → Hermes 的 key 调 MCP 会 403 `The key is not allowed to access the requested MCP servers`。与 config 条目一致应设 `true`。
- **URL 要对「接流量的 LiteLLM」且两台都可达**（nginx `/hermes/` → helix `100.66.66.102:4000` 主 + serverhome `litellm:4000` 备）。MCP 若在 serverhome 的 netns 里（如 headroom-mcp 并入 nginx netns，只有 netns 内 8788、无 docker DNS 名），就给 nginx vhost 加 `location /headroom-mcp/ { proxy_pass http://127.0.0.1:8788/; proxy_http_version 1.1; proxy_set_header Connection ""; proxy_set_header Host "nginx:8788"; proxy_buffering off; proxy_read_timeout 3600s; }`（Host 要命中 MCP 的 `HEADROOM_MCP_ALLOWED_HOSTS`），DB url 写 `https://litellm.tail2e6efb.ts.net/headroom-mcp/mcp`。这是服务端上游路由，不是客户端直连；客户端仍只连 `https://litellm.tail2e6efb.ts.net/hermes/<server_name>/mcp`。
- 验证四步：DB 回显 url/allow_all_keys → `/v1/mcp/server/health` 该 id `healthy` → 直打 https 上游 initialize 200 + `mcp-session-id` → 带 Hermes key 打 LiteLLM 的 `/hermes/<server_name>/mcp`（initialize → tools/list → tools/call）。经 LiteLLM 的工具名是 `<server_name>-<tool>`（实测 `headroom-headroom_compress|retrieve|stats`）。
- 其他 DB/API 设置速查（模型 `/model/*`、key `/key/*`、access group/toolset、settings 段 `/config/update`）→ `references/mcp-db-registration.md`；config.yaml 现在只剩 `master_key` 与空 `model_list`。
- **官方管理 MCP（LiteAdmin MCP）已挂成 DB 里的 MCP 服务 `liteadmin`**（119 工具：MCP 服务器 CRUD 23 + Skills Hub 29 + keys/models/teams/budgets/reporting）。关键坑：HTTP 托管模式容器**不能**设 `LITELLM_API_KEY`（上游 `create_http_app` 会 ValueError 退出）→ 免 key 做法：nginx 在 `/liteadmin-mcp/` 注入 `Authorization: Bearer <admin key>`，LiteLLM 的 `liteadmin` 行 `auth_type: none`；admin 身份要 `/user/new` 建 `user_role: proxy_admin` 用户再 `/key/generate`（GenerateKeyRequest 无 user_role 字段）；网关的 `admin_mcp_permissions.tools` 由**镜像自带的 litellm-admin-mcp catalog** 与 FastAPI 路由求交集决定，v1.115.0-rc.2 自带 65-op 版且 `mcp_management`/`skill_hub` 是懒加载路由 → 需 overlay 镜像 + `LITELLM_DISABLE_LAZY_ROUTES=true` 才见 117/119；改完要重启 connector 刷新 `/openapi.json` schema 缓存，并重启 Hermes gateway 重注册 MCP。→ `references/manage-litellm-with-ai-agents.md`
- **官方 `litellm-skills` 的 MCP 三件套（add/update/delete-mcp）不必安装**：内容就是 curl `/v1/mcp/server`，与上面 DB 注册章重复；已挂 `liteadmin` 后直接调 `liteadmin-list_mcp_servers` / `create_mcp_server` / `update_mcp_server`（PUT 必带 `server_id`）/ `delete_mcp_server`。官方示例把 `credentials` 写成字符串，实测要 dict（`{"auth_value": …}`）。

### 接完之后：验证 MCP HTTP 端点本身

配好了不代表通。Streamable HTTP 端点要求 `Accept: application/json, text/event-stream`（缺了 406），初始化后要带 `MCP-Protocol-Version`，会话 id 由 `InitializeResult` 返回。状态码速判：`200+SSE`=通、`202`=已接受通知、`307`=缺尾斜杠、`401`=密钥没注册、`405`=方法不对。

鉴权头各家不同，**先按官方文档确认 header 名与格式**：常见为 `Authorization: Bearer <key>`、`x-api-key`、`x-litellm-api-key`，自定义头按 provider 要求设置。

→ 完整内容：`references/conn-body.md`；协议细节：`references/conn-mcp-spec-transports.md`；SEP-986 命名：`references/conn-sep-986-naming.md`；托管 MCP（GitHub Copilot / Kapa）：`references/conn-github-copilot-mcp.md`、`references/conn-kapa-ai-hosted-mcp.md`

---

## §2 路由排错（直连好、走网关坏）

**网关是首要嫌疑人，不是模型。** 诊断类请求交付的是证据，不是修复 —— 全程只读，最后确认没改任何东西。

核心洞察：**能力注册表 ≠ 转换路径**。`/model/info` 说 `supports_vision: true` 不代表转换器会转发图片；provider adapter 和 generic OpenAI adapter 是两套代码，经常不一致。判断方法：同一 payload 分别打 `model="deepseek/xxx"` 和 `model="openai/xxx"`，看 generic 能不能过。

**改配置时要判断作用在哪一层：**

| 层 | 位置 | 改法 |
|---|---|---|
| 模型背后的上游（版本 bump） | DB 组用 `/model/update`；config 组改 config.yaml 的 `model:` 行 | 改 upstream，`model_name` 不动 |
| 调用方的路由 | 调用方自己的 config | 改完必须真发一次请求验证 |
| fallback 链 / 组别名 | **DB 拥有**（2026-12-20 起）：`POST /fallback` 或 `POST /config/update` 写 `router_settings`；改完 `GET /router/settings` 看 `source=db` | `POST /fallback`，或 `/config/update` 整段替换 |
| DB 拥有的组（`model_info.id` 是 UUID） | `/model/new` / `/model/update` / `/model/delete` | 优先 `/model/update` 原地改；只有要移除才 delete |

`/model/update` 对 **config 来源**的模型（`model_info.id` 是 64-hex）会**删掉组并让调用方瘫痪**（`400 Can't edit model...`）。DB 拥有的组（UUID）用 `/model/update` 是正常路径；发送合并后的 `litellm_params`，`model_info` 只传 `{id, mode}` 等要改字段，不要回传 `/model/info` 的整块派生字段。

**改完 config.yaml 不要立刻验收，热加载是延迟的。** 实测新写的 `router_settings.fallbacks` 在 8 秒后查 `/fallback/<组>` 仍是 404 般的旧值，约 45 秒后才出现。验证要**轮询等到生效**（隔几十秒重查一次），别在第一次未命中就判定「配置写错」并回滚一个本来正确的改动。

2026-12-20 起改法变了：显式打一次 `GET /router/settings` 会触发 `proxy_config.get_config()`，立即重读磁盘 config.yaml + 叠加 DB 并回显每键 `source`（`db`/`default`/`config`）——看到 `db` 才算生效，不必干等。

### 配置段迁 DB 与模型能力对齐（2026-12-20 已落地）

**config.yaml 现在只剩 `model_list`（空）+ `general_settings.master_key`。** 其余在共享 DB 表 `"LiteLLM_Config"`（一行一个 section）：`router_settings`（16 条 fallbacks + 4 条 alias + num_retries/allowed_fails/cooldown_time/timeout）、`litellm_settings`（drop_params）、`general_settings`（spend 日志三项并入原有行）；资源类 `mcp_servers` / `search_tools` / `pass_through_endpoints` 也全在 DB。

- **改 section**：隐藏端点 `POST /config/update`（admin，body 同 config.yaml 各段）→ 写入即 `invalidate_config_param` 热生效。**直接 SQL 写 DB 不失效缓存**（`/router/settings` 仍回显旧值）——必须再打一次 `/config/update`。
- **优先级：YAML 赢**。YAML 里存在同名 key 时写 DB 返回 400 `... set in the config file and cannot be changed here`；所以顺序是「先写好 DB（覆盖 stale 行）→ 删 YAML 段 → 触发 get_config」。顺序反了：删 YAML 那一瞬旧的 DB 行（如 stale timeout 6000/num_retries 2）会变成生效值。
- **资源类三兄弟需要一次重启**：YAML 里的 `mcp_servers` 只在启动时加载（`_init_non_llm_configs` → `load_servers_from_config`）、`search_tools`/`pass_through_endpoints` 也只经 `get_config` 的 YAML 段生效，改名/换来源都撞冲突（`An MCP server with ... already exists`）。流程：删 YAML 三段 → 重启 litellm（helix 约 55s 到 `/health` 200，serverhome 约 38s）→ 立刻用 API 重建 DB 记录：`POST /v1/mcp/server`（`server_name`/`transport`/`command,args,env` 或 `url,static_headers`/`allow_all_keys`）、`POST /search_tools {"search_tool": {...}}`、`POST /config/pass_through_endpoint`（端点 dict）。验收：`is_config=false` / `is_from_config=false` + `initialize` 200。
- **重启窗口可以安全地落在 tool 调用期间**：Hermes 的下一轮 LLM 请求在重启完成后才发起（前提：先备份 config.yaml 两侧 + `LiteLLM_Config` 行快照）。
- **模型能力对齐（model_info）**：`PATCH /model/{model_id}/update`，body `{"model_info": {...partial...}}`，只改给的字段不动 credential。LiteLLM 自带注册表会判错（`MiniMax-M4`、`openai/deepseek-flash` 都是 vision=False，`step-5` 无能力）→ 以官网为准写 deployment 的 `supports_vision`/`supports_reasoning`/`supports_function_calling`/`supports_tool_choice`/`supports_response_schema`/`max_input_tokens`/`max_output_tokens`/`reasoning_effort_levels`。**只有 deployment 的 model_info 参与 `reasoning_effort` 解析**（`litellm_core_utils/reasoning_effort_capability.py`，合法值 none/minimal/low/medium/high/xhigh/max）。官方档位：DeepSeek deepseek-flash `low/high/max`（`thinking: {type}` 是开关，默认开）；MiniMax M4 / M3.1-Flash `low..max` 默认 max、不能关 thinking；StepFun step-5 `low/medium/high`；Gemini 4 Neon/Hydrogen `low/medium/high/xhigh`（无 minimal）；阿里云百炼 hybrid 用 `extra_body {"enable_thinking": bool}` + `thinking_budget`。
- **`deepseek/` 原生 adapter（v1.115）已修好 vision 与 reasoning_content 回填**（`_fill_reasoning_content`）；仅 `hosted_mcp_tool_handling=drops` 仍丢服务端搜索工具。所以「openai/ 比 deepseek/ 能力全」的旧结论现在只剩服务端搜索一项；`openai/deepseek-flash` 注册表仍是 vision=False，需要手写 model_info。

细节与旧流程：`references/model-config-to-db-migration.md`。

**给单个 deployment 设 timeout（生图必备）**：`router_settings.timeout: 120` 对 47–84s 的生图余量太薄。用 `POST /model/update` 传**部分** `litellm_params`（`{"timeout": 300}`）即可 —— 该端点按 merge 写入，不会清掉原有 `model` / `litellm_credential_name` / `api_base`（回读 `/model/info` 的 `litellm_params.timeout` 确认，并抽查一条非目标组没被改动）。判据：`/model/info` 里 `mode == 'image_generation'` 的 deployment 逐个设，先试 1 个再批量。

**改前缀只动一行**：`deepseek/deepseek-flash` → `openai/deepseek-flash` 能让原生 `deepseek_web_search` 工具透传；`model_name` 保持不变，所以 fallback 和所有调用方都不用改。

**vision 排查：带图请求 200 但答案瞎编 = fallback 落到了纯文本模型。** Hermes 的 `auxiliary.vision` 指向 `minimax` 组；该组 429 时走 fallback，若落点是 `qwen-deepseek-pro`（deepseek-v4-pro 纯文本）它**不报错**，照常 200 然后回「图片没有提供」/瞎猜颜色 —— `vision_analyze` 静默失灵。fallback 落点必须用会看图的档（`qwen-deepseek-flash-mintgreen`、`free` 的 qwen3.5-plus、`subscripe` 的 MiniMax-M4；四色判别实测见 references）。判据：响应的 `model` 字段或 `LiteLLM_SpendLogs.model` 落到哪个 deployment。隔离实验：`/model/new` 建无 fallback 的单条探针组直接打图，看真实上游错误（能看出主源是不是 429）；用完 `/model/delete` 传 UUID。

### fallback 链与组别名

**fallback 链可以嵌套**：一个 fallback 目标自己失败时，路由器会解析**那个目标自己的链**继续往下。所以 `cheep: [stepfun]` + `stepfun: [deepseek]` 是有效的分层写法，不必在 `cheep` 里重复列 `deepseek`。平铺写法（`cheep: [stepfun, deepseek]`）同样有效且更直观 —— 两种**不要混用**。嵌套的代价是中间组的链是全局的，直接请求该中间组也会走到它的降级。

**组改名用 `router_settings.model_group_alias`**，不要用 `/model/new` 建同 upstream 的新组（那会变成两批 deployment 被负载均衡）：`cheap: cheep` 让新名与旧名共享同一批 deployment 和同一条链。调用方有自己的模型白名单，别名必须也登记进去。**别名是相加不是替换**：加完 alias 后 `/model/info` 里该组会同时列出自己原来那条 deployment 和目标的 deployment（同 id 出现两遍）→ 要「收掉」重复组还得 `POST /model/delete` 删它自己那条 `model_info.id`，删完几条名字才指向同一个 UUID。

**验证语义用隔离实验，不要改生产配置**：请求体里的 `fallbacks` 会**替换**路由器的链，配合一个指向死端口的临时组就能跑出平铺/嵌套/对照三组矩阵。对照组是必需的 —— 没有它，嵌套成立也可能只是巧合。现成探针：`scripts/routing-fallback-chain-probe.py`。

**config → DB 模型镜像**：把 `model_list` 用 `scripts/model-mirror-config-to-db.py` 幂等灌进 DB，过渡期两套同名组同时负载均衡，平稳后再注释 config 并重启一次；之后模型改动可全热加载。**别名不改变 fallback 查找键** —— `${旧名}` 和 canonical 名要各写一条 fallback，否则旧名会绕过链直接报错（实测 429 `No deployments available … Passed model=<canonical>`）。反过来，alias 名字作别的链的 target 能正常解析（实测 Gemini Fast 链里的 alias 目标照常 200）。细节：`references/model-config-to-db-migration.md`。

→ 完整内容：`references/routing-body.md`；探针脚本：`scripts/routing-group_probe.py`、`scripts/routing-vision_probe.py`；链与别名：`references/routing-fallback-chain-and-alias.md`

---

## §3 安全升级

**升级是三个问题**：新镜像、**自动单向 DB 迁移**、每个消费者的模型列表。三者各自验收。

硬规则：

1. **锁显式版本 tag**，永不升级到 `main-stable`/`latest`（这些 tag 落后发布分支数周）
2. **切流人工触发，验证自动** —— 交付验收脚本 + verify-only 模式
3. **永不重启你自己正在经过的网关** —— 先把主模型切到直连 provider
4. **切换前立刻全量 DB dump** —— 迁移只能向前，dump 是数据回滚的全部故事
5. **每个验收项都要有变更前基线**

→ 完整内容：`references/upgrade-body.md`；验收脚本：`scripts/upgrade-accept.sh`；金丝雀 compose：`templates/canary-compose.yml`

---

## §4 模型用量审计

**配置的名字永远不是上游。** 按四层递进解析，每行都标注来自哪层：

| 层 | 位置 | 给出 |
|---|---|---|
| L1 消费者配置 | 消费者自己的 config | 槽位 → 别名 |
| L2 服务配置 | 服务容器/配置 | 服务槽位 → 别名 |
| L3 网关别名 | 网关模型列表 | 别名 → 上游 model id |
| **L4 运行真相** | 网关 `/model/info` + spend logs | **实际服务流量的上游** |

**只有 L4 陈述事实。** 只审计 `auxiliary.*` 的答案一定是错的 —— 还有 `model.default`、`fallback_providers[]`、`moa.presets.*.reference_models[]`、`moa.presets.*.aggregator`。

**按 api_key 归因前先看 nginx。** 反代若用 `proxy_set_header Authorization ""` + 固定 `Bearer <key>` 按 location 注入鉴权，那么该 location 后面所有消费者都记在同一个 key 上，spend log 按 key 分不出谁是谁。先 `grep -nE 'location /|proxy_set_header Authorization' <site conf>`，再决定按 key 还是按 `model_group` 归因。

**要分离就得建专用 location，而不是找设置项。** 被串到一个 key 上的服务，客户端侧没有可以改的开关 —— 改的是反代：给该服务一个专用 path（注入它自己的 key），客户端每个槽位的 base URL 指到这条 path 下。加路径分段还能白得每个槽位的**调用次数**（读 proxy access log），不需要动网关。双管齐下：专用 key 管花费隔离，路径分段管功能归属。配方与 rewrite 陷阱：`references/audit-body.md` 的 4d。

**给一个服务开专用 nginx 通道的标准动作（实测 2026-12-13，DSH 例）**：复制兄弟 location（如 `/litellm/hermes/`）成 `/litellm/<svc>/`，再补同名 `location = /litellm/<svc>` 301 到带尾斜杠版本，只换注入的 key；前缀比 `/litellm/` 兜底长所以优先命中，兄弟路由零影响。打补丁用脚本：断言锚点唯一 → 带时间戳备份 → 断言目标块尚不存在（幂等）→ 写入；改完 `docker exec nginx nginx -t` 通过再 `nginx -s reload`（bind mount，无 systemctl）。验收三件：新路径 200、无 key 发一次真 chat、兄弟路径回归。

**key 明文只在 `/key/generate` 那一刻返回一次，库里只有哈希，事后无法取回。** 想接管一把已存在的 key 用 `POST /key/regenerate` 换发明文——代价是调用方手上那份立即失效，所以优先用 `alias=<服务名>` 新建（`models: ["all-proxy-models"]`、不设 budget/expires），而不是接管；UI 里随手建的 key 常带 `max_budget=$1` + 24h 过期，不适合做长期通道。**明文全程不进 transcript**：远端脚本从 JSON 读出、写进配置、`shred -u` 删临时文件，只打印长度。

**`/key/list` 未必列全** —— 别名空的 token 它不返回（实测返回 6 条，库里 64 条）。核对「某 key 到底建了没」直接查 `LiteLLM_VerificationToken`。

**让 Hermes 自己用上网关的生图（2026-12-13 实测）**：Hermes 内置 `openai` 生图 provider 能指向任意 OpenAI 兼容端点，不必等 FAL key：

```sh
hermes config set image_gen.provider openai
hermes config set image_gen.model image-fast                 # 自定义名会原样作为 model 发出，不带 quality
hermes config set image_gen.openai.model image-fast
hermes config set image_gen.openai.provider litellm           # 复用 custom_providers 同名条目的 key
hermes config set image_gen.openai.base_url http://<host>/litellm/hermes/v1   # 必须显式带 /v1
```

坑：`image_gen.openai.provider` 复用的 `custom_providers.base_url` 通常不带 `/v1`，OpenAI SDK **不会**自动补，所以 `base_url` 要显式写到 `/v1`，否则请求打到 `/<prefix>/images/generations` 直接 404。尺寸映射固定为 square `1024x1024` / landscape `1536x1024` / portrait `1024x1536`（网关上三种实测都能过）。

验收要用**新进程** `hermes chat -q "调用 image_generate 生成…"`：长驻 gateway 的工具表在会话开始时确定，改完 provider 配置旧会话里看不到新工具。**别**用 `~/.hermes/hermes-agent/venv/bin/python` 直接 import provider 做判断——那个 wrapper 会把脚本执行两遍，第二遍配置读成空，能把正常配置误报成 `auth_required`。

**注入式 location 会连管理端点一起暴露。** 若被注入的 key 带 admin 权限（实测 Hermes key 能 `/key/generate`、`/key/list`、`/user/list`），那么 `location /litellm/<svc>/` 后面任何人都能无鉴权建/删 key。补完路径后必查一次：`curl -o /dev/null -w '%{http_code}' <url>/key/list`（200 = 已暴露）。要收口就加一条覆盖全通道的正则（注意复数）：

```nginx
location ~ ^/litellm/[^/]+/(keys?|users?|teams?|organizations?|credentials?|config|global|cache|budgets?|models?|model_group_alias|audit|spends?)(/|$|_) { return 403; }
```

- 用 `[^/]+` 而不是写死一个 `<svc>`：同台 nginx 常有多个注入通道（hermes/dsh/temp/copilot/embedding/honcho/headroom），一个正则全盖。
- **必须带复数**：`credential\b` 匹配不到真正的 `/credentials`（实测加完规则复查，它仍 200）。
- `models?` 也会被这条命中，所以 models 的放行正则要**排在这条前面**（nginx 取配置里第一条命中的正则）。
- 正则 location 优先于前缀 location，别把 `/v1/...` 也挡进去。
- 两个 vhost（litellm 专用块 + serverhome 块）都要这组正则 → 写进 `conf.d/sites/<name>.conf` 共享 include，两处 `include`，改一处两处生效。

**每个注入 key 的通道也要有 models 入口。** 光靠前缀透传 `…/litellm/<chan>/models` 有时碰巧 200（上游有 `/models`），但不能保证；显式加一条正则（与 403 同文件、放前面）：

```nginx
location ~ ^/litellm/[^/]+/(v1/)?models$ {
    proxy_set_header Authorization "";
    proxy_set_header Authorization "Bearer <key>";
    rewrite ^ /v1/models break;     # 正则 location 的 proxy_pass 不能带 URI
    proxy_pass http://litellm:4000;
}
```

- 正则 location 里 `proxy_pass` 带 URI 会让 `nginx -t` 报 `cannot have URI part in location given by regular expression` → 用 `rewrite ... break` + 裸 `proxy_pass http://host;`。
- 多 vhost 的通道不一定齐：一个块里有 copilot/embedding/honcho/headroom，另一个没有 → 逐条对着补齐（连同 `location = …` 的 301）。
- 验收：两 host × 全通道 × `models`/`v1/models` 的**状态码矩阵**（`curl -H "Host: <server_name>"` 钉头），外加一条真 chat 回归 200、admin 路径 403。

**短路径（不带 `/litellm` 前缀）也要有 —— 消费者拿到的 base URL 常常就是 `https://litellm.<tailnet>/<chan>/…`。** 只做 `location /litellm/<chan>/` 时，`/hermes/models` 会落到兜底 `location /` 变成裸 404（`/litellm/hermes/models` 却是 200 —— 上游恰好有 `/models`，所以不看配置只看行为会被骗过去）。做法：把每个通道的 `location /litellm/<chan>/` 块（连同 `= /litellm/<chan>` 的 301、honcho 的 slot `rewrite`、headroom 的 `error_page` 回退）复制一份、把 `/litellm/<chan>` 替换成 `/<chan>`；guard 里两条正则改成可选前缀：

```nginx
location ~ ^/(?:litellm/)?(?:hermes|dsh|temp|copilot|embedding|honcho|headroom)/(?:v1/)?models$ { … }
location ~ ^/(?:litellm/[^/]+|hermes|dsh|temp|copilot|embedding|honcho|headroom)/(keys?|users?|teams?|organizations?|credentials?|config|global|cache|budgets?|models?|model_group_alias|audit|spends?)(/|$|_) { return 403; }
```

验收补短路径矩阵：`/hermes/models` `/dsh/v1/models` … 200、`/hermes` 301、`/hermes/key/list` 403、POST `/hermes/v1/chat/completions` 200。

**往 nginx 配置里写正则时，别让 `$` 经过 ssh heredoc 的转义。** 双引号 ssh 命令里写 `\\$` 会落成 `\$`（PCRE 里是字面 `$` 而不是行尾锚点）：`nginx -t` 通过、请求却永远匹配不上。改完 `python3 -c "print(repr(line))"` 看一眼，或用 `chr(36)` 拼。

**按钱排序，不按 token 排序。** token 占比和 spend 占比能差一个数量级（实测某服务占 2.7% token / 24.9% spend：小流量走贵链路，免费组吃掉了绝大部分 token）。回答「谁在烧钱」必须 `order by sum("spend") desc`，同时看**单次平均 token** —— 均值远高于同类（如 21k vs 2k）是 prompt 过大，不是调用过多。反过来，一个组 token 极高但花费近零，多半是大部分流量走了免费上游：要 `group by "model"` 拆开看可计费的那部分，否则免费负载会被误报成最大消费者。

**问「某段时间是谁消费的」，按 `metadata->>'user_agent'` 归因，不要只按 key 或 model_group。** 一把网关 key 后面常同时挂着多个调用方（agent、CLI harness、探针脚本、记忆服务），key 和 model_group 都只能给出它们的合计。`LiteLLM_SpendLogs.metadata` 里的 `user_agent` 才是能点名到「谁」的那一层，同层还有 `actor_agent_id`、`requester_ip_address`、`user_api_key_alias`。周榜的第一名往往不是某个小时的第一名 —— 必须先按小时分桶再下结论，否则会把三个不同工作负载当成一个服务异常。

**「某服务已彻底不用 X 模型」必须顺着 fallback 链走完全程，不能只查该服务自己的配置。** 服务 env 里 0 处引用只证明它**不主动指向** X：网关的降级链若含中间组（`A → stepfun → deepseek-v4-flash`），双重故障时流量仍会落到 X。要么改链，要么如实说「仅在兜底时可达」，别报成「完全解耦」。验收顺序：服务生效 env → `.env` 未注释行 → 该组 `/fallback` → 逐跳追到终点。

**夜里花钱最多 ≠ 有人在用；先找空闲门控的批处理任务。** 记忆类服务的后台整理（Honcho 的 dream 是典型）通常三重门槛：攒够 N 条新数据 + 距上次 ≥ H 小时 + 连续空闲 M 分钟。白天用户一直在用，空闲条件永远不满足，于是整晚攒着、凌晨一次性炸开——表现为「凌晨某小时调用数是白天 5 倍」。看到这种形状先查批处理门槛，不要当成流量异常或攻击。同理，这类任务的输入池只增不减，同样频次下成本随时间单调上升：一个跑很久的服务「最近变贵了」多半是池子变大，不是配置漂移。要判定就先查任务清单和门槛值，再谈调参。

**返回「失败」结论前先找到真正写失败记录的表。** 网关可能建了错误日志表却从未写入（空表），失败统计另有专表；容器日志有保留期。详见 `references/audit-body.md` 的 4f，别拿空表当「零失败」。

DB 里的 model 行是**加密的**（`LITELLM_SALT_KEY`），读 `LiteLLM_ProxyModelTable` 得到的是密文，用 `/model/info`。**但 `model_info` 这一列是明文 JSONB** —— 价格字段就在里面，可以直接 SQL 改（`litellm_params` 才是加密的那半边）。某组花费一直显示 `$0` 不是免费，是没配价；补价方法见 `references/audit-body.md` 的 4g。

**删一个模型组之前，把同一套枚举反过来跑一遍**：在调用方 config、服务容器 env、网关 config 里 grep 这个名字，确认零引用再删。名字还被人用着就删，调用方会在下一次请求时静默失败。

**客户端入口写 `hostname`（Tailscale 服务名），不要写 serverhome / IP / 容器名。** 网关换主机时只有指向 `https://litellm.tail2e6efb.ts.net` 的调用方会跟着 `svc:litellm` 自动走；写死 `serverhome.tail2e6efb.ts.net/litellm/…`、`http://serverhome/litellm/…`、`http://100.66.66.203/litellm/…`、`http://litellm:4000`（docker 内名）或 `http://host.docker.internal:4000` 的全都要逐台改。同一个服务在不同主机上就可能有多种写法（Hermes 三台各不相同），按「前缀」grep，不要只搜一个 host。

**盘点顺序（漏一层就等于没查）：** ① 客户端配置——Hermes `config.yaml` 的六个位置（`model` / `fallback_providers` / `auxiliary.*` / `custom_providers` / `image_gen` / `mcp_servers[].url`）、DSH 的 `cordis.patch.yml`；② 服务容器 env（`docker inspect`，源头是 compose 目录里的一份 `.env`：honcho 各槽位 `*_MODEL_CONFIG__OVERRIDES__BASE_URL`、headroom `OPENAI_TARGET_API_URL`、mem0 `OPENAI_BASE_URL`）；③ 独立项目配置（dewfor easy-tts 的 `LLM_BASE_URL`、pi0wh 的 ai-balance-service）；④ ssh 不通的主机写「未检查」，不要写成「干净」。Hermes 主机 `.env` 里遗留的 `LITELLM_BASE_URL`（`http://litellm:4000` 之类）在 hermes-agent 里无读取方，属死配置，清理即可、不要当活路径。

**改之前先验路径齐不齐：** 客户端统一改成**短通道路径** `https://litellm.tail2e6efb.ts.net/<chan>/...`（`/hermes`、`/dsh`、`/honcho/<slot>`、`/headroom`；MCP 是 `/hermes/mcp/<id>` 与 `/hermes/<search>/mcp`），**删掉旧 URL 的 `/litellm` 前缀**——不是只换 host 保留长路径，`/litellm/<chan>/` 只是历史兼容写法。替换规则：`http://(serverhome(.tail2e6efb.ts.net)?|100.66.66.203|litellm:4000|host.docker.internal:4000)/litellm/` → `https://litellm.tail2e6efb.ts.net/`；已经改成 `https://litellm.tail2e6efb.ts.net/litellm/…` 的还要再去掉 `/litellm`。逐通道验短路径 200：`/hermes/v1/models`、`/dsh/v1/models`、`/honcho/embed/v1/models`、`/headroom/v1/models`，再 POST `…/dsh/v1/chat/completions` 200（MCP 端点 400 是握手前的正常状态）。改完每个客户端都要重启（Hermes `restart`/`reload`、DSH `dsh-web` 或桌面 app、honcho `docker compose up -d api deriver`、其它容器各自 restart）——配置只在启动时读。**重建 honcho api 前先确认镜像 tag 与共享库 alembic head 一致（旧镜像一重建就起不来），见 honcho-memory-ops。**

**Windows 主机（nuc6 式 ssh 到 cmd.exe）别在命令行里嵌 PowerShell 引号。** `ssh host 'powershell -Command "... | ... "'` 里 `|`、`:` 会被 cmd 先拆（报「不是内部或外部命令」）：本地 python 把脚本编成 `utf-16-le` base64，`ssh host "powershell -NoProfile -EncodedCommand $B64"`。读值用 `copy`（备份）、`type`、`ConvertFrom-Json`，找进程用 `tasklist /fi "PID eq N"` / `netstat -ano | findstr LISTENING`。

→ 完整内容：`references/audit-body.md`；客户端入口清单：`references/client-endpoint-inventory.md`；审计脚本：`scripts/audit-spend_log_alias_audit.sh`（别名→上游）；时间窗归因脚本：`scripts/audit-spend_window_by_caller.sh <start_utc> <end_utc> [offset]`；记忆服务的槽位映射与定时任务节奏：`references/audit-honcho-service-model-config.md`

---

## §5 API 端点选型

| 端点 | 状态 | 用途 |
|---|---|---|
| `/v1/chat/completions` | ✅ 主力 | 兼容非 OpenAI 供应商、messages 管理 |
| `/v1/responses` | ✅ 新一代 | OpenAI 原生、内置工具（web_search/computer_use）、`previous_response_id` 多轮、服务端压缩 |
| `/v1/completions` | ❌ 生命末期（2026-09-28 关停） | 不要新用 |
| `/v1/assistants` | ❌ 已废弃（2026-08-26 关停） | 不要新用 |

数据检索两套：`/v1/memory`（KV，精确匹配）vs `/v1/vector_stores/` + `/v1/rag/`（向量，语义搜索）。

→ 完整内容：`references/api-body.md`；接口细节：`references/api-openai-interfaces.md`；DB 残留清理：`references/api-database-remediation.md`

---

## 全局铁律

- **永不重启你自己正在经过的网关**；把重启交给用户并给出确切命令（例外 2026-12-20 实测：用户已批准迁移且必须重启时，可把重启放在**tool 调用窗口内**——Hermes 的下一轮 LLM 请求在重启完成后才发起；先备份 config.yaml + `LiteLLM_Config` 行快照，重启后立即用 API 重建资源。helix litellm `/health` 到 200 约 55s）
- **诊断不写配置**；交付证据 + 候选修复，收尾确认零改动、删掉所有探针脚本
- **用户说「先出方案」就只出方案** —— 调查可以读、可以查库，但不动 nginx/`.env`/config；把「改什么、中断多久、怎么回滚」列清楚等批准
- **归因结论要标明数据源层**：`model_group` 是别名、`model` 是上游、`api_key` 是入口；三者混着说等于没结论
- **先 prove 再 mutate**；每个验收项要有变更前基线
- **改一个组的名字/类型时，先确认用户要的是哪一种**：「改成 X 形态」= 原地改一行、名字不动；「换成 X」= 退役旧名并迁移所有引用。搞反了要用户发回来返工
- **退役一个组前，先 grep 全文件所有引用**（`router_settings.fallbacks` 里的目标也算）并**在同一次编辑里**改掉；改完还引用旧名 = 重启后降级链指向不存在的组
- **`hermes config check` 不验证你的编辑**（会报一堆无关 provider 的缺 key），用 `config get` + 真请求
- **验证反代路由时必须钉 Host 头**：`curl -H "Host: <server_name>" http://127.0.0.1/<path>`。多 vhost 主机上 `127.0.0.1` 会命中另一个 server block 返回裸 nginx 404，让你误判自己的改动坏了（连没动过的正常路径也会一起 404）。先测一条已知可用的兄弟路径：它也 404 → 问题在 vhost 不在改动
- **容器 `.env` 改了不重建等于没改**：`docker compose up -d <service>` 才会让新 env 进容器；验收读 `docker inspect <container>` 里的实际值，不要读 `.env` 文件
- **重建容器会连它自己的 json-file 日志一起清掉**，重启也会把 `docker logs --since` 能回溯的范围截断到本次启动。要事后取证就在 recreate 之前导出；要长期留证就挂载日志文件 + logrotate，别依赖 `docker logs`。**改 env 前先想清楚：这次重建会不会毁掉你正要查的证据**
- **配额 429 不是路由 bug** —— 报配额、修 fallback，别趁机换模型代次
- **Provider 前缀不等于计费口径，model 名也不等于原生 provider**：`qwencloud/`、`qwen_ai_platform/`、`dashscope/` 共用同一套 DashScope adapter；Qwen Token Plan 要用 `qwen_ai_platform/` + 显式 Token Plan `api_base` + `QwenTokenPlan` 凭据。`qwen_ai_platform/deepseek-v4.1-flash` 是 Qwen 托管的 DeepSeek，不是 `api.deepseek.com` 原生；判定原生看 `custom_llm_provider` + `api_base` + `model like 'deepseek/%'`，不要看 model 字面。验证看 `LiteLLM_SpendLogs.model` 的实际 `provider/model`，不要按前缀或凭据名字猜计费
- **Fallback 目标要按 provider/凭据建专用组**：fallback 写的是模型组名，不是裸 `provider/model`；混有多条 deployment/凭据的组（如 `deepseek-v4-flash`）可能轮询到非预期路由，Token Plan 等计费口径无法保证
- **一个组里混放 native 和 Token Plan deployment = 无法保证优先级**：LiteLLM 组内是**负载均衡**不是**优先级**。要「TP 优先 → native 兜底」必须拆成两个组（native 单独成组，挂在 fallback 链末尾），否则两套凭据会被随机轮询
- **fallback 链里不要留 `free` 组**：`free` 组含 openrouter/github_copilot 免费模型，挂在链尾等于把流量泄到第三方。2026-12-17 实测：删掉 `free` 后落到 openrouter/copilot 的调用从每天几十次降到 **0**
- **`/fallback/<组>` 返回的字段是 `fallback_models`**（不是 `fallbacks`）。读错字段会误判成「配置没生效」并白等一轮
- **终端回显会把密钥打码（只显示头尾几个字符）—— 那是掩码不是真值。** 把 `cat` 出来的掩码写进 `/credentials` 会返回 200 但存的是假 key；真 key 必须由远端脚本自己 `open()` 文件、在脚本内调 API（只打印长度/前后缀自检，明文不进 transcript）
- **`/model/info` 里 `model_info.mode` 为 null 的 deployment 会被客户端当 completion 跳过**（chat 组缺 mode 就选不到）→ `/model/update` 只补 `{id, mode}` 即可热修
- **spend log 的错误详情在 `metadata->'error_information'->>'error_message'`（配 `error_code`）**，没有 `error_str`；按 `model_group` 聚合 + 按小时看，才能分出「正在失败」与「历史失败」
- **`/health` 会做 live 检查，实测 >60s 超时**；体检看 `docker inspect .State.Health`，别拿 curl /health 当快检
- **同组内两个 deployment 的 id 会在 `/model/update` 后变**：改组前用 `/model/info` 重新取当前 id，不要用早先 SQL 查到的 id 去 update（会 400 `model not found`）
- **Token Plan 能做生图，但 `api_base` 必须写 Token Plan 主机的 native 生图完整路径**：`https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation`（是 `.../generation`，不是 `.../image-generation`）。写 `/compatible-mode/v1` 会被 dashscope 生图 adapter 重定向回 dashscope.aliyuncs.com → 401 `InvalidApiKey`；写根域名也补不出路径（`resolve_dashscope_endpoints()` 把 `token-plan.`/`trial.` 列入 `_EXCLUDED_WORKSPACE_PREFIXES`）；只有 path 以 `/api/v1/` 开头才原样使用。TP 上可用生图模型：`qwen-image-3.0-pro`、`wan2.7-image`（`qwen-image-3.0` 404）
- **别用 `/compatible-mode/v1/chat/completions` 生图**：能通但返回 DashScope 原生形状 `output.choices[...]`，OpenAI chat adapter 报 `provider returned a response with no 'choices'`。另外 `/v1/images/generations` 的响应头**不带** `x-litellm-model-group`，验收要看 spend logs 的 `model_group`+`model`
- **同一个供应商的国内版和海外版是两套计费体系**：同一套餐名，币种、Credit 换算率、档位表都不同（实测把国内 `¥1=1M Credits` 套到海外 `$1≈7M Credits` 的套餐上，结果高了约 27 倍）。按 API key 签发所在的平台查文档，别用供应商主页的价格页；报数字时连换算率一起写
- **订阅制的"每 token 价格"必须先问用户要哪种口径**：「额度消耗」用 list rate，「实际支出」用月费摊销。两者相差数量级，不声明口径的金额会被当成错账
- **报订阅成本时必带额度占用率**（用量 Credit ÷ 月额度）：>1 就说明要么在买加油包、要么已被降级，真实月支出远高于套餐标价 —— 这常常是整个审计里最可行动的一个数
- **别用 `pgrep -f <pattern>` 判断后台任务是否在跑** —— pattern 常同时出现在你起的
  wrapper shell 命令行里，看起来「永远在运行」。用 `process_manage poll` 或读它写的日志
- **别用 shell 管道聚合几万行 JSON 日志** —— 会超时；用 `execute_code` 读文件算分位数
- **ssh 里跑 psql 别把 SQL 塞进行内引号** —— `ssh host 'psql -c "… like '\''d698%'\''"'` 里的引号和 `$$` 会被**远端** shell 先展开（`$$` 变 PID），报 `trailing junk after numeric literal at or near "1310626d698"`。SQL 一律走 stdin：`ssh host 'docker exec -i litellm_db psql -U llmproxy -d litellm -tA' <<'SQL' … SQL`；`<<'SQL'` 的引号同时挡住本地展开。查 honcho 库、查 nginx 日志同理

- **serverhome 上有第二个 docker daemon**：litellm / litellm_db / nginx / honcho / searxng 都挂在 `unix:///run/docker-second.sock`（`~/.local/bin/docker` 只是设 `DOCKER_HOST` 的 wrapper）；默认 `/var/run/docker.sock` 只有 openwrt 那两个容器。脚本里 `subprocess.run(['docker', …])` 可能落到错 daemon（报 `No such container: litellm_db`）→ 一律显式 `docker -H unix:///run/docker-second.sock`；`docker compose` 同理用 `sudo -n env DOCKER_HOST=unix:///run/docker-second.sock docker compose …`（在 compose 目录里跑）
- **给 nginx 加完 admin 403 收口后，自己再调管理 API 也会 403**：改走 `http://127.0.0.1:4000`（该端口有发布，未带 key 返回 401）+ 从 nginx conf 里用正则抽出的注入 Bearer（脚本内读、不打印）；别为了调 API 去回滚 403

> mcpChores 调用：`{"list": true}` 列全部附件（references/ scripts/ templates/），`{"file": "references/x.md"}` 读附件（可只写文件名），留空返回本正文。
