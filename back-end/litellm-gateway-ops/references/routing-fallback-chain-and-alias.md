# Fallback 链的嵌套语义、组别名改名，以及怎么在不碰生产配置的前提下验证

三件事：`router_settings.fallbacks` 的链怎么走、组名怎么安全地改、以及怎么用隔离实验证明链的语义。

## 链是**可以嵌套**的

一个 fallback 目标自己失败时，路由器会解析**那个目标自己的链**继续往下走。所以分层写法有效：

```yaml
router_settings:
  fallbacks:
    - cheep: [stepfun]              # cheep 的第一跳是 stepfun
    - stepfun: [deepseek-v4-flash]  # stepfun 自己失败时接 deepseek
```

不必把 `deepseek-v4-flash` 在 `cheep` 的链里重复列一遍。

**平铺写法更直观，且不依赖嵌套语义** —— `cheep: [stepfun, deepseek-v4-flash]` 一步到位。两种写法**不要混用**：同一组要么自己列全，要么只指一跳。

嵌套的代价：`stepfun` 的链是**全局的**。给它配了链之后，任何**直接**请求 `stepfun` 的调用（不只是从 `cheep` 过来的）失败时也会降到 `deepseek`。这通常是想要的（单用一个组也不该硬失败），但如果你要求 stepfun 请求必须硬失败，就用平铺写法。

## Fallback 目标按 provider / 计费口径建专用组

fallback 写的是**模型组名**，不是裸的 `provider/model`。如果目标必须固定到某个 provider、凭据或计费端点（例如 Qwen Token Plan 的 DeepSeek Pro/Flash），先建两个专用组，再让上游组指向它们：

```yaml
router_settings:
  fallbacks:
    - "Gemini": [qwen-deepseek-pro]
    - "Gemini Fast": [qwen-deepseek-flash]
```

专用组里显式写 `model`、`custom_llm_provider`、`api_base`、`litellm_credential_name`，不要复用同名但混有多个 deployment/凭据的组（如 `deepseek-v4-flash` 可能同时有 Token Plan 和官方 DeepSeek 两条路由；fallback 进去后路由器可能轮询到另一条，计费口径无法保证）。验收看两处：`/model/info` 里该组的 `litellm_params`，以及 `LiteLLM_SpendLogs.model` 是否记录为预期的 `provider/model`。

### 链的匹配规则

按 `get_fallback_model_group` 的顺序解析：**精确匹配 → 去掉前缀的匹配 → 带 provider 前缀的匹配 → 通配 `*`**。

`*` 通配只在**所有**具体组都没命中时才生效 —— 所以一个 catch-all 不会遮蔽后面某个组自己的链。

`get_fallback_model_group_for_lookup_groups` 按「查找组」的顺序取第一条**具体链**：查找组依次是「预路由钩子选中的组 → 实际路由到的组 → 请求里写的组 → 请求原本要用的组」。所以同一份配置下，不同入口可能解析出不同的链。

### 分层改 fallback 的正确顺序

1. 先给**中间组**配好它自己的链（`stepfun: [...]`）
2. 再把**上游组**的链改成只指一跳（`cheep: [stepfun]`）
3. 验证：`GET /fallback/<group>` 读的是**路由器实际生效**的链，不是你写的文件

```bash
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:4000/fallback/cheep
# {"model":"cheep","fallback_models":["stepfun","deepseek-v4-flash","free"],"fallback_type":"general"}
```

## 暂停一个 provider 组（额度不足）

**`POST /fallback` 不是万能热改。** 当 `router_settings.fallbacks` 已经写在 config.yaml 时，接口会返回 400：`router_settings key 'fallbacks' is set in the config file and cannot be changed here`；此时 DB 里的 fallback 副本会被忽略。必须改 config，再用一次 `get_config()`（例如 `GET /v2/model/info`）让它生效。

> 2026-12-20 起 fallbacks 已迁入 DB（config.yaml 不再有 `router_settings`），`POST /fallback` 生效，不再 400。若哪天 config.yaml 又写回该键，仍会回到上面的旧行为。

1. 用 `POST /model/block {"model_id": "<model_info.id>"}` 屏蔽 DB deployment；验证 `/v1/models` 不再列出该组，直接请求返回 403 `Model is blocked`。
2. 把指向该组的所有 fallback 改成下一跳（如 `deepseek-v4-flash`）。**`POST /fallback` 可能失败**：如果宿主 config.yaml 曾被替换（写文件时换了 inode），容器内会出现 `Config file not found: /app/config.yaml`，`docker cp` 也会报 `device or resource busy`。这是 stale bind mount（`/proc/self/mountinfo` 里显示 `config.yaml//deleted`），但**不用重启容器也能修**：

