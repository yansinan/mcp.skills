# Google Gemini 模型清单与价格（LiteLLM 选型）

目标：查清一个 Google AI Studio 凭据实际能用哪些 Gemini 模型，以及在 LiteLLM 里该选哪些；同时区分 Google App 订阅与 API 按量付费。

## 先分清产品

- **Gemini API Free tier**：免费 token，模型/速率受限，内容会用于改进产品，不适合生产。
- **Gemini API Paid tier**：prepay 或 pay-as-you-go，按 token / 图片计费；LiteLLM 使用的就是这一层。
- **Google AI Plus / Pro / Ultra**：Gemini App 订阅，额度是 App 内的 5 小时/每周限制，**不是 API token 配额**，不能拿来抵扣 LiteLLM 调用。
- **Vertex AI / Gemini Enterprise**：企业级，另一套计费。

**Google 没有 MiniMax 那种 API Token Plan。** 用户说“Google Token Plan”时先确认是不是指 Google AI Pro/Ultra；两者不能混为一谈。

## 用凭据列上游模型

`/model/info` 只显示 LiteLLM 已配置的模型组，**不会列出上游可用模型**。要列上游，先用 LiteLLM 的 `google` 凭据解出 api_key，再调 Google `models.list`。

凭据在 `LiteLLM_CredentialsTable.credential_values` 里是加密的：

```bash
# 1) 从 DB 取加密 JSON（不要把值打印到 transcript）
docker exec -i litellm_db psql -U llmproxy -d litellm -Atq \
  -c "select credential_values::text from \"LiteLLM_CredentialsTable\" where credential_name='google';" \
  > /home/dr/.cache/google_cred_enc.txt
```

```python
# 2) 在 litellm 容器内解密并调 models.list
import sys, json, urllib.request, urllib.parse
from litellm.proxy.common_utils.encrypt_decrypt_utils import decrypt_value_helper
vals = json.loads(sys.stdin.read().strip())
key = decrypt_value_helper(vals["api_key"], "api_key")
url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000&key=" + urllib.parse.quote(key)
d = json.loads(urllib.request.urlopen(url, timeout=60).read())
for m in d.get("models", []):
    print(m["name"].removeprefix("models/"), m.get("supportedGenerationMethods"))
```

```bash
docker cp /home/dr/.cache/glist.py litellm:/tmp/glist.py
docker exec -i litellm /app/.venv/bin/python3 /tmp/glist.py \
  < /home/dr/.cache/google_cred_enc.txt
```

注意：`/credentials/by_name/google` 返回的是 masked 值，拿去直接调 Google 会 401；必须走上面的解密路径。全程只打印 key 长度，不打印 key。

## 目录怎么读

`models.list` 通常返回几十个（当前约 70 个）。按 `supportedGenerationMethods` 分组：

| 方法 | 含义 |
|---|---|
| `generateContent` | 文本/多模态 chat；也包括 Nano Banana 图像生成、TTS 等 |
| `embedContent` | Embedding |
| `bidiGenerateContent` | Gemini Live / 实时音频 |
| `createDecision` | Decision 专用 |
| `generateAnswer` | AQA 专用 |

模型 ID 会随 preview/legacy 变化；**以每次 `models.list` 的结果为准，不要照抄旧清单**。

### 重点模型族

| 族 | 代表 ID | 用途 |
|---|---|---|
| Gemini 4 | `gemini-4-carbon` / `-neon` / `-hydrogen` | 旗舰 / 通用 / 快速 |
| Gemini 3.8 | `gemini-3.8-flash` | 当前性价比 Flash；注意 2027-01-01 起价格上调 |
| Gemini 3.1 | `gemini-3.1-pro-preview`、`gemini-3.1-flash-lite` | Pro / 低价 Lite |
| Gemini 2.5 | `gemini-2.5-pro` / `-flash` / `-flash-lite` | 旧代稳定型号 |
| Nano Banana | `gemini-nano-banana-3`、`gemini-nano-banana-2.1`、`gemini-3.1-flash-image`、`gemini-3-pro-image` | 图像生成/编辑 |
| Embedding | `gemini-embedding-2`、`gemini-embedding-001` | 向量 |
| TTS | `gemini-3.8-flash-tts`、`gemini-3.8-flash-lite-tts` | 语音合成 |
| Live | `gemini-4-live`、`gemini-3.8-live` | 实时音频 |

`gemini-4-argon` 已 deprecated，会自动转 `gemini-4-carbon`，不要单独建组。重复别名（如 `nano-banana-pro-preview` 与 `gemini-3-pro-image`）只保留一个入口。

## LiteLLM 配置前缀

Google AI Studio 凭据在 LiteLLM 里的 provider 是 `Google_AI_Studio`，模型串用：

```yaml
model: gemini/gemini-3.8-flash
```

Embedding：`gemini/gemini-embedding-2`。

**LiteLLM 1.112.1 已支持 Google Gemini 图像模型走 `/v1/images/generations`。** adapter 内部把请求转换成 `generateContent`，`model_info.mode` 仍写 `image_generation`。实测 `gemini/gemini-nano-banana-3` 1K 图 200 / 7.5s，返回 `data[0].b64_json`。

