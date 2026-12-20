---
name: headroom-proxy-ops
description: "Use when operating or verifying the Headroom proxy."
version: 1.2.0
author: Hermes Agent
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [headroom, proxy, nginx, hermes-plugin, serverhome]
    related_skills: [litellm-gateway-ops, waybar-headroom-stats]
---

# Headroom Proxy 运维与接入

serverhome 上的 Headroom 上下文压缩代理（headroomlabs-ai/headroom）的部署位置、经 nginx 的验证方法、Hermes `headroom_retrieve` 插件安装，以及 retrieve 端点的硬限制。

## When to Use

- 要检查/验证 headroom 代理是否正常（health、models、chat、经 nginx）。
- 要在 Hermes 上安装或启用 `headroom_retrieve` 插件，或排查 `<<ccr:...>>` 标记无法回捞。
- 遇到 `/headroom/...` 返回 404 或 5xx/fallback 行为，需要区分 nginx 路由与代理自身守卫。
- 评估/启用 headroom MCP 或比较「Hermes 插件 vs MCP」对模型与链路的影响（见「headroom-mcp 与 Hermes 插件」节）。
- 要汇报/核对 headroom 的实际效果：省了多少 token、有没有多耗回合（见「统计与效能核对」节）。
- 工具输出被压成 `<<ccr:...>>` 导致重跑、要调压缩阈值，或查本地 AI 压缩引擎（Kompress）现状（见「压缩阈值与本地 AI 引擎」节）。

- 要对齐 headroom 模型元数据（context limit/pricing）、改 headroom 配置、或判断某项配置能不能热加载（见「配置热加载边界」「模型元数据对齐 LiteLLM」节）。

## 部署拓扑（serverhome，只读）

| 项 | 值 |
|---|---|
| 官方源码 | `~/workspace/headroom`（插件在 `plugins/hermes/headroom_retrieve/`，文档 `docs/content/docs/hermes.mdx`、`ccr.mdx`） |
| 部署目录 | `~/workspace/headroom.docker`（docker compose + `.env`） |
| 容器 | `headroom`，**`ghcr.io/headroomlabs-ai/headroom@sha256:613126d0…`（main 2026-12-19 构建 rev 3d871e2，含新的 CCR 工具描述；旧 0.46.0 = af9f752）**，**`network_mode: container:nginx`（共享 nginx netns，监听 netns 内 8787；不再 publish 3999）** |
| nginx | 容器 `nginx`（`nginxNet` 172.20.0.7），配置在 `~/workspace/dockers/nginx.docker/conf.d/`（bind mount）；`docker exec nginx nginx -s reload` 优雅重载 |
| 上游 LLM | `OPENAI_TARGET_API_URL=https://litellm.tail2e6efb.ts.net/hermes` |
| 客户端 base_url | Hermes provider `custom:headroom` → `https://litellm.tail2e6efb.ts.net/headroom/v1`（api_key 留空，鉴权由 nginx 注入） |

要点：

- nginx 同时暴露 `location /headroom/` 和 `/litellm/headroom/`（`13-litellm-site.conf` 两处 + `11-tailscale-site.conf` 一处），均 `proxy_pass http://127.0.0.1:8787/` + `proxy_set_header Host "127.0.0.1:8787"`（见「方案 B」），先清空再注入 LiteLLM Bearer；`proxy_intercept_errors on` + `error_page 502 503 504 = @headroom_fallback_temp`（2026-12-20 起）做 5xx 兜底：命名 location 用 `rewrite ^/(?:litellm/)?headroom/(.*)$ /$1 break;` + `proxy_pass http://litellm_pool;` 保留方法与子路径，注入 LiteLLM `temp` 通道 key（路径 `/litellm/temp/` 的 Bearer）。**不要改回 `error_page ... = /litellm/hermes/`（或任何 URI 形式）**：nginx 的 error_page URI 重定向会把非 GET/HEAD 改成 GET 并丢掉子路径，`POST /headroom/v1/chat/completions` 会变成 `GET /`，从 LiteLLM 拿到 200 的 API 文档 HTML（静默坏掉，看起来像成功）。验证手法：临时探针 conf 里放一个指向 `127.0.0.1:9` 的死上游 location + 同一份命名 location，在 nginx 容器内 `docker exec nginx curl -X POST http://127.0.0.1:<probe_port>/headroom/v1/chat/completions`，应返回真 chat.completion，且 SpendLogs 的 `metadata->>'user_api_key_alias'` = `temp`；用完删探针再 reload。nginx 容器不是 host 网络，探针端口只能在容器内 curl。
- 容器内部只监听 **8787**（`--port 8787`），不由 `HEADROOM_PORT=3999` 改变；现在监听在 nginx 的 netns 里，宿主机没有 3999 端口。容器里没有 `curl`，用 `docker exec headroom python3 -c "...urllib..."` 探测。
- serverhome 约定只读：在其上只读文件/查容器；插件与配置装到客户端本机。
- `~/workspace/headroom` 的 git 对象可能损坏（packfile mismatch / bad object HEAD）——直接读工作树文件，不要依赖 git 命令。

## 经 nginx 验证（客户端执行）

```bash
BASE=https://litellm.tail2e6efb.ts.net/headroom
curl -s $BASE/health                      # 期望 200 {"status":"healthy","ready":true,...}
curl -s $BASE/v1/models                   # 期望 200 模型列表
curl -s -X POST $BASE/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"minimax","messages":[{"role":"user","content":"回复一个字：好"}],"max_tokens":16,"stream":false}'
```

也可以直接跑 `scripts/verify-headroom-via-nginx.sh`。

## Hermes `headroom_retrieve` 插件安装（客户端）

1. 从 serverhome 拷插件：
   ```bash
   ssh dr@100.66.66.203 'tar -C ~/workspace/headroom/plugins/hermes -cf - headroom_retrieve' | tar -C ~/.hermes/plugins -xf -
   ```
