# 双层千问 Token Plan 阶梯（2026-12-17 实测落地）

目标形态：一个供应商的 Token Plan 额度用尽后自动降级到第二个 Token Plan，**DeepSeek 原生只作最后兜底**，
中间不经过 `free` 组（避免流量泄到 openrouter / github_copilot）。

## 一、端点与模型 ID 的事实

| 事实 | 值 | 验证方式 |
|---|---|---|
| 旧 Token Plan base | `https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` | 凭据 `QwenTokenPlan` 的 `api_base` |
| 新 Token Plan base | 同上（同一个端点，只是 key 不同） | 凭据 `qwenTokenPlanMintgreen` |
| 按量付费 base | `https://dashscope.aliyuncs.com/compatible-mode/v1` | 凭据 `qwen` |
| 原生 DeepSeek base | `https://api.deepseek.com/v1` | 容器 env `DEEPSEEK_API_KEY` |

**`deepseek-v4.1-flash` 与 `deepseek-v4.1-flash-1214` 是端点上的两个不同 ID**（`GET {TP base}/models` 同时列出）。
1214 是更新的快照版。用户口径「千问上的 DeepSeek-V4-Flash 是不是最新模型」→ **答案是不一样**，
所以所有 DeepSeek Flash 系列都要统一升到 1214。

TP 端点 `/models` 实测 25 个模型，含 `deepseek-v4.1-flash-1214`、`deepseek-v4-pro`、`deepseek-v4-pro-0813`、
`qwen-image-3.0-pro`、`wan2.7-image`。注意 **`qwen-image-3.0`（非 pro）不存在**（404）。

## 二、组结构（DB 热建，不重启）

```
chat flash:
  qwen-deepseek-flash            -> qwen_ai_platform/deepseek-v4.1-flash-1214  cred=QwenTokenPlan
  qwen-deepseek-flash-mintgreen  -> qwen_ai_platform/deepseek-v4.1-flash-1214  cred=qwenTokenPlanMintgreen
chat pro:
  qwen-deepseek-pro              -> qwen_ai_platform/deepseek-v4-pro            cred=QwenTokenPlan
  qwen-deepseek-pro-mintgreen    -> qwen_ai_platform/deepseek-v4-pro            cred=qwenTokenPlanMintgreen
native 兜底:
  deepseek-native                -> openai/deepseek-flash   api_base=api.deepseek.com/v1
                                  api_key=os.environ/DEEPSEEK_API_KEY
```

**`deepseek` 和 `deepseek-v4-flash` 两个组原本各含 2 个 deployment（TP + native），组内是负载均衡。**
必须把 native 那条 **删出来**（`POST /model/delete {id}`），native 单独成 `deepseek-native` 组，
否则 TP / native 会被随机轮询，「TP 优先」无法保证。

## 三、fallback 链（config.yaml `router_settings.fallbacks`，热加载）

```yaml
- "Gemini":      [qwen-deepseek-pro, qwen-deepseek-pro-mintgreen, qwen-deepseek-flash-mintgreen, deepseek-native]
- "Gemini Fast":[qwen-deepseek-flash, qwen-deepseek-flash-mintgreen, deepseek-native]
- minimax:       [qwen-deepseek-pro, qwen-deepseek-pro-mintgreen, qwen-deepseek-flash-mintgreen, deepseek-native]
- honcho-chat:   [qwen-deepseek-pro, qwen-deepseek-pro-mintgreen, qwen-deepseek-flash-mintgreen, deepseek-native]
- glm:           [qwen-deepseek-pro, qwen-deepseek-pro-mintgreen, qwen-deepseek-flash-mintgreen, deepseek-native]
- stepfun:       [qwen-deepseek-pro, qwen-deepseek-pro-mintgreen, qwen-deepseek-flash-mintgreen, deepseek-native]
- cheap:         [qwen-deepseek-flash-mintgreen, deepseek-native]
- cheep:         [qwen-deepseek-flash-mintgreen, deepseek-native]
- deepseek:      [qwen-deepseek-flash-mintgreen, deepseek-native]
- deepseek-v4-flash: [qwen-deepseek-flash-mintgreen, deepseek-native]
```

要点：

- `cheap`/`cheep` 自身就是旧 TP（deployment 在组内），所以 fallback 从 **Mint Green** 开始，不要再列旧 TP。
- **链尾不要留 `free`**。实测删除后，落到 `openrouter/*` / `github_copilot/*` 的调用从每天几十次 → **0**。
- `cheep` 是 `cheap` 的 alias（`model_group_alias: {cheep: cheap}`），但**两条 fallback 都要写**，
  否则旧名绕过链直接报错（429）。

