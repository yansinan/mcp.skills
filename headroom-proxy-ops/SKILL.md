---
name: headroom-proxy-ops
description: "Use when operating or verifying the Headroom proxy."
version: 1.0.0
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

## 部署拓扑（serverhome，只读）

| 项 | 值 |
|---|---|
| 官方源码 | `~/workspace/headroom`（插件在 `plugins/hermes/headroom_retrieve/`，文档 `docs/content/docs/hermes.mdx`、`ccr.mdx`） |
| 部署目录 | `~/workspace/headroom.docker`（docker compose + `.env`） |
| 容器 | `headroom`，`ghcr.io/headroomlabs-ai/headroom:<ver>`，**`network_mode: container:nginx`（共享 nginx netns，监听 netns 内 8787；不再 publish 3999）** |
| nginx | 容器 `nginx`（`nginxNet` 172.20.0.7），配置在 `~/workspace/dockers/nginx.docker/conf.d/`（bind mount）；`docker exec nginx nginx -s reload` 优雅重载 |
| 上游 LLM | `OPENAI_TARGET_API_URL=https://litellm.tail2e6efb.ts.net/hermes` |
| 客户端 base_url | Hermes provider `custom:headroom` → `https://litellm.tail2e6efb.ts.net/headroom/v1`（api_key 留空，鉴权由 nginx 注入） |

要点：

- nginx 同时暴露 `location /headroom/` 和 `/litellm/headroom/`（`13-litellm-site.conf` 两处 + `11-tailscale-site.conf` 一处），均 `proxy_pass http://127.0.0.1:8787/` + `proxy_set_header Host "127.0.0.1:8787"`（见「方案 B」），先清空再注入 LiteLLM Bearer；`proxy_intercept_errors on` + `error_page 502 503 504 = /litellm/hermes/` 做 5xx 兜底直通 LiteLLM。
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
- 影响与真实状态：远程（经 nginx）的 Hermes 插件 HTTP 回捞永远 404，插件装了也只是「备而不可用」。唯一替代是代理侧 CCR 服务端拦截（OpenAI/Anthropic 路径：响应里**只有** `headroom_retrieve` 调用时由代理查 CCR 存储续写；混合响应仍下发客户端 → 插件执行 → 404），但该路径成立还缺两个前提：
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
- 生命周期同 headroom 代理：依赖 nginx 活着，nginx 重建后需连带 `--force-recreate headroom-mcp`。目前未在 LiteLLM 注册（`~/workspace/liteLLM.docker/config.yaml` 无 headroom 条目）。另：nginx 里没有也无需要 `/headroom-mcp/` 路由（未注册前无人消费）。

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
- 当前状态：`headroom-mcp` **未注册进 LiteLLM**、nginx 里也没有它的路由，是个没人用的容器。按「所有应用端 MCP 从 LiteLLM 获取」的约定要启用它：① headroom-mcp 并入 nginx netns（`network_mode: container:nginx`，`--proxy-url http://127.0.0.1:8787`，`ALLOWED_HOSTS` 改成转发时的 Host）② nginx 加一条 headroom-mcp 路由（MCP 是 Streamable HTTP，需 `proxy_buffering off` + 长 `proxy_read_timeout`，Host 显式设为白名单值）③ 在运行中 LiteLLM（helix 上的容器，挂载 helix 的 `~/workspace/liteLLM.docker/config.yaml`）的 `mcp_servers:` 注册 ④ Hermes `mcp_servers` 指到 `https://litellm.tail2e6efb.ts.net/hermes/<name>/mcp` 并禁用/移除本地 `headroom_retrieve` 插件（同名工具不要并存，用户偏好只留一套）。

插件 vs MCP 对模型行为的影响（回答「要不要换」时用）：

- 模型眼里两者都是 `tools` 数组里的普通工具，无适配性差别；差别在宿主和链路。
- 插件只有 `headroom_retrieve`，描述里明确提 `<<ccr:abc123>>` / `[... hash=abc123]` 两种 marker；MCP 的 retrieve 描述只提 `[N items compressed... hash=abc123]` 和 `headroom_compress` 结果，模型看到 `<<ccr:...>>` 时主动性可能略低（宿主提示可补）。
- Hermes 给 MCP 工具加前缀 `mcp__<server>__<tool>`；MCP 的 compress 本地 store 与 `session_stats.jsonl` 在容器内且跨客户端共享，容器重建就丢（proxy 侧 CCR store 不受影响）。
- 链路：插件 = Hermes 进程直接 HTTPS 到 nginx；MCP = Hermes → LiteLLM MCP 网关 → mcp 容器 → proxy（多跳 + 会话）。只给 Hermes 用选插件更短；要给多应用统一用选 MCP。

## 排查顺序

1. 看是否 200：health / models / chat 三步，确认 nginx 与上游链路通。
2. 单个端点 404：经 nginx 打 `/headroom/v1/retrieve`——真 handler 返回 `Entry not found (CCR TTL...)`，loopback 守卫返回 `Not Found`。宿主机已无 3999 端口；要直连探测用 `docker exec headroom python3 -c '...urllib...127.0.0.1:8787...'`（与 nginx 共享 netns，打的就是该 netns loopback）。
3. 插件不生效：确认 `hermes plugins list` 为 enabled、`toolsets` 含 `headroom`，并注意工具只在下一个会话生效（当前会话看不到属正常）；再查上面 `/v1/retrieve/stats` 的 store 是否非 0——store 全 0 时插件和代理侧拦截都无可回捞。
4. WebUI 里 headroom 模型列表不全（只显示 config 手写的 minimax）是 WebUI 选择器行为，不是 headroom 问题——按 `hermes-webui-maintenance` 的「模型选择器列表不全」一节给该 custom provider 加 `models_discovered: true` 再 `/api/models/refresh`。