2. 改 `~/.hermes/plugins/headroom_retrieve/__init__.py` 的 `_PROXY_URL`：默认 `http://127.0.0.1:8787`；走 nginx 的客户端改成 `https://litellm.tail2e6efb.ts.net/headroom`。
3. 启用：`hermes plugins enable headroom_retrieve --no-allow-tool-override`（写入 `plugins.enabled`，gateway 自动 reload，工具下一会话生效）。
4. toolset 加入 `headroom`：`hermes config set toolsets '["hermes-cli", "browser", "headroom"]'`（按现有项改写）。
5. 校对：`hermes plugins list | grep -i headroom` 应显示 `enabled`（user 源）。

Pitfall：`~/.hermes/config.yaml` 被文件工具（write_file/patch）拒绝（security-sensitive）——只能用 `hermes config set` / `hermes plugins enable`，且先 `cp ~/.hermes/config.yaml ~/.hermes/config.yaml.bak.$(date +%Y%m%d-%H%M%S)`。

## 硬限制：`/v1/retrieve` 只允许 loopback

- 路由：`@app.post("/v1/retrieve", dependencies=[Depends(_require_loopback), Depends(_require_same_origin)])`（`headroom/proxy/server.py`；`/v1/retrieve/stats`、`/v1/retrieve/{hash_key}`、`/v1/retrieve/tool_call` 同守卫）。
- `require_loopback`（`headroom/proxy/loopback_guard.py`）要求 peer IP 与 `Host` 头**同时**是 loopback，否则 `HTTPException(404)`，返回空 body 的 `{"detail":"Not Found"}`——故意伪装成无此路由。
- 实测判别：经 nginx 或从 serverhome 宿主机 `curl 127.0.0.1:3999` 都 404（容器看到的 peer 是 docker 网关，非 loopback）；容器内 `127.0.0.1:8787` 才返回真 handler 响应 `{"detail":"Entry not found (CCR TTL: 1800 seconds)"}`。
- 没有环境变量能放行 retrieve（`HEADROOM_COMPRESS_ALLOW_REMOTE` 只作用于 `/v1/compress`）。所以**不要在 nginx 上反复排查这个 404**。
- 影响与真实状态：**方案 B 之前**经 nginx 的 retrieve 永远 404（插件「备而不可用」）；**方案 B 之后（headroom 并入 nginx netns，2026-12-19 落地）经 nginx 的 `/v1/retrieve*` 已可直接用**——假 hash 返回真 handler 的 `{"detail":"Entry not found (CCR TTL: 1800 seconds)"}`，插件 HTTP 回捞与代理侧 CCR 都可工作；只有 peer/Host 不是 loopback 时才再出现 `{"detail":"Not Found"}`。另一条路是代理侧 CCR 服务端拦截（OpenAI/Anthropic 路径：响应里**只有** `headroom_retrieve` 调用时由代理查 CCR 存储续写；混合响应仍下发客户端 → 插件执行 → 404），但该路径成立还缺两个前提：
  - 流式 `/v1/chat/completions` 需要 `HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1` 才会代答（默认 false）；**2026-12-19 已按方案 A 启用**（dr 批准），见下节「方案 A」；
  - CCR store 里真的有条目。容器内 loopback 查（容器无 curl）：`docker exec headroom python3 -c "import urllib.request,json; d=json.loads(urllib.request.urlopen('http://127.0.0.1:8787/v1/retrieve/stats').read()); print(d['store'])"` — `entry_count` / `total_retrievals` 为 0 说明连可取回的 hash 都没有（日志 `TOIN: ... 0 retrievals, 0.0% retrieval rate` 同义）。
  启用后验证结果（2026-12-19）：stream 请求日志出现 `CCR: buffering streaming chat turn` → `CCR: retrieval tool call on the direct chat path, resolving before replying` → `CCR: Handling 1 retrieval(s) in round 1`；store 增长到 entries 19 / retrievals 3。

## 方案 A：启用流式 chat 的服务端 CCR 代答（serverhome，2026-12-19 已落地）

Hermes 走流式 chat，代理代答 `headroom_retrieve` 需 `HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1`（默认 false，proxy.mdx）。步骤：

1. `~/workspace/headroom.docker/.env` 追加 `HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1`（改前 `cp -a .env .env.bak.<ts>`）。compose 的 `env_file: .env` 会传入容器，无需改 `environment:` 块。
2. `docker compose config | grep HEADROOM_CCR_BUFFERED` 应输出 `...: "1"`。
3. 只重建 proxy：`cd ~/workspace/headroom.docker && docker compose up -d --no-deps --force-recreate headroom`（`headroom-mcp` 不动）；`docker inspect headroom --format '{{range .Config.Env}}{{println .}}{{end}}' | grep CCR` 确认，等 `/headroom/health` ready。

验证要点：

- 容器日志启动行应有 `CCR (Compress-Cache-Retrieve): ENABLED (tool_injection, response_handling, context_tracking, proactive_expansion)`
- 必须用**会产出 CCR marker** 的内容：4000 行日志的 tool 消息走 `log` 压缩器（98%+ 压缩）或异构大文本；同构 1200 项 JSON 数组只会走 SmartCrusher 无损表格压缩（`smart_crusher:0.56`）不写 CCR；同内容第二轮会被路由成 `ratio_too_high` 不压缩（token 模式缓存），要用全新内容
- stream 请求（tools 含 `headroom_retrieve`）：`CCR: buffering streaming chat turn (stream:false upstream, resynthesized as chat.completion.chunk)` → 模型调用 retrieve 后 `CCR: retrieval tool call on the direct chat path...`
- minimax reasoning 很长，测试 `max_tokens` 给小了（<400）模型发不出 retrieve 调用或答案被 `finish:length` 截断；给 ≥1500 再判定
- `/v1/retrieve/stats` 的 `entry_count`/`total_retrievals` 应增长

