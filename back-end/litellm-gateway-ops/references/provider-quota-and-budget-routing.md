# Provider 余额、配额窗口与 LiteLLM Budget Routing

目标：判断“余额到 X% 就跳过某个 provider 走 fallback”能否用 LiteLLM 原生实现，以及不能时怎么落地。

## 结论

**LiteLLM 原生 Budget Routing 按 LiteLLM 自己记录的 spend 计算，不读 provider 的实时余额。**

- 只是“请求失败后 fallback”：现有 `router_settings.fallbacks` 已经够用。
- 要“余额到 10% 提前跳过”：必须额外读 provider 的 quota/balance API，再由脚本执行 block/unblock 或切换路由。

## LiteLLM 原生能力

| 能力 | 能做什么 | 局限 |
|---|---|---|
| `router_settings.provider_budget_config` | 按 provider 设 USD/周期预算，超预算的 provider 被跳过 | 算 LiteLLM spend，不是账户余额；provider 名相同的 deployment 会被一起算 |
| `litellm_params.max_budget` | 给单个 deployment 设 USD/周期上限 | 同样按 spend；阈值要随充值手动调整 |
| `budget_fallbacks` | 虚拟 key 的 per-model 预算耗尽后切模型 | Enterprise；绑 key 的模型预算，不是 provider 余额 |
| `routing_groups` + `routing_strategy: priority` | 表达 A 优先、B 其次、C 兜底 | 只负责选路；不知道余额，需要有人把低余额成员标成不可用 |