```bash
PID=$(docker inspect -f '{{.State.Pid}}' litellm)
# 进入容器 mount namespace，lazy-unmount 掉已删除的 config.yaml
sudo nsenter -t "$PID" -m -r -- /app/.venv/bin/python3 -c \
  'import ctypes; ctypes.CDLL(None,use_errno=True).umount2(b"/app/config.yaml",2)'
# 把宿主当前 config 写进容器；必须用 root，之后 chown 给运行用户
docker exec -u root -i litellm sh -c 'cat > /app/config.yaml' \
  < /home/dr/workspace/liteLLM.docker/config.yaml
docker exec -u root litellm chown nonroot:root /app/config.yaml
```

修完后 `/v2/model/info` 会恢复 200，`get_config()` 也会顺带读到宿主 config 里新的 fallback；UI 的模型管理页不再报 `Config file not found`。`docker cp` 单独用仍会因 mount point busy 失败，必须先 umount。

3. 验证运行态：`/fallback/<group>` 应返回新值；blocked 组也可能通过嵌套链落到下一跳，但不要只看旧元数据，必须用真实请求确认响应里的 `model` 是下一跳（如 `dashscope/deepseek-v4.1-flash`）。
4. 容器内 `/app/config.yaml` 此时是普通文件，不是 bind mount；下次重启会重新挂载宿主文件。宿主 config 仍是唯一持久化来源。

## 热改 fallback 后，确认容器真的读到了 config

宿主 `config.yaml` 与容器 `/app/config.yaml` 可能已经分叉（stale bind mount 修复后尤其常见）：`docker cp litellm:/app/config.yaml` 读到的可能是宿主源文件，而 `docker exec litellm sha256sum /app/config.yaml` 读到的才是进程实际看的文件。两者不一致时以 `docker exec` 为准。

推荐写入方式（不重启）：

```bash
docker exec -u root -i litellm sh -c 'cat > /app/config.yaml' < /home/dr/workspace/liteLLM.docker/config.yaml
docker exec -u root litellm chown nonroot:root /app/config.yaml
docker exec litellm sha256sum /app/config.yaml
sha256sum /home/dr/workspace/liteLLM.docker/config.yaml
```

两个 hash 一致后，`GET /fallback/<group>` 通常 10 秒内就能读到新链；没变再等 30–45 秒，不要急着重启。

## 组改名用 `model_group_alias`，不要新建组

想把一个组换个拼写（`cheep` → `cheap`）同时保持旧名可用，**不要**用 `/model/new` 建一个同 upstream 的新组 —— 那会变成**两批 deployment 被路由器负载均衡**，每次请求在两者间随机（行为不一致时表现为「时好时坏」）。也不要去动 `model_name`（那是与所有调用方、fallback 规则的契约）。

官方机制是 `router_settings.model_group_alias`：

```yaml
router_settings:
  model_group_alias:
    cheap: cheep                 # 简单形式
    # cheap: {model: cheep, hidden: true}   # 带隐藏选项
```

- `cheap` 解析到 `cheep` 组，**共享同一批 deployment、同一条 fallback 链**，旧名 `cheep` 照常工作。
- 两种写法都支持：`{"alias": "target"}` 与 `{"alias": {"model": "target", "hidden": true}}`（`resolve_model_group_alias`）。`hidden` 用于把别名从 `/v1/models` 列表里藏起来。
- **别名也参与 fallback 键匹配**：`names = {*model_names, *self.model_group_alias, *bare}` —— 键写成别名同样命中。
- 畸形条目必须容忍而不能抛错：映射可能来自 key/team 行而非已校验的 config，一个坏值不该让请求中途炸掉。

**别忘了调用方**：网关认得 `cheap` 不等于调用方认得。Hermes 之类的调用方有自己的模型白名单，别名必须也登记进去，否则调用方拒绝这个模型名。

### 别名是「相加」不是「替换」：收掉重复组还要删原 deployment

`model_group_alias` 把目标组的 deployments **追加**到同名组上，不是替换。所以「把 `deepseek-v4-flash` 收成 `cheap` 的别名」只做一半的话，`/model/info` 里该组会列出两条 deployment：自己原来那条 + `cheap` 那条（同一个 UUID 在两个组名下出现）。要真正收掉，还要删掉原组自己那条：

```bash
POST /model/delete {"id": "<原组自己的 model_info.id>"}
```

正确顺序：

1. 在 config.yaml 的 `router_settings.model_group_alias` 里加 `<旧组名>: <目标组名>`
2. 同步进容器（`docker exec -i ... cat > /app/config.yaml` + `chown`），轮询等热加载（约 10–45 秒）；判定生效的方法：`/model/info` 里该组已出现目标组的 UUID
3. 再 `POST /model/delete {"id": "<原组自己的 id>"}`
4. 验证：`/model/info` 里 `cheap` / `cheep` / `deepseek-v4-flash` 三条指向**同一个** UUID