## 方案 B：headroom 共享 nginx netns，让经 nginx 的 /v1/retrieve 过 loopback 守卫（2026-12-19 已落地）

原状：经 nginx 的 `/v1/retrieve` 永远 404（peer 是 docker 网关、Host 是域名）。做法：headroom 进入 nginx 的网络命名空间，nginx→127.0.0.1 变成真 loopback。

1. `~/workspace/headroom.docker/docker-compose.yml`：
   - headroom 服务：删 `networks: [nginxNet]` 和 `ports: ["${HOST_PORT:-3999}:8787"]`，改 `network_mode: "container:nginx"`（compose 不允许 network_mode 与 networks 并存）。
   - `headroom-mcp` 的 `--proxy-url`：`http://headroom:8787` → `http://nginx:8787`（headroom 并入 nginx netns 后自己的容器名/DNS 消失）。
2. nginx 3 个 location（`13-litellm-site.conf` 的 `/litellm/headroom/`、`/headroom/`，`11-tailscale-site.conf` 的 `/litellm/headroom/`）：`proxy_pass http://127.0.0.1:8787/;` + `proxy_set_header Host "127.0.0.1:8787";`。
   - **Host 必须显式改**：server 级 `include sites/header.conf` 设的是 `proxy_set_header Host $host;`（域名），loopback 守卫的 Host 检查会拒。location 里原本已有 `proxy_set_header Authorization`，所以本来就不继承 server 级 headers，无副作用。
   - **必须在 nginx 层屏蔽内部端点**：loopback 成真后，`/debug/*`、`/admin/*`、`/settings*`、`/transformations/*`、`/v1/telemetry*`、`/v1/toin*`、`/v1/feedback*`、`/cache*` 也会经 nginx 可访问（之前守卫挡着）。在 `13-litellm-site.conf` 和 `11-tailscale-site.conf` 的 server 块各加一条（放在 include header.conf 之后）：
     ```nginx
     location ~ ^/(?:litellm/)?headroom/(?:debug|admin|settings|transformations|v1/(?:telemetry|toin|feedback)|cache)(?:/|$) { return 404; }
     ```
     保留 `/v1/retrieve*`、`/stats`、`/health`、`/v1/*`。验证：经 nginx `/headroom/debug/tasks` → 404，`/headroom/v1/retrieve` 仍返回 `Entry not found (CCR TTL...)`。
3. 部署顺序（nginx 必须先活着）：`docker exec nginx nginx -t` → `docker exec nginx nginx -s reload`（优雅重载，容器不重启）→ `cd ~/workspace/headroom.docker && docker compose up -d --no-deps --force-recreate headroom headroom-mcp`。
   - 中间窗口：nginx 先指向 127.0.0.1:8787 而 headroom 未起时，`/headroom/...` 502 → `error_page` 兜底 `/litellm/hermes/`，Hermes 不中断（暂时不压缩）；headroom healthy（~15–30s）后恢复。
4. 验证：经 nginx `POST /headroom/v1/retrieve` 假 hash 应返回 **HTTP 404 `{"detail":"Entry not found (CCR TTL: 1800 seconds)"}`**（不再是守卫的 `{"detail":"Not Found"}`）；`/headroom/v1/retrieve/stats` 经 nginx 可读；`docker inspect headroom --format '{{.HostConfig.NetworkMode}}'` = `container:<nginx id>`；`docker port headroom` 空；旧 3999 直连不通；`docker inspect nginx --format '{{.State.StartedAt}}'` 不变；`docker exec headroom-mcp python3 -c "import urllib.request;print(urllib.request.urlopen('http://nginx:8787/health').status)"` = 200。

**headroom-mcp 同样并入 nginx netns（2026-12-19）**：
- compose 里 `headroom-mcp`：`network_mode: "container:nginx"`（删 `networks`），`--proxy-url http://127.0.0.1:8787`（否则 retrieve 调 proxy `/v1/retrieve` 被 loopback 守卫 404），`HEADROOM_MCP_ALLOWED_HOSTS: nginx:8788`（旧名 `headroom-mcp` 消失；其他 nginxNet 容器用 `nginx:8788` 访问，测试：`docker run --rm --network nginxNet --entrypoint python3 ghcr.io/headroomlabs-ai/headroom:0.46.0 -c ...initialize...` → 200）。
- 必须覆盖镜像自带 healthcheck（写死 `127.0.0.1:${HEADROOM_PORT:-8787}/readyz`，本服务听 8788，永远 unhealthy）：compose 里加 `healthcheck.test: ["CMD-SHELL", "python3 -c \"import socket; s=socket.create_connection(('127.0.0.1',8788),3); s.close()\""]`（start_period 15s），之后显示 healthy。
- 验证：容器内 `http://127.0.0.1:8787/v1/retrieve` 假 hash 返回 `Entry not found (CCR TTL: 1800 seconds)`；MCP initialize → tools/list = `headroom_compress/headroom_retrieve/headroom_stats` → tools/call retrieve 通；compress 得 hash 后 retrieve 返回 `source: local`。
- 生命周期同 headroom 代理：依赖 nginx 活着，nginx 重建后需连带 `--force-recreate headroom-mcp`。已在 LiteLLM 数据库注册为 MCP 服务 `headroom`（LiteLLM 的 MCP 注册表在 DB 不在 `config.yaml`，用 Admin API `/v1/mcp/server` 查）；Hermes 客户端统一写 `https://litellm.tail2e6efb.ts.net/hermes/headroom/mcp`。

