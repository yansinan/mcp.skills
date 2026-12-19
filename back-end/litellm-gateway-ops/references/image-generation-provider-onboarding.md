# LiteLLM 生图模型接入（DashScope Qwen-Image / StepFun）

目标：把 provider 的文生图模型作为 `mode: image_generation` 的 DB 模型组接入，统一走 LiteLLM `/v1/images/generations`。

## DashScope Qwen-Image

LiteLLM 1.112.1 已内置 DashScope 生图适配：`litellm/llms/dashscope/image_generation/transformation.py`。

模型组配置：

```json
{
  "model_name": "qwen-image-3.0-pro",
  "litellm_params": {
    "model": "dashscope/qwen-image-3.0-pro",
    "api_base": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
    "litellm_credential_name": "qwen"
  },
  "model_info": {"mode": "image_generation"}
}
```

关键点：

- **必须显式写原生 `api_base`**。如果只靠 credential 里的 `https://dashscope.aliyuncs.com/compatible-mode/v1`，LiteLLM 会回退到国际默认 `https://dashscope-intl.aliyuncs.com/...`，国内 key 会失败。
- 模型名用 `dashscope/<model>`，`model_info.mode` 必须是 `image_generation`；标成 `chat` 时 UI 会把它当对话模型。
- 请求参数只映射 `n`、`size`；`size` 从 OpenAI 的 `1024x1024` 自动转成 DashScope 的 `1024*1024`。
- 官方当前 Qwen Image 主型号（2026-12）：`qwen-image-3.0-pro`、`qwen-image-3.0`、`qwen-image-2.1-pro`、`qwen-image-2.0-pro`、`qwen-image-2.0`。日期快照是固定版本，一般不必单独建组。
- 免费额度：2.0 系列常见 `403 AllocationQuota.FreeTierOnly / Free quota exhausted`；此时把该组 `block`，不要让它参与普通调用。3.0/2.1 可能仍有可用额度。

验证：

```bash
curl -s -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  http://127.0.0.1:4000/v1/images/generations \
  -d '{"model":"qwen-image-3.0-pro","prompt":"blue circle icon","n":1,"size":"512x512"}'
```

成功返回 `data[0].url`，URL 是阿里云 OSS 临时链接。

## StepFun

LiteLLM 1.112.1 **没有 StepFun 生图专用适配**。可以用 OpenAI 兼容形态：

```json
{
  "model_name": "step-image-edit-2",
  "litellm_params": {
    "model": "openai/step-image-edit-2",
    "api_base": "https://api.stepfun.ai/v1",
    "litellm_credential_name": "StepFun"
  },
  "model_info": {"mode": "image_generation"}
}
```

- 国际站官方端点：`POST https://api.stepfun.ai/v1/images/generations`，文档当前只列 `step-image-edit-2`。国内 `.com` 还列 `step-2x-large`，两站 key 不通用。
- **Step Plan 的 key 不等于生图权限。** 实测同一把 `STEPFUN_API_KEY`：`/v1/models` 能列出 chat/TTS/ASR，但 `/v1/images/generations` 对 `step-image-edit-2`、`step-2x-large`、`step-1x-*` 全部返回 `400 model ... not supported`。这时组可以建好但必须 `block`，等账号开通生图或换有生图权限的 key。
- 不要因为 `openai/` 能过 chat 就认为生图也能过；必须实际打 `/v1/images/generations` 验证。

## 命名收口：只暴露 `*-latest` 入口

模型多起来后不要在 `/v1/models` 里堆每个上游型号；保留 1–2 个稳定入口，把具体上游写进 `litellm_params.model`：

| 对外模型组 | 上游 | 说明 |
|---|---|---|
| `qwen-image-latest` | `dashscope/qwen-image-3.0-pro` | 当前 Qwen 旗舰，测过可出图 |
| `stepfun-image-fast-latest` | `openai/step-image-edit-2` | StepFun 轻量快速编辑模型；无生图权限时 block |

