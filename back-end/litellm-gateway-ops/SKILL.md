---
name: litellm-gateway-ops
description: "LiteLLM 网关运维：MCP 接入、路由排错、升级、模型用量审计、API 端点选型"
version: 2.0.0
author: hermes
license: MIT
tags: [litellm, gateway, proxy, mcp, routing, upgrade, audit, openai-api, llm]
metadata:
  hermes:
    tags: [litellm, gateway, proxy, mcp, routing, upgrade, audit, openai-api, llm]
    related_skills: [hermes-agent, nginx-subpath-publishing, llm-moa-advisor-mode]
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

**`docker compose up -d` 不会因 config.yaml 内容变化而重建**（bind mount），必须 `docker restart` 或 `--force-recreate`。

**但技能库不同：改 `mcps/hermes-chores.mcp/skills/` 下的技能不用重启。** mcpChores 每次 `tools/list` 都重新扫目录，文件一落地下一次列举就是新的。技能从 X1 到 LiteLLM 的完整同步链（含提交纪律与合并流程）：`references/skill-sync-chain.md`。

### 接完之后：验证 MCP HTTP 端点本身

配好了不代表通。Streamable HTTP 端点要求 `Accept: application/json, text/event-stream`（缺了 406），初始化后要带 `MCP-Protocol-Version`，会话 id 由 `InitializeResult` 返回。状态码速判：`200+SSE`=通、`202`=已接受通知、`307`=缺尾斜杠、`401`=密钥没注册、`405`=方法不对。

鉴权头各家不同，**先全试再下结论**：`Authorization: Bearer`、`x-api-key`、`x-litellm-api-key`。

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

→ 完整内容：`references/routing-body.md`；探针脚本：`scripts/routing-group_probe.py`、`scripts/routing-vision_probe.py`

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
- **`hermes config check` 不验证你的编辑**（会报一堆无关 provider 的缺 key），用 `config get` + 真请求
- **配额 429 不是路由 bug** —— 报配额、修 fallback，别趁机换模型代次
