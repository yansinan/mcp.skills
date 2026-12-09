---
name: litellm-gateway-ops
description: "Operate and troubleshoot the LiteLLM gateway."
version: 2.0.0
author: hermes
license: MIT
tags: [litellm, gateway, proxy, mcp, routing, upgrade, audit, openai-api, llm]
metadata:
  hermes:
    tags: [litellm, gateway, proxy, mcp, routing, upgrade, audit, openai-api, llm]
    related_skills: [hermes-agent, nginx-subpath-publishing, hermes-moa-advisor-mode]
---

# LiteLLM 网关运维（合并版）

自建 LiteLLM Proxy 的全生命周期操作手册：接入 MCP、排查路由问题、安全升级、审计模型用量、选对 API 端点。

**这个技能是索引。** 每节先给判断依据和最小步骤，需要深挖时看 `references/` 下对应文件。

## 先定位你在哪个问题域

| 症状 / 任务 | 去哪 |
|---|---|
| 要给 LiteLLM 加 MCP 服务器（StepFun/DeepSeek/MiniMax/自建） | §1 + `references/mcp-body.md` |
| MCP 注册成功但工具列表为空 / 工具调不通 | §1 的三条致命坑 |
| 模型直连正常、走网关就坏（图片丢失、参数被丢、空流） | §2 + `references/routing-body.md` |
| 要换模型版本 / 改 fallback / 换调用方配置 | §2 的「改哪个层」表 |
| 要把 fallback 链分层（先跳 A、A 再跳 B）/ 把组改名但旧名继续可用 | §2 的「fallback 链与组别名」+ `references/routing-fallback-chain-and-alias.md` |
| 要把 config.yaml 的模型全部镜像进 DB（后续热改） | §2 的「config → DB 模型镜像」+ `references/model-config-to-db-migration.md` |
| 要清理 free 组 / 找免费模型 / 换 Honcho embedding | `references/model-free-and-embedding-audit.md` |
| 要升级 LiteLLM 版本 | §3 + `references/upgrade-body.md` |
| 问「某个槽位/服务实际用的是哪个模型」 | §4 + `references/audit-body.md` |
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

**但技能库不同：改 `mcps/hermes-chores.mcp/skills/` 下的技能不用重启。** mcpChores 每次 `tools/list` 都重新扫目录，文件一落地下一次列举就是新的。技能从 X1 到 LiteLLM 的完整同步链（含提交纪律与合并流程）：`references/skill-sync-chain.md`。

**合并/拆分技能时注意：mcpChores 把任何含 `SKILL.md` / `index.md` / `README.md` 的子目录都注册成一个独立工具。** 所以把多个技能并成一个时，references 里**不能**留 `README.md` 或 `index.md`，否则一次合并会在工具列表里凭空多出几个条目。合并前先跑：

```bash
find <new-skill-dir> -mindepth 2 \( -name README.md -o -name index.md \)
```

输出非空就重命名后再推。

**MCP 访问授权的真实机制（2026-12-09 实测，v1.112.1）**：
- 三家搜索 MCP（`deepseek_search` / `minimax_search` / `stepfun_search`）写在 **config.yaml 的 `mcp_servers:`** 里（不是 DB 的 `LiteLLM_MCPServerTable`）即可生效，**不需要给 API key 单独授权**。DB 表里只有 `github` 一行，那是 UI 建的条目，与 config.yaml 条目是两套注册路径。
- 授权开关是 `allow_all_keys: true`（config.yaml 每个 server 下写），等价于 LiteLLM 源码 `MCPServerManager.get_allow_all_keys_server_ids()` → 绕过 per-key 限制。
- **URL 形式很关键**：scoped 路径是 `/{server_name}/mcp`（**没有 `/mcp/` 前缀**），如 `http://serverhome/litellm/hermes/deepseek_search/mcp`。写成 `/mcp/deepseek_search/mcp` 会得到 403 `The key is not allowed to access the requested MCP servers`。这是 `/mcp/{name}/mcp` vs `/{name}/mcp` 两种路由，容易踩。
- 聚合端点 `POST /mcp/`（先 `initialize` 再 `tools/list`）返回**所有** key 有权访问的 server 的工具（实测 113 个，含三家搜索工具），完全不需要 per-server 授权。
- 403 的三种真实原因：①URL 路径写错；②该 server 没写 `allow_all_keys: true`；③key 绑定了 agent 且 agent 的 `object_permission.mcp_servers` 不含它（错误信息会明确提示走 `PATCH /v1/agents/{agent_id}`）。
- Hermes 侧只要在 `~/.hermes/config.yaml` 的 `mcp_servers:` 里加 `url: http://serverhome/litellm/hermes/<name>/mcp` 就能直接用这三家搜索。
- **Hermes 首次连接 LiteLLM 远程 MCP 可能先报 `Not Found`，不一定是真失败。** v0.23.6 的 HTTP client 会先走 legacy handshake，被 LiteLLM 拒绝后自动重试 `server/discover`（2026-07-28 stateless server），随后注册工具。实测 `hermes mcp test` 可能先失败、agent 日志显示 `legacy handshake rejected (Not Found) — retrying via server/discover`，约 10–30 秒后 `registered 6 tool(s)`。验收要看 `~/.hermes/logs/agent.log` 的 `registered ... tool(s)` 或 `revived — session healthy again`，不要只凭第一次测试的退出码。