做法：先 `/model/delete {"id": "<model_info.id>"}` 删掉中间型号组，再 `/model/new` 建稳定别名组；不要保留同名旧组，否则 `/v1/models` 会同时出现多个入口。

## `image-fast` 优先链（MiniMax → StepFun → Qwen）

目标：日常只调 `image-fast`，按可用性自动降级。

| 顺序 | 模型组 | 上游 | 实测 |
|---|---|---|---|
| 1 | `image-fast` | `openai/MiniMax-H3-Image` | 200，约 8–9 秒；`Highspeed` 会 402 套餐等级不支持 |
| 2 | `stepfun-image-fast-latest` | `openai/step-image-edit-2` | 当前 Step Plan key 返回 400 `model not supported`，会被跳过 |
| 3 | `qwen-image-fast-latest` | `dashscope/qwen-image-3.0` | 200，约 50 秒 |
| 4 | `qwen-image-latest` | `dashscope/qwen-image-3.0-pro` | 200，最后兜底 |

MiniMax H3 Image 的套餐配额只消耗 M Plan 的 **weekly** 窗口；出现 `2056` / 429 时先看 `/quota/minimax` 的 `current_weekly_remaining_percent`，不要被 `current_interval_remaining_percent` 的 98% 误导。

config 写法（**2026-12-20 起 `router_settings` 已在 DB：用 `POST /fallback` 或 `POST /config/update` 热改，无需改 config.yaml**；下文为历史 config 写法）：

```yaml
router_settings:
  fallbacks:
    - image-fast: [stepfun-image-fast-latest, qwen-image-fast-latest]
    - qwen-image-fast-latest: [qwen-image-latest]
```

验证真实降级：故意让 MiniMax 触发 429（或临时把主上游打失败），调 `image-fast`；响应 header 的 `x-litellm-model-id` 应等于 Qwen fast 的模型 id，`x-litellm-model-api-base` 应指向 DashScope 原生 endpoint。实测 MiniMax 429 后确实落到 `qwen-image-fast-latest`。

注意：`/model/block` 主部署会让整个 `image-fast` 直接 403，**不能**用来测试 fallback；要测就用上游 429/400。

## Google Gemini / Nano Banana

LiteLLM 1.112.1 的 `litellm/llms/gemini/image_generation` adapter 能把 `gemini-nano-banana-*` 走 `/v1/images/generations`，内部转成 `generateContent`。

```json
{
  "model_name": "Gemini Image",
  "litellm_params": {
    "model": "gemini/gemini-nano-banana-3",
    "api_key": "<解密后的 key，已 strip>"
  },
  "model_info": {"mode": "image_generation"}
}
```

实测：`1024x1024` 返回 200 / 7.5s，`data[0].b64_json` 约 300KB，usage 里 `image_tokens=1120`、`reasoning_tokens=256`。

**关键坑：Google credential 的 API key 末尾可能带空格。** 聊天/Embedding adapter 容错，生图 adapter 直接把它放进 `x-goog-api-key`，httpx 报：

```text
Illegal header value b'REDACTED '
```

修法：建 `image_generation` 组时显式写 `litellm_params.api_key`，对解密值 `.strip()` 后再 POST `/model/new`。只在 credential 里配 `litellm_credential_name` 不够——生图路径会把 `REDACTED ` 占位符当 key。

## 通用验收

1. `GET /v2/model/info?search=<name>` 确认 `model_info.mode=image_generation`、`blocked` 状态正确。
2. `POST /v1/images/generations` 至少测每个可用家族一次，检查 `data[].url`。
3. 对 403/400 的组用 `/model/block` 暂停；`/v1/models` 会不再列出 blocked 组。
4. `/health` 在模型很多时可能 30–60 秒，别把首次超时直接判成故障；用 `/v1/models` 和 `/v2/model/info` 做快速健康检查。
