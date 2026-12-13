# free 组与 Honcho embedding 审计（2026-12-09）

## free 组

审计方法：`GET /model/info` 取 `model_name=free` 的所有 unique 上游模型，逐个用 `model=<upstream>` 打 `/v1/chat/completions`。

- 永久 404（Model not exist）：`deepseek-v3.2-exp`、`qwen-plus-2025-07-28`、`qwen-plus-2025-09-11`、`qwen3-max`、`qwen3-max-2026-01-23`、`qwen3-max-preview`、`qwen3-next-80b-a3b-instruct`。
- 配额 403（Free quota exhausted）：`qwen-flash`、`qwen-plus`、`qwen-plus-2025-01-25`、`qwen-plus-2025-04-28`、`qwen-plus-2025-07-14`、`qwen-plus-latest`、`qwen3.5-plus-2026-02-15`、`qwen3.7-plus`。
- 临时限流：`qwen-turbo`、`github_copilot/gpt-5-mini`。

处置：DB 副本用 `/model/block` 热屏蔽；config 副本注释后，借一次 `/model/new` 的 reconcile 热应用。清理后 `free` 连续 20/20 成功。

## 新加可用免费模型（OpenRouter）

- `openrouter/openrouter/free`（自动选免费模型）
- `openrouter/nvidia/nemotron-3.5-lightning:free`
- `openrouter/meta/muse-ember-1.1:free`
- `openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`

OpenRouter `/api/v1/models` 用 `pricing.prompt == 0 && pricing.completion == 0` 过滤。`google/gemma-4-26b-a4b-it:free` 当时上游 429；`scaledown/toolcall:free` 必须带 tools。

## Honcho embedding

Honcho 固定 `EMBEDDING_VECTOR_DIMENSIONS=1024`，fallback 也必须返回 1024 维。

| Provider | 结论 |
|---|---|
| MiniMax | 有 `embo-01`，但非 OpenAI 兼容：请求 `{"model":"embo-01","type":"db|query","texts":[...]}`，响应顶层 `vectors`；当前 key `base_resp=1008 insufficient balance` |
| DeepSeek | `/v1/models` 无 embedding，官方文档也未提供 |
| StepFun | `/v1/models` 无 embedding，官方文档未提供 |
| Google | `gemini-embedding-001` 仍可用（停用日期 2028-05-14），最新 `gemini-embedding-2`；支持 128–3072 维，Honcho 的 1024 维合法；`gemini-embedding-001` 有免费层。旧 `text-embedding-004` 已于 2026-01-14 停用，`embedding-001` 已于 2025-10-30 停用。Gemini API 支持地区不含中国大陆/香港；OpenRouter 不提供 embedding。LiteLLM 凭据 `google` 存在且 provider 为 `Google_AI_Studio`；充值后 key 已恢复可用（`gemini-3.8-flash` 实测 200），可重新评估 Google embedding；此前的 402 `prepayment credits are depleted` 已解除。 |

可用替代：`github_copilot/text-embedding-3-small` + `dimensions:1024`，实测 200、1024 维。已建 DB 组 `honcho-embed-copilot`，并把 `honcho-embed` fallback 热切为它。

注意：跨模型 embedding fallback 已有维度一致也不代表向量空间一致；当前主模型是 DashScope `qwen3.7-text-embedding-flash`，fallback 仅作故障兜底。若 Honcho 对一致性敏感，应后续统一主模型并重建索引。