## 四、落地步骤与顺序

**先文本后生图。** 这类改造用户会分轮下达（「先把文本模型处理完」再动生图）—— 文本链路验收通过后再改生图组，别一轮把两类一起动。

1. **写凭据**（key 原文在远端文件里，别让真值经过对话上下文）：

   ```bash
   # 在 serverhome 上，脚本内读 .envQwenMintgreen → PATCH
   curl -X PATCH http://serverhome/litellm/hermes/credentials/qwenTokenPlanMintgreen \
     -H 'Content-Type: application/json' \
     -d '{"credential_values":{"api_key":"<真key>","api_base":"https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"},
          "credential_info":{"custom_llm_provider":"Dashscope"}}'
   ```

   - `POST /credentials` → 409（已存在时），正确端点是 **`PATCH /credentials/<name>`**。
   - `DELETE /credentials/by_name/<name>` 不是有效路径（会把 `by_name/<name>` 当成名字）。
   - `credential_info.custom_llm_provider` 用 **`Dashscope`**（与 `QwenTokenPlan` 一致）。
   - `POST /key/generate` 是**虚拟 key** 接口，会报 `Invalid key format. LiteLLM Virtual Key must be at least 16 characters`——不要拿它存上游 key。

2. **建组**：`POST /model/new`，`litellm_params` 必写 `model` / `custom_llm_provider=qwen_ai_platform` /
   `api_base` / `litellm_credential_name`；`model_info` 至少 `{"mode":"chat"}`。

3. **升级旧组到 1214**：`POST /model/update {model_name, litellm_params, model_info:{id, mode}}`。
   **先从 `/model/info` 重新取 id**（改过组后 id 会变，用旧 id 会 400 `model not found`）。
   `model_info` 只传 `id` + 要改的字段，别把 `/model/info` 整块回传。

4. **拆 native**：`POST /model/delete {id}` 删掉组内 native deployment → 新建 `deepseek-native` 组
   （`api_key: os.environ/DEEPSEEK_API_KEY` 在 `/model/new` 里会解析）。

5. **改 config.yaml fallback** → **同步进容器** → 等热加载。

6. **删遗留探针组**：DB 里常有历史 `zz_*` 组，一并清掉。

## 五、验收（都要真发请求，不能只看配置）

| 验收项 | 方法 | 通过标准 |
|---|---|---|
| 凭据生效 | `GET /credentials/by_name/qwenTokenPlanMintgreen` | api_base = TP 端点 |
| 组内容 | `GET /model/info` | 每个组只剩预期 deployment；无组混 native |
| fallback 生效 | `GET /fallback/<组>` | 读 **`fallback_models`** 字段；热加载 ~45s，需轮询 |
| 组可达 | `POST /v1/chat/completions` | 200；看响应头 `x-litellm-model-group` |
| **阶梯真降级** | 把第一层凭据改成不存在的名字，再请求 | 自动落到下一层，200 |
| **阶梯真有序** | 请求体带 `fallbacks:[可用的第一层,...]` | 停在第一层，不跳 |
| 无第三方泄流 | spend logs | 改动后 `openrouter/*`、`github_copilot/*`、`model_group='free'` 计数 = **0** |
| 实际上游 | spend logs `model` 列 | `qwen_ai_platform/deepseek-v4.1-flash-1214` / `deepseek-v4-pro` |

**故障注入法**：把目标组的 `litellm_credential_name` 改成不存在的名字（比断网更可控），
发一次请求看是否自动降级，再改回来。这是验证 fallback 真生效的唯一可靠办法。

## 六、坑

- **`/fallback/<组>` 的字段是 `fallback_models`**，不是 `fallbacks`。读错会以为「配置没生效」并白等一轮。
- **同组内两个 deployment 的 id 会在 update 后变** → 每次操作前重新从 `/model/info` 取。
- **`model_info` 整块回传会 HTTP 200 但不持久化**（派生字段是只读的）。只传 `id` + 要改的字段。
- **宿主 config.yaml 与容器 /app/config.yaml 可能不一致**（stale bind mount）：
  `docker inspect` 的 Mounts 显示绑定了，但容器内 mountinfo 里没有这一条 → 运行时是独立普通文件。
  核对 `sha256sum` 两边；不一致时用 `docker exec -i <cid> sh -c 'cat > /app/config.yaml.new && mv …' < config.yaml`
  写进去，再 `docker exec -u root <cid> chown nonroot:root /app/config.yaml`（`nonroot` 用户无权 chown）。