先删原 deployment 再等 alias 生效会有空窗（请求 400 / 无 deployment），所以顺序不能反。别名**不改 fallback 查找键** —— 别名条目仍要在 `router_settings.fallbacks` 里各写一条。

## 隔离实验：不动生产配置就验证链的语义

**请求体里的 `fallbacks` 会「替换」路由器的链**（不是追加）：

```python
fallbacks: Final = request.get("fallbacks", walked["fallbacks"])
```

这给了两个杠杆：可以在单次请求里指定任意链形状，也可以**不碰** `config.yaml` 就测。

配合一个「必然失败」的临时组（`api_base` 指向没人监听的端口 → 连接错误），就能跑出平铺 / 嵌套 / 对照三组矩阵：

| 实验 | 请求级 fallbacks | 期望 |
|---|---|---|
| A 平铺 | `[{fail: [fail2, good]}]` | 命中 `good` |
| B 嵌套 | `[{fail: [fail2]}, {fail2: [good]}]` | 命中 `good`（若嵌套成立） |
| C 对照 | `[{fail: [fail2]}]`（`fail2` 无链） | **失败**，证明 A/B 不是巧合 |

**C 是关键**：没有它，B 命中 `good` 也可能只是巧合。有了 C，结论才站得住。

```python
# 临时组：必然失败
POST /model/new {"model_name":"zz_fail","litellm_params":{
    "model":"openai/deepseek-flash","api_base":"http://127.0.0.1:9/v1","api_key":"dummy"}}

# 每次请求带请求级 fallbacks
POST /v1/chat/completions {"model":"zz_fail", "messages":[...],
    "fallbacks":[{"zz_fail":["zz_fail2","deepseek-v4-flash"]}]}
```

现成探针：`scripts/routing-fallback-chain-probe.py`（自带临时组的建/删，不需要手写）。

### 清理：删临时组要 UUID，不是名字

`/model/delete` 收的是 `model_info.id`（UUID），**不是 model_name**：

```bash
# 先从 /model/info 取 id
GET /model/info   -> data[].model_info.id
# 再删
POST /model/delete {"id": "106c0e59-b1f5-4600-9db9-dd2c29739d96"}
```

传名字会得到 `400 Model with id=<name> not found in db` —— 看着像组不存在，其实是参数形态不对。

## 车队拓扑：自建容器只走内部网络

在这个 Docker 车队里给服务加容器时，**接进既有的 `nginxNet`，不映射主机端口**，只用网络内的 DNS 名互相访问：

```bash
docker run -d --name <svc> --network nginxNet --restart unless-stopped <image>
# LiteLLM 侧引用：http://<svc>:8000/mcp
```

不映射 `-p` 端口：这些容器是内部组件，暴露到主机端口只会多一个攻击面和一份端口管理负担。外部要访问就由 nginx 统一代理。

（但如果 stdio 脚本能写成零新依赖，**优先不加容器** —— 见 `references/mcp-body.md`。少一个常驻进程就是少一份维护。）

## 多模态（vision）链：fallback 落点必须是会看图的模型

Hermes 的 `auxiliary.vision` 指向 LiteLLM 的 `minimax` 组。`minimax` 组主源是 MiniMax Token Plan，429 时整组走 fallback。
**fallback 不能落 `qwen-deepseek-pro` / `-pro-mintgreen`（deepseek-v4-pro 是纯文本）**：图片请求它不报错，照常 200 然后回一句「图片没有提供」或瞎猜颜色 —— `vision_analyze` 静默失灵。
落点必须用多模态那一档：`qwen-deepseek-flash-mintgreen`（deepseek-v4.1-flash-1214）→ `deepseek-native`。

2026-12-17 四色判别实测（32×32 纯色红/绿/蓝/黄，问「什么颜色」）：

| model 组 | 结果 |
|---|---|
| cheap / qwen-deepseek-flash-mintgreen（v4.1-flash-1214）| 4/4 正确 ✅ |
| free（dashscope/qwen3.5-plus）| 4/4 ✅ |
| subscripe（MiniMax-M4）| 4/4（命名偏「灰褐/浅绿/浅黄」）✅ |
| qwen-deepseek-pro / -pro-mintgreen（v4-pro）| 瞎猜（"红色" / "图片没有提供"）❌ |
| deepseek-native（DeepSeek 官方）| 402 月度额度用尽，没测到 |

排查要点：带图请求返回 200 但答案是瞎编 → 先看响应的 `model` 字段或 `LiteLLM_SpendLogs.model` 落到哪个 deployment。`minimax` 组响应 model = `qwen_ai_platform/deepseek-v4.1-flash-1214` 才算对。
隔离实验：建一条无 fallback 的单条探针组（`/model/new`）直接打图，看上游真实报错（本次即看到 `minimaxSubscribe` 的 429「已达到 Token Plan 用量上限」）；用完记得 `/model/delete` 传 UUID。