**生命周期耦合（重要）**：nginx 不在 headroom compose 里（`~/workspace/dockers/nginx.docker/run.sh` 用 docker run 管理）。`run.sh` 是 `docker stop/rm -f nginx; docker run ...` 重建——nginx 不在时 `docker compose up headroom` 会报 network container not found；nginx 重建后 headroom 必须跟着 `--force-recreate`（顺序：nginx 先、headroom 后）。`reload.sh`（`docker exec nginx nginx -s reload`）不影响 headroom。
回滚：恢复 `~/workspace/dockers/nginx.docker/conf.d/*.conf.bak.<ts>` 和 `~/workspace/headroom.docker/docker-compose.yml.bak.<ts>`，reload nginx，再重建 headroom（恢复 3999 publish）。

## headroom-mcp 与 Hermes 插件（要不要用 MCP 取代插件）

`~/workspace/headroom.docker/docker-compose.yml` 里还有一个 `headroom-mcp` 服务：`entrypoint: [headroom]`，命令 `mcp serve --transport http --host 0.0.0.0 --port 8788 --path /mcp --proxy-url http://nginx:8787`，无 `ports`（只在 nginxNet 内部），`HEADROOM_MCP_ALLOWED_HOSTS: headroom-mcp:8788`。

它暴露的工具（`~/workspace/headroom/headroom/ccr/mcp_server.py`）：

- `headroom_compress`：按需压缩任意文本，返回压缩文本 + `hash` + token 统计；原内容存本地 store（约 1h）——不依赖 proxy。
- `headroom_retrieve`：按 `hash` 取回原文；先查本地 store，未命中再 `POST {proxy_url}/v1/retrieve`。**代码里的 schema 只有 `hash`**（mcp.mdx 文档写有 `query` 参数属文档漂移，0.46.0 不支持）。
- `headroom_stats`：会话统计，会 `GET {proxy_url}/stats`；`HEADROOM_MCP_STATS=off` 可隐藏。
- `headroom_read`：默认关，`HEADROOM_MCP_READ=on` 才出现（文件读缓存，读根目录受 `HEADROOM_MCP_READ_ROOTS` 限制）。

Harness 事实与坑：

- HTTP MCP 传输会校验 `Host` 头（`HEADROOM_MCP_ALLOWED_HOSTS` 逗号分隔，写客户端实际发送的 `name:port` 或 443/80 时的裸 `name`），改容器名/加 nginx 反代时要同步改，否则 421/403。
- 镜像自带 HEALTHCHECK 探测 `127.0.0.1:${HEADROOM_PORT:-8787}/readyz`，而 mcp 服务听 8788 → `headroom-mcp` 永远是 unhealthy，是镜像写死端口不是故障；启用它时在 compose 里覆盖 healthcheck。
- 它的 `--proxy-url` 若指向非 loopback（如 `http://nginx:8787`），`headroom_retrieve` 打到 `/v1/retrieve` 会因 loopback 守卫返回 404（跟插件同一个墙）。
- 当前状态：`headroom-mcp` 已并入 nginx netns，并在 LiteLLM 数据库注册为 MCP 服务 `headroom`（nginx 路由 `/headroom-mcp/` → 白名单 Host `nginx:8788`；MCP 是 Streamable HTTP，需 `proxy_buffering off` + 长 `proxy_read_timeout`）。Hermes 客户端在 `mcp_servers` 写 `https://litellm.tail2e6efb.ts.net/hermes/headroom/mcp`，同机不要再启用本地 `headroom_retrieve` 插件（同名工具不要并存，用户偏好只留一套）。

插件 vs MCP 对模型行为的影响（回答「要不要换」时用）：

- 模型眼里两者都是 `tools` 数组里的普通工具，无适配性差别；差别在宿主和链路。
- 插件只有 `headroom_retrieve`，描述里明确提 `<<ccr:abc123>>` / `[... hash=abc123]` 两种 marker；MCP 的 retrieve 描述只提 `[N items compressed... hash=abc123]` 和 `headroom_compress` 结果，模型看到 `<<ccr:...>>` 时主动性可能略低（宿主提示可补）。
- Hermes 给 MCP 工具加前缀 `mcp__<server>__<tool>`；MCP 的 compress 本地 store 与 `session_stats.jsonl` 在容器内且跨客户端共享，容器重建就丢（proxy 侧 CCR store 不受影响）。
- 链路：插件 = Hermes 进程直接 HTTPS 到 nginx；MCP = Hermes → LiteLLM MCP 网关 → mcp 容器 → proxy（多跳 + 会话）。只给 Hermes 用选插件更短；要给多应用统一用选 MCP。

## 压缩阈值与本地 AI 引擎（Kompress）

### 中等大小调试输出被「低收益压缩」→ 重跑

- 判定逻辑在 `~/workspace/headroom/headroom/transforms/content_router.py`：`bash_tool_names` 含 `terminal`/`bash`/`shell`/`execute_command` 等；长度小于 `HEADROOM_SHELL_RESULT_MIN_CHARS`（默认 **2000** 字符）的 shell 结果走 `shell_small_result_verbatim` 原样直通，超过才进压缩器，可能变成 `<<ccr:...>>` 标记。`HEADROOM_MIN_TOKENS`（当前 500）是通用最小块。
- 症状：2–4KB 的调试输出（stats JSON、列表、日志片段）被压成标记，平均只省 0.2–15%，但键名/结构丢失 → 模型只能重跑更小查询，每次重跑 = +1 次 API 调用（这是「回合变多」的主要来源）。
- 处置（serverhome 已设成 8000）：`~/workspace/headroom.docker/.env` 加 `HEADROOM_SHELL_RESULT_MIN_CHARS=8000`（改前 `cp -a .env .env.bak.<ts>`）→ `docker compose config | grep SHELL_RESULT` 应为 `"8000"` → `docker compose up -d --no-deps --force-recreate headroom`（只重建 proxy，`headroom-mcp` 不动）→ 等 `/headroom/health` ready → 容器 `docker inspect headroom --format '{{range .Config.Env}}{{println .}}{{end}}' | grep SHELL_RESULT` 确认。行为验证：造一段 ~3KB 的 terminal 输出（如 `python3 -c "for i in range(60): print('row', i, 'x'*40)"`），返回里没有 `<<ccr:...>>` 即生效。
- 代价：这类中小输出本来也只省几个百分点；>8KB 的大输出仍压缩，需要原文用 `headroom_retrieve`。
- 其它开关：`HEADROOM_PROTECT_TOOL_RESULTS`（按工具名豁免，逗号分隔）、`HEADROOM_COMPRESSORS`（限定压缩器）、`HEADROOM_COMPRESS_USER_MESSAGES`。
- 自己这边也要克制：在 python 里聚合、只 print 几个数字，长命令加 `cut -c1-160`，否则再高的阈值也挡不住 8KB 以上的自打印。