- **fallback 链热加载，model_list 不热加载**（model_list 需重启）。
- **终端回显会把密钥打码（只显示头尾）**—— 那是掩码不是真值；把 `cat` 出来的掩码 PATCH 进 credentials 会 200 但存假 key。真 key 由远端脚本自己读文件、脚本内调 API。
- 旧 TP 额度耗尽后的 429 被 `cooldown_time` 吸收：实测 `cheap` 0.44s vs 直连 mintgreen 0.45s，不必为「消除 429」改链；要彻底消掉可临时 block 旧 TP 到额度重置。
- 别用 `POST /model/groups` —— 该路径不存在（404）。

## 七、生图也能做双层 Token Plan 阶梯（修正后的实测结论）

**能。** 关键是 api_base 必须写成 Token Plan 主机的 **native 生图路径**，而不是 `/compatible-mode/v1`：

```
https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation
```

实测（Mint Green key）：`qwen-image-3.0-pro` HTTP 200 / 47s，`wan2.7-image` HTTP 200 / 16s（快，做 fast 层）。

为什么之前失败：

- LiteLLM 的 dashscope 生图 adapter `get_complete_url()`（`llms/dashscope/image_generation/transformation.py`）：
  - api_base 以 `/compatible-mode/v1` 结尾 → 直接回落 `DEFAULT_API_BASE`（dashscope-intl）→ TP key 在那边 **401 InvalidApiKey**；
  - api_base 是 `token-plan.cn-beijing.maas.aliyuncs.com` 根域名 → `resolve_dashscope_endpoints()` 把
    `token-plan.` / `trial.` 开头的 host **列入排除名单**（`_EXCLUDED_WORKSPACE_PREFIXES`），解析不到 →
    不会帮你补路径；
  - **只有 path 以 `/api/v1/` 开头（`is_dashscope_native_endpoint_url`）才会原样使用** —— 所以要把完整 native 路径写进 api_base。
- 路径别写错：`.../multimodal-generation/image-generation` 是 400 `url error, please check url`；
  正确的是 `.../multimodal-generation/generation`。
- 也别走 `/compatible-mode/v1/chat/completions` 生图：能通但返回 DashScope 原生形状（`output.choices[...]`），
  OpenAI chat adapter 会报 `provider returned a response with no 'choices'`。

### 生图组结构（DB，`mode: image_generation`，`custom_llm_provider: qwen_ai_platform`）

```
qwen-image-latest       -> qwen_ai_platform/qwen-image-3.0-pro   cred=QwenTokenPlan          （旧 TP）
qwen-image-latest-mintgreen -> qwen_ai_platform/qwen-image-3.0-pro   cred=qwenTokenPlanMintgreen
qwen-image-latest-payg  -> dashscope/qwen-image-3.0-pro          cred=qwen  (按量付费兜底)

qwen-image-fast-latest  -> qwen_ai_platform/wan2.7-image         cred=QwenTokenPlan          （旧 TP；TP 上没有 qwen-image-3.0 fast，404）
qwen-image-fast-latest-mintgreen -> qwen_ai_platform/wan2.7-image cred=qwenTokenPlanMintgreen
qwen-image-fast-latest-payg -> dashscope/qwen-image-3.0         cred=qwen
```

fallback（`router_settings.fallbacks`）：

```yaml
- image-fast: [Gemini Image, stepfun-image-fast-latest, qwen-image-fast-latest]
- qwen-image-fast-latest: [qwen-image-fast-latest-mintgreen, qwen-image-fast-latest-payg, qwen-image-latest]
- qwen-image-latest:      [qwen-image-latest-mintgreen, qwen-image-latest-payg]
```

实测：旧 TP 额度耗尽返回 429 `Throttling.AllocationQuota` 时，会自动落到 mintgreen 并 200 出图
（spend logs: `model_group=qwen-image-latest-mintgreen`, `model=qwen_ai_platform/qwen-image-3.0-pro`）。

注意：`/v1/images/generations` 的响应头**不带** `x-litellm-model-group`，别拿它验收 —— 用 spend logs 的 `model_group`+`model`。