**三家搜索实测差异（2026-12-09，同一查询）**：DeepSeek 551ms / 带 `rerank_score`+`date`+authority 分级，最快；MiniMax 1.3s / 中文最全但**返回的 URL 有编码损坏**（`%2a%2a%2a%2a%2a:***@gitee.com`），且必须带 `MM-API-Source: Minimax-MCP` 头；StepFun 3.8s / **返回纯 JSON-RPC 而非 SSE**（按 SSE 解析会失败），需先 `initialize` 取 session id，且官方脚本需传 `use_common_search` 否则结果为空。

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
| 模型背后的上游（版本 bump） | config.yaml 的 `model:` 行 | 改一行，`model_name` 不动 |
| 调用方的路由 | 调用方自己的 config | 改完必须真发一次请求验证 |
| fallback 链 | **config.yaml 拥有这个键**，DB 里的副本无效 | 改 config |
| DB 拥有的组 | `/model/new` + `/model/delete` | **永远不要用 `/model/update`** |

`/model/update` 对 config 来源的模型会**删掉组并让调用方瘫痪**（`400 Can't edit model...`，此时 deployment 已从 registry 消失）。

**改前缀只动一行**：`deepseek/deepseek-flash` → `openai/deepseek-flash` 能让原生 `deepseek_web_search` 工具透传；`model_name` 保持不变，所以 fallback 和所有调用方都不用改。

### fallback 链与组别名

**fallback 链可以嵌套**：一个 fallback 目标自己失败时，路由器会解析**那个目标自己的链**继续往下。所以 `cheep: [stepfun]` + `stepfun: [deepseek]` 是有效的分层写法，不必在 `cheep` 里重复列 `deepseek`。平铺写法（`cheep: [stepfun, deepseek]`）同样有效且更直观 —— 两种**不要混用**。嵌套的代价是中间组的链是全局的，直接请求该中间组也会走到它的降级。

**组改名用 `router_settings.model_group_alias`**，不要用 `/model/new` 建同 upstream 的新组（那会变成两批 deployment 被负载均衡）：`cheap: cheep` 让新名与旧名共享同一批 deployment 和同一条链。调用方有自己的模型白名单，别名必须也登记进去。

**验证语义用隔离实验，不要改生产配置**：请求体里的 `fallbacks` 会**替换**路由器的链，配合一个指向死端口的临时组就能跑出平铺/嵌套/对照三组矩阵。对照组是必需的 —— 没有它，嵌套成立也可能只是巧合。现成探针：`scripts/routing-fallback-chain-probe.py`。

**config → DB 模型镜像**：把 `model_list` 用 `scripts/model-mirror-config-to-db.py` 幂等灌进 DB，过渡期两套同名组同时负载均衡，平稳后再注释 config 并重启一次；之后模型改动可全热加载。**别名不改变 fallback 查找键** —— `${旧名}` 和 canonical 名要各写一条 fallback，否则旧名会绕过链直接报错（实测 429）。细节：`references/model-config-to-db-migration.md`。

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

DB 里的 model 行是**加密的**（`LITELLM_SALT_KEY`），读 `LiteLLM_ProxyModelTable` 得到的是密文，用 `/model/info`。

**删一个模型组之前，把同一套枚举反过来跑一遍**：在调用方 config、服务容器 env、网关 config 里 grep 这个名字，确认零引用再删。名字还被人用着就删，调用方会在下一次请求时静默失败。

→ 完整内容：`references/audit-body.md`；审计脚本：`scripts/audit-spend_log_alias_audit.sh`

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

- **永不重启你自己正在经过的网关**；把重启交给用户并给出确切命令
- **诊断不写配置**；交付证据 + 候选修复，收尾确认零改动、删掉所有探针脚本
- **先 prove 再 mutate**；每个验收项要有变更前基线
- **改一个组的名字/类型时，先确认用户要的是哪一种**：「改成 X 形态」= 原地改一行、名字不动；「换成 X」= 退役旧名并迁移所有引用。搞反了要用户发回来返工
- **退役一个组前，先 grep 全文件所有引用**（`router_settings.fallbacks` 里的目标也算）并**在同一次编辑里**改掉；改完还引用旧名 = 重启后降级链指向不存在的组
- **`hermes config check` 不验证你的编辑**（会报一堆无关 provider 的缺 key），用 `config get` + 真请求
- **配额 429 不是路由 bug** —— 报配额、修 fallback，别趁机换模型代次
- **别用 `pgrep -f <pattern>` 判断后台任务是否在跑** —— pattern 常同时出现在你起的
  wrapper shell 命令行里，看起来「永远在运行」。用 `process_manage poll` 或读它写的日志
- **别用 shell 管道聚合几万行 JSON 日志** —— 会超时；用 `execute_code` 读文件算分位数