### 本地 AI 压缩引擎 Kompress（0.46.0 仍在）

- Kompress = ModernBERT/ONNX 文本压缩器（`chopratejas/kompress-v2-base`，int8 ONNX），是 ContentRouter 对散文/非结构化文本的 ML 兜底；结构化内容仍走 smart_crusher 等。
- 是否可用看日志：`docker logs headroom | grep -i kompress` 应出现 `Kompress ONNX loaded: ... backend=onnx` 和 `Kompress: warmed in the background in <n> ms`（启动 deferred，首次请求前后台加载；启动行有 `Kompress: DEFERRED (warming in the background after startup)`）。
- 可调：`HEADROOM_KOMPRESS_BACKEND`（`auto` 先 ONNX CPU 再退 PyTorch）、`HEADROOM_KOMPRESS_ENDPOINT` / `_TOKEN`（卸载到远端，设了就不再下载本地模型）、`HEADROOM_THINKING_COMPACT=1`（把模型每轮重发的 reasoning 用 Kompress 压）。
- 注意 `docs/content/docs/local-llm-prefill.mdx` 是「本地 LLM prefill 基准」文档，不是第二个引擎。

## 回捞率为 0（retrieval=0）的根因与修复（2026-12-20 实测）

**症状**：`/v1/retrieve/stats` 的 `store.entry_count` 持续增长（压缩在发生、marker 已发给模型），但 `total_retrievals` 长期为 0 → 模型没调 `headroom_retrieve`，把标记当成了截断，回头重跑命令（= 绕路，多耗回合）。

**两个根因**：
1. 代理注入工具但没给指令：`ccr_inject_tool` 默认 true（日志 `event=tool_injection_decision decision=inject_sticky_replay` 可见），把 `headroom_retrieve` 定义加到请求 tools 里；但 `ccr_inject_system_instructions` 默认 false。长上下文/弱模型光靠工具描述不会主动回捞。
2. Hermes WebUI 会话里本地插件 `headroom_retrieve` 不出现。两个可能机制（定位/修法见 `hermes-webui-maintenance`「WebUI 会话拿不到插件工具」节）：a) webui server 是长命进程，Hermes PluginManager 只在启动时 discover 一次，进程启动后才装的插件不在 `CLI_TOOLSETS` 里；b) runner 传 `toolsets: []` 时 gateway 把它当 explicit pick，插件 toolset 被丢掉。CLI 会话 `platform_toolsets.cli` 含 `headroom`，所以用 `hermes -z '...'` 对照可确认插件本身 OK。→ 修好前 WebUI 只能靠代理注入的 `headroom_retrieve`（服务端代答，Hermes 不会看到这次调用）。

**修复（2026-12-20 定稿）**：升级到含 #5347 的 main 镜像后，固定的 `CCR_TOOL_DESCRIPTION` 已能让模型自己回捞（无系统提示的 e2e PASS，见下）；因此 dr 决定**去掉** `~/.hermes/SOUL.md` 里的「压缩标记必须回捞」静态规则（2026-12-20 已删，备份 `~/.hermes/SOUL.md.bak.*`）。`HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1` 仍必需（stream 代答；否则日志报 `CCR: skipping retrieval-tool injection for OpenAI chat streaming; this path cannot intercept tool calls`）。历史做法（仅参考，勿再用）：在 SOUL/长期记忆里写静态规则；配合 `retrieve 404 才重跑` 这类说明。
> 工具输出里出现 `<<ccr:abc…>>` / `[N items compressed … hash=abc]` 标记 = Headroom 压缩标记，不是文件/截断 → 调 `headroom_retrieve(hash=…)`（或 `mcp__headroom__…retrieve`）取回原文，别重跑命令；retrieve 404（TTL/重启）才重跑。
配合原有 `HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1`（stream 代答必需；否则日志报 `CCR: skipping retrieval-tool injection for OpenAI chat streaming; this path cannot intercept tool calls`）。

**不要开** `HEADROOM_CCR_INJECT_SYSTEM_INSTRUCTIONS=1`：它把 `create_system_instructions()`（含随压缩新增而变化的 `Available hashes:` 列表）追加到第一条 system 消息末尾（`tool_injection.py::inject_into_system_message`），该分支无 prefix-freeze 护栏（openai.py ~4686），会打断整个 prompt 前缀缓存（本会话 cache_read 占 ~98%）；且其示例 marker `[N items… hash=abc]` 与实际 `<<ccr:hash,type,size>>` 不符。2026-12-20 在 serverhome `.env` 加过 1，已撤回（未重启）。

**验证**：`python3 scripts/headroom-ccr-e2e-test.py` —— 900 行日志 tool 消息（>8KB）+ `tools=[terminal]`，问最后一行。PASS = 回答含随机 marker + `tool_calls=None`（代理代答）+ `total_retrievals` +1 + 日志有 `CCR: retrieval tool call on the direct chat path` / `CCR: Handling 1 retrieval(s)`。