### 已落地命名（2026-12-13）

| 对外组名 | 上游 | 用途 |
|---|---|---|
| `Gemini` | `gemini/gemini-4-neon` | 高性能通用 / Advisor 候选 |
| `Gemini Fast` | `gemini/gemini-4-hydrogen` | 快速日常 |
| `Gemini Image` | `gemini/gemini-nano-banana-3` | 最新生图 |
| `honcho-embed-google` | `gemini/gemini-embedding-2` + `dimensions: 1024` | Honcho embedding fallback |
| `Gemini` fallback | `qwen-deepseek-pro` | Qwen Token Plan 的 DeepSeek V4 Pro |
| `Gemini Fast` fallback | `qwen-deepseek-flash` | Qwen Token Plan 的 DeepSeek V4.1 Flash |

### 必须注意的两个坑

- **Google API key 末尾空格**：聊天/Embedding adapter 会容错，生图 adapter 直接放进 `x-goog-api-key` header，httpx 报 `Illegal header value b'... '`。建 `image_generation` 组时显式写 `litellm_params.api_key`，并对解密值 `.strip()`；不要把带空格的 credential 直接交给生图路径。
- **不要把 Google embedding 塞进 `honcho-embed` 主组做负载均衡**：不同模型的向量空间不兼容，会随机污染现有 1024 维索引。正确做法是建 `honcho-embed-google`，再把 `router_settings.fallbacks` 的 `honcho-embed` 改成 `[honcho-embed-google, honcho-embed-copilot]`，只作为降级。

## 价格（Paid tier，USD/1M tokens）

| 模型 | 输入 | 输出 | 1M 输入 + 1M 输出 | $10 约可跑（50/50） |
|---|---:|---:|---:|---:|
| `gemini-3.1-flash-lite` | $0.25 | $1.50 | $1.75 | 11.4M |
| `gemini-3.5-flash-lite` | $0.30 | $2.50 | $2.80 | 7.1M |
| `gemini-3.8-flash` | $0.75 | $3.75 | $4.50 | 4.4M |
| `gemini-4-hydrogen` | $1.50 | $7.50 | $9.00 | 2.2M |
| `gemini-4-neon` | $3.00 | $15.00 | $18.00 | 1.1M |
| `gemini-4-carbon` | $4.00 | $20.00 | $24.00 | 0.83M |
| `gemini-3.1-pro-preview` ≤200k | $2.00 | $12.00 | $14.00 | 1.43M |

图片按输出图片 token 计费，1K 约：

| 模型 | 1K 图片 |
|---|---:|
| `gemini-nano-banana-3` | $0.0336/张 |
| `gemini-nano-banana-2.1` | $0.0336/张 |
| `gemini-3.1-flash-lite-image` | $0.0336/张 |
| `gemini-3.1-flash-image` | $0.067/张 |
| `gemini-3-pro-image` | $0.134/张 |

$10 约可生成 298 张 Nano Banana 3/2.1/2 Lite 的 1K 图片，约 149 张 Nano Banana 2，约 75 张 Nano Banana Pro（未计输入 token）。

## 速率与预算

- Google API 的用量限制是 **RPM / TPM / RPD**，按项目计，RPD 太平洋时间午夜重置。
- Tier 1 额外有 **$10 / 滚动 10 分钟** 的 spend rate limit；月度预算和它不是一个维度，短时间大量生图可能先 429。
- 月度上限/自动充值属于 AI Studio 的预算设置，不是 token 套餐。

## 验证

配置前至少做一次最小 `generateContent`：

```json
{
  "contents": [{"parts": [{"text": "只回复 OK"}]}],
  "generationConfig": {"maxOutputTokens": 8, "temperature": 0}
}
```

HTTP 200 且返回 `usageMetadata` 才说明 key/计费可用；`maxOutputTokens` 太小可能被 thinking token 吃光，正文为空但 200 仍算通路成功。

## 常见坑

- 用 `/model/info` 当“Google 可用模型清单”——它只列已配置组；上游清单必须 `models.list`。
- 用 masked credential 直连 Google——401；要在容器内解密。
- 把 Google AI Pro/Ultra 当成 API 配额——不行，API 仍按量计费。
- **LiteLLM 1.112.1 可以直接用 `/v1/images/generations` 调 Google 图像模型**，adapter 内部会转成 `generateContent`；不要以为必须绕过 LiteLLM 自己拼 Google 原生请求。
- **Google prepay 余额耗尽会返回 402 `RESOURCE_EXHAUSTED` / `Your prepayment credits are depleted`。** 这不是路由配置错误；给 `Gemini` / `Gemini Fast` 配好专用 fallback，并看 `LiteLLM_SpendLogs.model_group` 确认实际落到 fallback。主模型行可能出现 `completion_tokens=0`，别把它当成模型正常回答。
- 忽略 preview/地区限制——`models.list` 里有不等于当前项目/地区一定能调；逐个 probe。