LiteLLM 官方文档：[Budget Routing](https://docs.litellm.ai/docs/proxy/provider_budget_routing)、[Budget fallbacks](https://docs.litellm.ai/docs/proxy/budget_fallbacks)、[Routing strategies](https://docs.litellm.ai/docs/router/learn/strategies)、[Proxy routing groups](https://docs.litellm.ai/docs/proxy/ui/routing_groups)。

`provider_budget_config` 需要 Redis 才能跨实例同步 spend；查询现状：

```bash
GET /provider/budgets
# 返回 provider 的 budget_limit / time_period / spend / budget_reset_at
```

Prometheus 指标：`litellm_provider_remaining_budget_metric{api_provider="..."}`。

### 关键限制

- **MiniMax / StepFun 的图片 deployment 都走 `openai/` provider**（`openai/MiniMax-H3-Image`、`openai/step-image-edit-2`）。`provider_budget_config.openai` 会把所有 OpenAI-compatible deployment 一起算，无法单独隔离这两家。
- **不能直接 block 一个只有单个 deployment 的入口组**：`/model/block` 会让整组返回 403 `Model is blocked`，fallback 不会触发。余额守护必须 block“成员组”，而不是 `image-fast` 本身。
- 预算按 LiteLLM spend，不处理充值、退款、价格变化；真实余额仍要以 provider API 为准。

## MiniMax M Plan（Token Plan 后续）配额

官方文档：[Introduction](https://platform.minimax.io/docs/m-plan/intro)、[Usage Rules](https://platform.minimax.io/docs/m-plan/usage-rules)、[FAQ](https://platform.minimax.io/docs/m-plan/faq)。

### 档位与“总量”

- 档位 Go / Explore / Build / Scale，用量倍率约为 1× / 3× / 7.5× / 11.5×。
- **官方不公布固定的 token 总数**；实际消耗取决于模型、上下文长度、任务复杂度和 reasoning effort。
- **没有单独的每月 token 配额**。月付/年付只是计费周期；未用完额度不结转到下一个窗口或下一个计费周期。

### 窗口

| 档位 | 5 小时窗口 | 每周窗口 |
|---|---|---|
| Go / Explore / Build | 有；但 M4、DeepSeek V4.1 Flash、图片、视频模型不消耗 | 所有模型都消耗 |
| Scale | 无 | 所有模型都消耗 |

- M4、DeepSeek V4.1 Flash、图片、视频在 Go/Explore/Build 上**只吃 weekly**。
- M3.1 Flash 等其他模型**同时吃 5 小时和 weekly**。
- 两个窗口独立重置：5 小时窗口从第一次使用起算 5 小时；weekly 从第一次使用起算 7 天。
- weekly 用完后，所有模型都要等 weekly 重置；5 小时还剩很多也不能继续用。
- RPM/TPM 是独立的 rate limit，可能在配额没用完前就 429。

### API 字段映射

官方全局端点：

```text
GET https://api.minimax.io/backend/account/token_plan/remains_percent
```

当前 config 的 `/quota/minimax` 透传的是中国区 `.../v1/token_plan/remains`。常见字段：

| 字段 | 含义 |
|---|---|
| `current_interval_*` | 5 小时窗口 |
| `current_weekly_*` | 每周窗口 |
| `current_interval_remaining_percent` | 5 小时剩余百分比 |
| `current_weekly_remaining_percent` | 每周剩余百分比 |
| `current_interval_total_count` / `current_weekly_total_count` | 可能是 0；该接口按百分比返回，不保证给绝对 token 总数 |

**图片模型只消耗 weekly**：MiniMax 生图出现 `2056` / 429 时，先看 `current_weekly_remaining_percent`；不要因为 `current_interval_remaining_percent` 还是 98% 就认为图片可用。

## StepFun 配额

当前 `/quota/stepfun` 透传 `https://api.stepfun.ai/step_plan/v1/usage`，返回结构里常用：

```text
quota.credit_buckets[0].remaining
quota.credit_buckets[0].total
quota.credit_buckets[0].used_percent
```

StepFun 的 chat 套餐配额与生图权限是两件事：配额还有剩余，不代表 `/v1/images/generations` 支持 `step-image-edit-2`。

## 从网关读各家实时余额/额度（pass-through 端点）

网关的 `general_settings.pass_through_endpoints` 已把各家账户侧接口透传成统一路径（tailnet 内 `auth: false`）：

| 路径 | 方法 | 作用 | 返回要点 |
|---|---|---|---|
| `/balance/deepseek` | GET | DeepSeek 账户余额 | `balance_infos[0].total_balance`（CNY） |
| `/quota/minimax` | GET | MiniMax Token Plan 窗口 | `model_remains[0].current_interval_remaining_percent`（5h）/ `current_weekly_remaining_percent`（周） |
| `/quota/stepfun` | GET | StepFun Step Plan 订阅 | `quota.credit_buckets[0].total/remaining/used_percent` |
| `/quota/qwen/sectoken` | GET | Qwen 控制台 sec_token | `data.secToken` |
| `/quota/qwen` | POST（form） | Qwen Token Plan 额度（Cookie→CLI 兜底） | `data.DataV2.data.data.per1MonthPercentage` 等 + `qwen_account`（mintgreen 表示备用账号） |
| `/spend/gemini` | GET | Gemini 月度预算剩余（LiteLLM spend 折算） | `remaining/monthSpend/calls`；路由由 `gateway/gemini_spend.py` 在 LiteLLM 启动时挂载，没挂或 nginx 不放行会 403/404 → 调用方应显示 `—` 而不是猜 |

**Qwen 的 POST 必须 form-encoded**（`application/x-www-form-urlencoded`），字段：`product=sfm_bailian`、`action=BroadScopeAspnGateway`、`sec_token=<sectoken>`、`region=cn-beijing`、`params=<JSON>`，其中 params JSON 的 `Api` 是 `zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage`、`V=1.0`、`Data.commodityCode=sfm_tokenplansolo_public_intl`、`Data.cornerstoneParam={console:ONE_CONSOLE, consoleSite:QIANWENAI, domain:platform.qianwenai.com, productCode:p_efm, protocol:V2, switchUserType:3}`。通用 pass-through 会把 form 重编码成 JSON 导致控制台回防刷页，所以这条要走 `gateway/qwen-quota-bridge.py` 容器而不是直透。

**跨机调用**：非 tailnet 主机（没有 tailscale 的 SBC）解析不了 `serverhome.tail2e6efb.ts.net`，要用 LAN 地址 `http://192.168.1.203/litellm/hermes`（`serverhome` 短名在那些机器上也不一定解析）。

### 无前缀公共路径与统一 quota 快照（2026-12-18）

`litellm.tail2e6efb.ts.net` 的根路径也提供同一组接口，不依赖 `/litellm/hermes` 前缀，tailnet 内无需 API key：

```text
GET  https://litellm.tail2e6efb.ts.net/balance/deepseek
GET  https://litellm.tail2e6efb.ts.net/quota/minimax
GET  https://litellm.tail2e6efb.ts.net/quota/stepfun
POST https://litellm.tail2e6efb.ts.net/quota/qwen
GET  https://litellm.tail2e6efb.ts.net/spend/gemini
GET  https://litellm.tail2e6efb.ts.net/quota          # 归一化聚合（主入口）
```

统一聚合由独立仓库 [`ai-balance-service`](https://github.com/yansinan/ai-balance-service) 提供；插件/其他应用只消费 `/quota`：

```bash
curl -s https://litellm.tail2e6efb.ts.net/quota
```

```json
{
  "schema": "ai-balance/v1",
  "generatedAt": "2026-12-18T00:00:00.000Z",
  "providers": {
    "deepseek": { "status": "ok", "kind": "balance", "wallets": [] },
    "minimax":  { "status": "ok", "kind": "token-plan", "models": [] },
    "stepfun":  { "status": "ok", "kind": "subscription", "remainingPercent": 0 },
    "qwen":     { "status": "ok", "kind": "token-plan", "windows": [] },
    "gemini":   { "status": "unavailable", "reason": "litellm:http-404" }
  }
}
```

- **凭据边界**：推理 API key 只在 LiteLLM；Qwen 控制台 Cookie 留在 Balance 侧的 Qwen bridge（LiteLLM `/quota/qwen` 的后端）。`ai-balance-service` 不持有任何 provider key/cookie，只调用 `https://litellm.tail2e6efb.ts.net` 的各家原始路由。
- **链路**：`/quota` 外部 nginx 优先转 LiteLLM `/quota` pass-through（target `http://serverhome.tail2e6efb.ts.net:8081/_ai-balance/quota`，走 tailnet，不用容器网络）；LiteLLM 未加载 `/quota`（404）或不可用时，外部 nginx 回退到 `http://127.0.0.1:8081/_ai-balance/quota`。
- **内部 nginx 池（8081）**：`conf.d/14-ai-balance-internal.conf`；缓存 60s、`?refresh=1` 穿透；upstream 主 `100.66.66.79:4120`（pi0wh），备 `100.66.66.249:4120`（x1tablet，`backup max_fails=2 fail_timeout=30s`）；响应头 `X-Balance-Cache` / `X-Balance-Upstream`。宿主发布 `8081:8081`。

### 判断备用后端（x1）有没有被用到 / 能否下线

`backup` 只在 pi0wh 失败时接管，所以空闲是常态。要计数，在 x1 实例的 `src/server.mjs` 打开访问日志（`BALANCE_ACCESS_LOG=1`）：

- 只记非 `/healthz` 请求（健康检查每分钟一次，不记则空闲容器日志永远只有 1 行启动行，不会增长；json-file 仍 `1m x2`）。
- 日志行：`ISO-time METHOD path query status from=addr`；检查 `docker logs ai-balance-service 2>&1 | grep -v '^ai-balance-service listening'`，无输出 = 自容器启动以来没收到过真实请求。
- x1 checkout：`~/workspace/ai-balance-service`（容器挂 `src`）；pi0wh 副本 `/home/dr/ai-balance-service`（无 .git）。x1 的 `.env`：`BALANCE_NODE_IMAGE=node:24-alpine`、`BALANCE_ACCESS_LOG=1`、`LITELLM_BASE_URL=https://litellm.tail2e6efb.ts.net`。
- **重建坑**：Hermes 终端环境预置 `LITELLM_BASE_URL=http://litellm:4000`，docker compose 的 shell env 优先级高于 `.env`/默认值 → 重建后容器 upstream 指错、`/quota` 全 provider 失败但 HTTP 仍 200。重建用 `env -u LITELLM_BASE_URL docker compose rm -sf && ... create && docker start`，并 `docker inspect ... --format '{{range .Config.Env}}{{println .}}{{end}}'` 核对。另：`rm`/重建会清空容器日志，想保留计数基线就在测完后再重建一次。
- 外部配置：`conf.d/sites/quota-root.conf`；provider 原始路径继续由 nginx 缓存（60s）直接转 LiteLLM；`/quota/all` raw 聚合接口已移除，不再使用 `quota_all.py`。
- LiteLLM 侧 `/quota` pass-through 位于 `~/workspace/liteLLM.docker/config.yaml` 的 `pass_through_endpoints`；要等 LiteLLM 重建（`docker compose up -d`）才生效，期间由外部 fallback 保证可用。
- 插件（`dsh-balance` v2）Host 只代理 `/quota`，Client 兼容 `providers` 信封；`refresh=1` 会穿透到 provider 原始路由。

### 复用 dsh-balance，不要重写解析与回退逻辑

`~/workspace/dsh-balance`（GitHub `yansinan/dsh-balance`）的 `index.js` 已经是完整实现：gateway 优先 → 本地 key / Qwen console cookie / Mintgreen 备用账号 / `bl` CLI 的最后兜底、MiniMax 多平台主机探测、60s/10s 缓存、凭据脱敏。**要新做余额展示/服务时 import 它，不要另写一套 fetch+parse。**

它是 DSH（cordis）插件，导出只有 `inject = ['webServer','connection','credentials']` 和 `apply(ctx)`。独立跑（例如放容器里给别的机器当服务）只需一个极小的 ctx shim：

- `ctx.credentials.resolve(ref)` → 从 `KEY=VALUE` 凭据文件/环境变量返回 `{value}` 或 `undefined`
- `ctx.webServer.register(route)` → 收集 `{kind:'prefix', path:'/api/balance', handler}`，用 `node:http` 按前缀分发 `handler(req, res, {admitted:true})`
- `ctx.connection.admit` 只在不传 peer 时被调用；传了 peer 就跳过
- `ctx.effect(fn)` → 立即执行 `fn()`

要点：dsh-balance 的 Qwen cookie 按 `$HOME/.dsh/qwen-console-cookie`、`$HOME/.dsh/qwen-console-cookie-mintgreen` 读取（`os.homedir()` 受 `HOME` 环境变量影响）——容器里要显式设 `HOME` 并把这两个文件挂到该 `$HOME/.dsh/` 下；凭据文件用 `chmod 600`；挂载不存在的 cookie 文件时 Docker 会建目录（读取会被 catch 视为缺失，但最好先 `touch` 占位）。

## qwen-quota-bridge 的宿主、兜底与迁机

`dsh-balance/gateway/qwen-quota-bridge.py` 是标准库 Python 的 `ThreadingHTTPServer`，
契约：`GET /healthz` → `{ok, cookie, backup, cli}`；`GET /quota/qwen/sectoken`；
`POST /quota/qwen`（body 随意，form/json 都收）。它是 LiteLLM `config.yaml` 中
`/quota/qwen` / `/quota/qwen/sectoken` pass-through 的 target（`http://<bridge-host>:4101/...`）。

- **兜底顺序**：主 cookie → 若主账号 remaining 为 0 或不可读，再试 Mintgreen 备用 cookie →
  最后 `bl usage token-plan --output json`（`QWEN_BRIDGE_BL_BIN`）。响应里的 `qwen_account`
  (`key0` / `mintgreen`) 告诉你实际是哪路服务；正常工作时主账号额度耗尽会看到 `mintgreen`，
  这不是错误。`cli:false` 表示 bl 兜底不可用。
- **bl CLI 兜底的两个现实问题**：① `bl` 的 Linux 二进制是 x86-64 ELF，ARMv6 上跑不了；
  npm 版 `bailian-cli` 能在 ARMv6 Node 20 上装和跑（`bl 2.25.0`，用 npmmirror registry），
  但 python:alpine 容器里没有 node，容器内仍 `cli:false`；真要用需宿主运行或给容器加 node。
  ② **bl 的 console session 会独立过期**：`bl usage token-plan --output json` 报
  `Console session is not logged in or has expired` 时兜底在所有主机都失效（实测 x1 也过期），
  需重新 `bl auth login --oauth --config token-plan`。判断兜底是否真的可用要实测这条命令，
  不要因为 `cli` 二进制在就当成有兜底。
- **迁机/旁路验证**：把 bridge 目录（`qwen-quota-bridge.py` + compose）放到新主机，
  用原生 arm/v6 镜像 `python:3.13-alpine`（arm/v6，42MB）只读挂载脚本和两份 cookie，
  compose 端口只绑新主机 tailnet IP，`restart: unless-stopped`，healthcheck 用 busybox `wget`
  （ARMv6 上 `python -c import urllib.request` 要 ~12s 会超时），加 json-file 日志限额。
  旧主机保持生产不动；用第三台主机比较两边的 `POST /quota/qwen` JSON 语义相等
  （`qwen_account` 与 `data.DataV2.data.data.per*` 字段），并对比延迟（x1 0.5s vs Pi 2.6s）。
  绑 tailscale IP 的容器开机顺序需 systemd `ExecStartPre` 等 `tailscale0` 地址就绪，详见
  `cross-host-service-deploy` 的 `references/armv6-pi-container-parity.md`。
- **切流**：改 `~/workspace/liteLLM.docker/config.yaml` 中 `/quota/qwen` 与
  `/quota/qwen/sectoken` 两处 pass-through target 到新 `http://<new-tailnet-ip>:4101/...`，
  然后重启 litellm；或者通过 nginx 先引流。serverhome 默认只读，需用户批准。

## 余额守护的推荐结构

1. 每 5 分钟查询 `/quota/minimax`、`/quota/stepfun`。
2. 用 **实际模型消耗的窗口**判断阈值：图片/M4/DeepSeek V4.1 Flash 看 weekly；其他模型同时看 5 小时和 weekly。
3. 低于阈值时 block 对应**成员组**；高于恢复阈值时 unblock。建议加回差（例如 ≤10% block，≥15% unblock）避免抖动。
4. 聊天模型：block `MiniMax`/`minimaxSubscribe` 对应的 deployment，现有 fallback 会接 DeepSeek。
5. 图片：不要让 `image-fast` 自己只有一个 MiniMax deployment 然后被 block；把 `image-fast` 做成 priority routing group，成员为 `image-fast-minimax`、`stepfun-image-fast-latest`、`qwen-image-fast-latest`、`qwen-image-latest`，只 block `image-fast-minimax` 成员组。上线前用临时组验证 priority routing 对 `/v1/images/generations` 生效。
6. 验证：`/v1/models`、`/v2/model/info`、实际请求的 `x-litellm-model-id` / `x-litellm-model-api-base`。

## Google

Google 没有 MiniMax 式 API Token Plan；Gemini API 只有 free / paid tier，Google AI Plus/Pro/Ultra 是 Gemini App 订阅，不是 API token 配额。模型清单、Tier 1 的 `$10 / 滚动 10 分钟` spend limit、文本/图片价格见 `google-gemini-model-catalog-and-pricing.md`。

## 余额还有却 402：provider 平台的「project 月度消费上限」

402 文案若写 `Project <uuid> has reached its monthly spending limit (¥40.00) … update the limit in your project settings`，**先别当成余额不足**：

1. 查余额：`curl -s http://127.0.0.1:4000/balance/deepseek`（pass-through，见上表）→ `balance_infos[0].total_balance` 仍 >0（实测 ¥9.90 仍 402）。
2. 这是 DeepSeek 平台按 **project**（即那个 API key 所属 project）设的月度消费封顶，和 LiteLLM 的 budget 配置、和账户余额都是两套机制；只能在 `platform.deepseek.com/projects` 提高/取消（console 操作，月初重置前不会自动恢复）。
3. 「钱花哪了」要用 SpendLogs 归因 —— 注意 **`spend` 列可能是 0**（该 model 没配价），要同时看次数和 `prompt_tokens`：

```sql
-- 哪天烧的（按上游 model 串分桶，别用 model_group）
select "startTime"::date d, count(*) n, sum(prompt_tokens) pt, sum(completion_tokens) ct
from "LiteLLM_SpendLogs"
where "startTime" >= date_trunc('month', now()) and model='openai/deepseek-flash'
group by 1 order by 1;

-- 谁烧的（同一把 key 后常挂多个调用方，user_agent 才能点名）
select metadata->>'user_agent' ua, count(*) n, sum(prompt_tokens) pt, max(prompt_tokens) maxpt
from "LiteLLM_SpendLogs"
where "startTime"::date='YYYY-MM-DD' and model='openai/deepseek-flash'
group by 1 order by 2 desc limit 5;
```

实测形状：单日 759 次 / 3.24 亿 prompt tokens / 单次最高 74.7 万 token，`user_agent` 直指 `deepseek-harness/<ver> dsh-profile/web|desktop` —— 大上下文 harness 一天把整月额度打满。判据：**一天占全月 99% 的用量 = 某个大上下文调用方跑过**，不是日常流量的线性增长；套餐/余额类结论要按「日 + user_agent」两层拆开后才说。

## 相关陷阱

- `POST /fallback` 在 `router_settings.fallbacks` 由 config.yaml 拥有时返回 400；2026-12-20 起 fallbacks 在 DB，接口可用。详见 `routing-fallback-chain-and-alias.md`。
- 图片请求的 `size` 必须满足 provider 最小面积。MiniMax H3 Image 不接受 512×512（面积低于 655360）；用 1024×1024 或更大。