### 升级 headroom 镜像（ghcr `:main` → digest 钉住）

当前钉的是 `ghcr.io/headroomlabs-ai/headroom@sha256:613126d0a3ea46b90d8f85d945702417ed5ac5df62f0a2ef17d1a8315b2baf26`（main 构建，revision 3d871e2；旧 0.46.0 = af9f752）。`:main` 是滚动标签，不要长期拿 `:main`/`:latest` 跑生产——每次升级按下面走：

1. `docker -H unix:///run/docker-second.sock pull ghcr.io/headroomlabs-ai/headroom:main`
2. 读 digest / 构建时间 / revision：`docker -H unix:///run/docker-second.sock inspect <img> --format 'digest={{index .RepoDigests 0}} created={{.Created}} rev={{index .Config.Labels "org.opencontainers.image.revision"}}'`。判断是否含目标修复看 revision 和 `Created`，**不要信 `headroom.__version__`**（main 上可能还是旧号）。
3. 先在镜像里确认行为常量再切：`docker run --rm --entrypoint python3 <img> -c "from headroom.ccr.tool_injection import CCR_TOOL_DESCRIPTION; print(CCR_TOOL_DESCRIPTION[:160])"`
4. 备份 compose，把 `headroom` 与 `headroom-mcp` **两处** image 都改成 `<repo>@sha256:...`（digest 形式，防回退），`docker ... compose config >/dev/null` 校验
5. `docker -H unix:///run/docker-second.sock compose up -d --no-deps --force-recreate headroom headroom-mcp` —— `headroom-mcp` 与 proxy 共用镜像，要一起重建。这会打断在途回合、清空 `/stats` 计数（见「容器重建/重启会打断在途回合」）
6. 验证：等 `/headroom/health` 的 JSON 里 `"ready":true`；`docker ps` 两个容器 healthy；`docker exec headroom env` 里 `HEADROOM_CCR_BUFFERED_CHAT_STREAMING=1`、`HEADROOM_SHELL_RESULT_MIN_CHARS=8000` 仍在且没有 `INJECT_SYSTEM_INSTRUCTIONS`；`hermes mcp test headroom` → Connected 3 tools；跑 `scripts/headroom-ccr-e2e-test.py --system 'You are a coding agent.'` 应 PASS（无系统提示也能回捞）
7. 新版日志可能多出 `forwarded_headers_rejected` WARNING（对转发头更严），无害。回滚 = 还 `docker-compose.yml.bak.<ts>` 再同一条 recreate 命令。

### 社区结论（GitHub headroomlabs-ai/headroom，2026-12-20 查）


- **#5347（2026-12-18 合入 main，未进 v0.46.0）**：把 `headroom_retrieve` 的工具描述换成统一的 `CCR_TOOL_DESCRIPTION`——明说「marker 表示内容被删掉了、回答前先调工具别猜、这不是重跑也不是读文件、很便宜」。这就是本问题的官方修复；升级到含此 commit 的构建后，上面的 SOUL 提示可省。PR 还提到：把 `headroom_retrieve(hash=...)` 写进 marker 文本反而更差（gpt-5.4-mini 1/4 回捞），所以没改 marker 文案。
- **#5344 / #5345**：请求里没有可用的 retrieval 工具时不做压缩（不留死 marker）。
- **#5343（open）**：streaming chat / Responses / Gemini 路径上也服务端代答 `headroom_retrieve`。
- **#4918（issue，维护者长回复）**：`savings_percent` 是「全部转发输入」口径，长会话被 cached 前缀稀释（~1% 正常），要评判压缩看 `new_input_savings_percent`；`--mode token` 会重写历史破坏缓存，cache 模式才冻结旧轮；不想要 retrieve 往返可 `HEADROOM_LOSSLESS`（无 marker，停止在 byte-exact fold）。另有 retrieve 遥测恒 0、cache_bust 计数仅 Anthropic 等已知 bug。

## 统计读数（做测量/评估时用）

- `/headroom/stats` 的 `summary` 是**最近 150 请求的滑动窗口**（不是累计，容器重建会清零）。算「本次测试省了多少」：开测前和结束时各存一份完整 `/stats` JSON，用 `persistent_savings.lifetime.{requests,tokens_saved,total_input_tokens,compression_savings_usd}` 相减；`display_session` 60 分钟无活动会滞转。
- `requests.failed` 会把上游 4xx（验证探针的正常报错）也算进去，不等于是 headroom 故障；`toin.total_retrievals` 可能仍是 0 而 HTTP `/v1/retrieve` 已经能回捞。
- 长会话里输入大多命中 provider 前缀缓存（`cache_read` 可占 ~98%），content_router 把老消息标成 frozen / already_compressed，压缩率会从重工具轮次的 ~24% 降到 ~9%——预期行为，不是回归。
- `overhead` 平均 0.4–1.3s/请求，最大单次可到 ~25s；自定义模型名（`cheap`/`minimax`/`free`）查不到价（日志 `Failed to get pricing for model ...`），`compression_savings_usd` 只是 unpriced 估算，不能当账目。
- 事后取证：`docker inspect headroom --format '{{.State.StartedAt}}'` + `docker logs headroom --since <UTC>`；容器重建会清 json-file 日志。

## 工具输出被压成 `<<ccr:...>>` 时怎么读

被压的 tool 输出在对话里只剩一行 `<<ccr:hash,string,NKB>>`，模型看不到内容。**不要重跑命令，也不要写临时文件再 read 中转**（两者都比回捞贵），按顺序试：

