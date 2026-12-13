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

## 余额守护的推荐结构

1. 每 5 分钟查询 `/quota/minimax`、`/quota/stepfun`。
2. 用 **实际模型消耗的窗口**判断阈值：图片/M4/DeepSeek V4.1 Flash 看 weekly；其他模型同时看 5 小时和 weekly。
3. 低于阈值时 block 对应**成员组**；高于恢复阈值时 unblock。建议加回差（例如 ≤10% block，≥15% unblock）避免抖动。
4. 聊天模型：block `MiniMax`/`minimaxSubscribe` 对应的 deployment，现有 fallback 会接 DeepSeek。
5. 图片：不要让 `image-fast` 自己只有一个 MiniMax deployment 然后被 block；把 `image-fast` 做成 priority routing group，成员为 `image-fast-minimax`、`stepfun-image-fast-latest`、`qwen-image-fast-latest`、`qwen-image-latest`，只 block `image-fast-minimax` 成员组。上线前用临时组验证 priority routing 对 `/v1/images/generations` 生效。
6. 验证：`/v1/models`、`/v2/model/info`、实际请求的 `x-litellm-model-id` / `x-litellm-model-api-base`。

## Google

Google 没有 MiniMax 式 API Token Plan；Gemini API 只有 free / paid tier，Google AI Plus/Pro/Ultra 是 Gemini App 订阅，不是 API token 配额。模型清单、Tier 1 的 `$10 / 滚动 10 分钟` spend limit、文本/图片价格见 `google-gemini-model-catalog-and-pricing.md`。

## 相关陷阱

- `POST /fallback` 在 `router_settings.fallbacks` 由 config.yaml 拥有时返回 400，必须改 config；详见 `routing-fallback-chain-and-alias.md`。
- 图片请求的 `size` 必须满足 provider 最小面积。MiniMax H3 Image 不接受 512×512（面积低于 655360）；用 1024×1024 或更大。