1. 直接调 `headroom_retrieve(hash="<hash>")`：该工具由 Headroom 在请求期注入（`ccr_inject_tool` 默认 true，Phase 2 tool injection），WebUI 会话无需本地插件也有；另有 MCP 别名 `mcp__headroom__headroom_headroom_retrieve`（deferred，需 tool_search → tool_describe → tool_call）。成功与否看 `/headroom/stats` 的 `ccr_retrievals` 或 `/headroom/v1/retrieve/stats` 的 `total_retrievals` 是否 +1。
2. HTTP 兜底：`POST https://litellm.tail2e6efb.ts.net/headroom/v1/retrieve`，body `{"hash":"<hash>"}`（headroom 与 nginx 共享 netns 后可过 loopback 守卫，返回含原文的 JSON）。返回体本身也可能被压 → 用 `curl -o` 落盘再分块读。
3. 大输出改为「生成端落盘 + 分块读」：命令输出重定向到文件，再 `read_file` 每次 ≤ 40 行（整块读仍会被压）；先 `wc -c` 看大小。
4. 小 JSON/摘要一次输出尽量小（过几百字节后容易被压）。

marker 形状：实际是 `<<ccr:hash,type,size>>`，`ccr.mdx` 示例写的是 `[N items compressed to M. Retrieve more: hash=abc123]`，两者同义；不要因为对不上就当成截断。

## 容器重建/重启会打断在途回合

headroom 被重建（`docker compose up -d --force-recreate headroom` 等）后启动窗口内的请求会返回 **HTTP 200 但 0 字节流**，Hermes 记为 `EmptyStreamError`、重试 3 次后中止回合（需用户重发）。判定：`errors.log` 里 `EmptyStreamError ... bytes=0 chunks=0` 的时间点对上 `docker inspect headroom .State.StartedAt` + 启动 banner。避免在长任务中途重建；重建后启动日志会出现 `non-loopback bind with NO token — /v1/* is UNAUTHENTICATED`（靠 `HEADROOM_ALLOW_UNAUTHENTICATED_BIND=1` 认可，要收紧就设 `HEADROOM_PROXY_TOKEN`）。

**就绪探针不能只看 HTTP 200**：headroom 没起时，经 nginx 的 `/headroom/readyz` 会被 `error_page 502 503 504 = /litellm/hermes/` 兜底返回 200（假就绪）——据此判定就绪会让下一轮模型请求打到半启动代理 → 200 空流 → 回合中断。正确判据：响应 JSON 体含 `"service":"headroom-proxy"` 且 `"ready":true`（真实 ready 返回，可用 `docker exec headroom python3 -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8787/health').read()[:200])"`）。安全重启姿势：把「`docker restart headroom` → 轮询真正的 ready JSON（约 20–30s）→ 发一条小 chat 探针验证」放在**同一个 tool call 内**完成，使下一轮 LLM 请求只会在已就绪的代理之后发出。

**超长上下文也会让流式中断（与重启无关）**：上下文到 ~400k+ tokens / 600+ 消息时，流式请求可能 300s 无 chunk（`errors.log`: `Stream stale for 300s ... context=~411,497 tokens. Killing connection.`）→ `Connection reset by peer` → 重试 3 次后以通用 `An error occurred while processing your request. Please try again.` 失败（之后 gateway 可能被 systemd 重启）。遇此不要原地重试，改用 `/new` 或让会话变短再继续；这也是会话该收尾的信号。

## 配置热加载边界（0.46.x 实测）

改 headroom 配置（models.json / `HEADROOM_*` env / settings）**没有整体热加载**：
- 唯一热通道是 `POST /admin/runtime-env`（loopback + same-origin），只接受 `headroom/proxy/runtime_env.py` 白名单里的 10 个 knob（`HEADROOM_OUTPUT_SHAPER`、`HEADROOM_VERBOSITY_LEVEL`、`HEADROOM_OUTPUT_HOLDOUT`、`HEADROOM_INTERCEPT_READ_MIN_CHARS`、`HEADROOM_BUFFERED_UPSTREAM_STREAM` 等）；不含 model limits / pricing / settings。经 nginx 时该路径也被 `location ~ ^/.../headroom/(debug|admin|settings|...)` 屏蔽为 404，要改这些 knob 得在容器内打 127.0.0.1:8787。
- `POST /settings` 只写 settings.json 且返回 `needs_restart: true`；`settings_store` 仅在 CLI 启动时用 `os.environ.setdefault` 应用；`/settings/apply` 在 docker 部署无法自重启（容器内无 docker socket）。
- `models.json` 只在 `OpenAIProvider.__init__` → `_load_custom_model_config()`（`providers/openai.py`）读取；`ProxyProviderRuntime` 是 frozen dataclass（`providers/registry.py`）启动时构建一次；全包无文件 watcher / SIGHUP / reload 路由（FastAPI openapi 约 100 条路径里无 reload）。改完只能重启进程。
- headroom 自带 `plugins/headroom-skill/skills/headroom/SKILL.md`（Agent Skill，教 coding agent 用 `headroom-ai` 的 `compress()` 库，**不是**配置口）；`headroom mcp serve` 工具只有 compress/retrieve/stats(+read)，无管理工具。

## 模型元数据对齐 LiteLLM（models.json）

headroom 的 OpenAI provider 认不出 LiteLLM 的模型组别名（`cheap`/`subscripe`/`Gemini Fast` 等）→ 落到默认 128,000 tokens 并告警 `Unknown OpenAI model 'cheap': using default limit (128,000 tokens)`。

- 文件：`${HEADROOM_CONFIG_DIR}/models.json`；本部署 `HEADROOM_CONFIG_DIR=/tmp/headroom-home/.headroom/config` → host 路径 `serverhome:~/workspace/headroom.docker/.headroom/config/models.json`（legacy 位置 `~/.headroom/models.json` 也认）。
- schema（`providers/openai.py::_load_custom_model_config`）：`{"openai": {"context_limits": {"cheap": 1000000}, "pricing": {"cheap": [0.3, 1.2]}, "encodings": {}}}`；`pricing` 为 USD / 1M tokens `[input, output]`。也可用 `HEADROOM_MODEL_LIMITS` env（JSON 串或文件路径）覆盖。
- 生成：拉 LiteLLM `GET /model/info`，`mode=chat` 的每组取 `model_info.max_input_tokens`（缺失的按同上游补 1,000,000）；有 `input_cost_per_token`/`output_cost_per_token` 的乘 1e6 写 pricing。`cheap`/`free` 在 LiteLLM 本无单价（订阅/免费），留空即可（`Failed to get pricing` 警告不代表失败）。
- 解析顺序（`get_context_limit`）：显式 `_context_limits`（models.json）→ 容器内 `litellm.get_model_info(model)`（静态 cost map，认不出别名）→ 内置表/模式 → 默认 128k。**别名必须写进 models.json**；headroom 的 `GET /v1/models` 只是透传 LiteLLM 列表（带 max_input_tokens），不参与 limit 解析。
- 改完必重启（见上节），验证：`docker exec headroom python3 -c "from headroom.providers.openai import OpenAIProvider; p=OpenAIProvider(); print(p._context_limits.get('cheap'), p._pricing.get('Gemini Fast'))"`。

## 统计与效能核对（回答「Headroom 有没有浪费 token / 多耗回合」）

字段含义、按会话归因的 recipe 与示例命令见 `references/stats-and-effectiveness.md`。要点：

- 取数（经 nginx，方案 B 后 `/stats` 可读，不需要进容器）：
  - `curl -s -o hr-stats.json https://litellm.tail2e6efb.ts.net/headroom/stats`（写到 $HOME 下的临时目录，不要写 /tmp）：`summary.compression`（`requests_compressed` / `avg_compression_pct` / `best_compression_pct` / `total_tokens_removed` / `total_tokens_before`）、`agent_usage.totals`、`requests`（`failed` / `rate_limited` / `by_model`）、`overhead.average_ms`、`ttfb.average_ms`、`prefix_cache`、`savings_history`（`[时间戳, 累计节省]`）、`recent_requests`（逐请求 `input_tokens_original` / `input_tokens_optimized` / `savings_percent` / `optimization_latency_ms` / `transforms_applied`）、`waste_signals`。
  - `.../headroom/v1/retrieve/stats`：`store`（`entry_count` / `total_retrievals` / `bytes_used`）、`recent_retrievals`（hash 列表）。
- **统计自容器启动起累计**（`docker inspect headroom --format '{{.State.StartedAt}}'`），会混入别的模型/别的客户端流量。归因到某个会话：用 `savings_history` 按会话时间窗切片取差值，再和 `~/.hermes/state.db` 的 `sessions` 行对账（`api_call_count` / `tool_call_count` / `message_count` / `input_tokens` / `output_tokens` / `cache_read_tokens` / `reasoning_tokens`；排序用 `last_activity_at`，该表没有 `updated_at` 列）。
- 判定口径：`recent_requests` 中 `input_tokens_optimized > input_tokens_original` 出现即真浪费；`requests.failed` / `rate_limited`、`prefix_cache.bust_count` 说明压缩打坏前缀缓存。`overhead.average_ms` 是代理自身开销，`ttfb.average_ms` 因缓冲流式代答会偏大但不增加 token。`cost` 显示 0.0 通常是该模型（如 `cheap`）没配 pricing，不是零成本。
- 回合数：服务端 CCR 代答（方案 A）在客户端不产生 `headroom_retrieve` 工具调用，不占额外回合；state.db 里数 `tool_calls` 即可印证。
- 跨会话持续观察（「继续观察 headroom」类任务）：用 `scripts/headroom-usage-snapshot.py --session <id> --markers N --reruns N --note ...` 每次追加一行 JSON 到 ledger（默认 `~/.hermes/cache/scratch/headroom-ledger.jsonl`），记录 requests / tokens_saved / retrieve 计数 / overhead 与本次目击的标记数、重跑数，便于按时间对比。
- **不要为了看统计把大 JSON / 长日志直接 print 到 terminal**：大工具输出会被压成 `<<ccr:...>>` 标记，模型读不到键名只能重跑更小的查询，每次重跑就是多 1 次 API 调用——这是「回合变多」的主要来源。先在 python 里聚合，只 print 几个数字；真需要原文时调 `headroom_retrieve`（插件或 MCP），并给输出加 `cut -c1-160` 之类的截断。

## 排查顺序

1. 看是否 200：health / models / chat 三步，确认 nginx 与上游链路通。
2. 单个端点 404：经 nginx 打 `/headroom/v1/retrieve`——真 handler 返回 `Entry not found (CCR TTL...)`，loopback 守卫返回 `Not Found`。宿主机已无 3999 端口；要直连探测用 `docker exec headroom python3 -c '...urllib...127.0.0.1:8787...'`（与 nginx 共享 netns，打的就是该 netns loopback）。
3. 插件不生效：确认 `hermes plugins list` 为 enabled、`toolsets` 含 `headroom`，并注意工具只在下一个会话生效（当前会话看不到属正常）；**注意 WebUI 会话即便配置都对也可能看不到插件工具**（长命 webui 进程的 plugin manager 快照过期，或 runner 传 `toolsets: []` 被当 explicit pick；定位与修法见 `hermes-webui-maintenance`，另见「回捞率为 0」节；用 `hermes -z '...'` 一次性 CLI 会话对照即可确认插件本身 OK）；再查上面 `/v1/retrieve/stats` 的 store 是否非 0——store 全 0 时插件和代理侧拦截都无可回捞。
4. WebUI 里 headroom 模型列表不全（只显示 config 手写的 minimax）是 WebUI 选择器行为，不是 headroom 问题——按 `hermes-webui-maintenance` 的「模型选择器列表不全」一节给该 custom provider 加 `models_discovered: true` 再 `/api/models/refresh`。
