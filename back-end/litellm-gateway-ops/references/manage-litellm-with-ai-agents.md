# 用 AI agent 管理 LiteLLM：官方提供的三样东西 + LiteAdmin MCP 落地

回答「LiteLLM 有没有官方 agent/技能来操作 MCP 或管理网关」，以及要部署/排障 LiteAdmin MCP 时用。

## 1. litellm-skills（Agent Skills 集合，含 MCP 服务器增删改）

- 仓库 `BerriAI/litellm-skills`，24 个目录：`add-mcp` `update-mcp` `delete-mcp`、`add-key` `update-key` `delete-key`、`add-model` `update-model` `delete-model`、`add-team` `update-team` `delete-team`、`add-user` `update-user` `delete-user`、`add-org` `update-org` `delete-org`、`add-agent` `update-agent` `delete-agent`、`view-usage`、`upgrade-risk`，加 `install.sh`。
- 每个是一份 SKILL.md（Agent Skills 标准），**本质就是 curl 管理 API**：读 `LITELLM_BASE_URL` + `LITELLM_API_KEY`（proxy admin key）。
  - `add-mcp`：`POST $BASE/v1/mcp/server`，body `{server_name, url, transport(sse|http|stdio), description?, auth_type?, credentials?}`，返回 `server_id`。
  - 列表 `GET $BASE/v1/mcp/server`；删除 `DELETE $BASE/v1/mcp/server/<server_id>`。
- 安装：跑仓库自带的 `install.sh`（装到 `~/.claude/skills`）；也可以按需把某一份抄成 Hermes 技能。
- 因为这些调用就是 `/v1/mcp/server`，经 nginx 的 `https://litellm.tail2e6efb.ts.net/hermes` 直接可用（见 mcp-client-alignment.md）。
- 取内容不用 clone：`curl -s https://api.github.com/repos/BerriAI/litellm-skills/contents/<skill>/SKILL.md` 读 `content` 的 base64。
- 与 LiteAdmin MCP 的关系：**内容重叠**（key/model/team/user/org/agent）但形态不同——skills 是文本+curl，LiteAdmin MCP 是真正可调用的工具。已挂 LiteAdmin MCP 后可不必再装官方 skills；`litellm-gateway-ops` 比官方 skill 更细（含实测坑）。

## 2. LiteAdmin MCP（BerriAI/liteadmin-mcp）——本网关已部署为 MCP 服务 `liteadmin`

- 仓库 `BerriAI/liteadmin-mcp`；文档 https://docs.litellm.ai/docs/proxy/liteadmin_mcp 。
- **main 的 `src/litellm_admin_mcp/operations.json` = 120 个 op**：其中 23 个 MCP 服务器操作（`list_mcp_servers` / `get_mcp_server` / `create_mcp_server` / `update_mcp_server` / `delete_mcp_server` / `get_mcp_server_health` / `list_mcp_tools` / `pin_mcp_server_tools` / access groups / toolsets…）、32 个 Skills Hub 操作（`list_skills` / `get_skill_content` / `download_skill_archive` / `upload_skill` / `import_skill` / `publish_skill`…）、其余 keys/models/teams/budgets/reporting。**旧说法「只有 65 个 op、没有 MCP CRUD」是 LiteLLM v1.115.0-rc.2 镜像里 pin 的旧 commit（fcd6f9c）**。
- 客户端侧跑：`uvx --isolated --refresh-package litellm-admin-mcp --from git+https://github.com/BerriAI/litellm-admin-mcp.git@main litellm-admin-mcp`（stdio），或自托管 streamable-http（`--transport streamable-http --host 0.0.0.0 --port <PORT>`）。
- env：`LITELLM_BASE_URL`、`LITELLM_API_KEY`（stdio 用，要 proxy_admin 角色的 personal virtual key，不用 master key）、`LITELLM_MCP_PUBLIC_URL`（HTTP 用）、限制 `LITELLM_ADMIN_READ_ONLY=true` / `LITELLM_ADMIN_TOOLS=list_keys,list_teams`。
- 企业版可把 `/admin/mcp` 托管在 LiteLLM 进程内（`LITELLM_ENABLE_ADMIN_MCP=true` + license）；另有 LiteAdmin Slack app。

### 2a. HTTP 托管部署（本网关落地做法）

1. **HTTP 模式禁止在容器设 `LITELLM_API_KEY`**：`create_http_app()` 里 `if gateway.config.api_key: raise ValueError("Do not set LITELLM_API_KEY on an HTTP server; each client must send its own bearer credential")`。（实测：带该 env 启动容器直接 `LiteLLM Admin MCP could not start (ValueError)` 退出。）**免 key 的落地做法**：nginx 的 `/liteadmin-mcp/` location 注入 `proxy_set_header Authorization "Bearer <admin key>"`（客户端不用带 key）；LiteLLM MCP 行用 `auth_type: none`。若不走 nginx 注入，才用 `auth_type: bearer_token` + `credentials: {"auth_value": …}`（dict，非字符串）。凭据改由「调用方」带：注册 LiteLLM MCP 行时写 `auth_type: "bearer_token"` + `credentials: {"auth_value": "<admin key>"}`（`MCPCredentials` 是 dict，字符串会 422 `credentials Input should be a valid dictionary`）。
2. **admin 身份怎么建**：`POST /key/generate` 的 `GenerateKeyRequest` **没有 `user_role` 字段**（56 个字段里没有）→ 先 `POST /user/new {"user_id": "<name>", "user_role": "proxy_admin", ...}`，再 `POST /key/generate {"key_alias": "<alias>", "user_id": "<name>", "models": ["*"]}`。验收：`GET /user/info?admin_mcp=true` 必须 200 且 `user_info.user_role == "proxy_admin"`、`admin_mcp_permissions.tools` 非空；只带 key 不带 user 的 key 会 `/key/list` 403。
3. **容器**：在 serverhome、`docker -H unix:///run/docker-second.sock`；`network_mode: "container:nginx"`（与 nginx/headroom 同 netns，nginx 已占 8080/8081 → 本服务改用 **8789**）；`command: ["litellm-admin-mcp","--transport","streamable-http","--host","0.0.0.0","--port","8789"]`；`LITELLM_BASE_URL=https://litellm.tail2e6efb.ts.net`；`LITELLM_MCP_PUBLIC_URL` 设**不带 path** 的 `https://litellm.tail2e6efb.ts.net` —— 带 `/<prefix>` 会让 `allowed_hosts` 变成 `host/prefix`，真实 Host 头（`host`）不匹配被 421；healthcheck 用 python socket 连 `127.0.0.1:8789`。
4. **nginx**（`13-litellm-site.conf`）：`location /liteadmin-mcp/ { proxy_pass http://127.0.0.1:8789/; proxy_http_version 1.1; proxy_set_header Connection ""; proxy_set_header Host $host; proxy_buffering off; proxy_request_buffering off; proxy_read_timeout 3600s; proxy_send_timeout 3600s; }` → `nginx -t` → `nginx -s reload`。
5. **DB 注册**：`POST /v1/mcp/server` body `{"server_name":"liteadmin","alias":"liteadmin","url":"https://litellm.tail2e6efb.ts.net/liteadmin-mcp/mcp","transport":"http","auth_type":"none","allow_all_keys":true}`（key 已在 nginx 注入；改字段用 `PUT /v1/mcp/server` 且必带 `server_id`）。验证：无 Authorization 直打 `/liteadmin-mcp/mcp` initialize→200；经 LiteLLM `/hermes/liteadmin/mcp` tools/list→119。
6. **Hermes 三台** `mcp_servers.liteadmin.url = https://litellm.tail2e6efb.ts.net/hermes/liteadmin/mcp`、`timeout: 60`；改完重启 gateway（见 2d）。

### 2b. 权限过滤：为什么只看到 65 个（而不是 120）

- 网关 `GET /user/info?admin_mcp=true` 的 `admin_mcp_permissions.tools` 由**网关进程里装的 `litellm_admin_mcp.catalog.OPERATIONS`**（`litellm/proxy/admin_mcp.py: get_admin_mcp_permissions`）与当前 FastAPI 路由 `(method, path)` 求交集算出；connector 的 `tools()` 只展示 `authorization.tools` 里的 name。
- 所以：connector 是 main（120 op）而网关镜像是 v1.115.0-rc.2（pin admin-mcp commit fcd6f9c，65 op，无 mcp/skills）→ 只会拿到 65。LiteLLM main 已把该包 pin 到 569b4a8（120 op），**尚未入任何发布 tag**（含 v1.116.0-dev.1）。
- 升级两条路：等官方新 tag；或做 **overlay 镜像**：`FROM docker.litellm.ai/berriai/litellm:v1.115.0-rc.2` → `USER root` → COPY tarball → 解包，`rm -rf`/`cp -r` 替换 `/app/.venv/lib/python3.13/site-packages/litellm_admin_mcp` → `chown -R 65532:65532` → `USER 65532`。**镜像里没有 pip/uv，且默认用户 65532 不是 root**（不加 USER root 会 Permission denied）。
- 换了 catalog 还不够：`mcp_management` 和 `skill_hub` 是 **lazy features**（`litellm/proxy/_lazy_features.py`），rc.2 的 `get_admin_mcp_permissions` 是同步的、不会触发加载 → 权限表仍 65。设 **`LITELLM_DISABLE_LAZY_ROUTES=true`**（代码里 `lazy_routes_disabled()`）让所有 feature 路由在启动时注册 → 65→117。LiteLLM main 的 `get_admin_mcp_permissions` 已改成 async + `await load_lazy_features(app, {"mcp_management","skill_hub"})`，届时可以去掉这个 env。
- connector 还会用网关 `/openapi.json` 生成每个工具的 schema（`_load_tools` 缓存 300s）；若 openapi 尚未含 `/v1/mcp/server`、`/skill-hub/skills`，工具同样不出现 → 改完网关后**重启 connector**（`docker compose restart`）刷新缓存再验。
- 验收数字：`admin_mcp_permissions.tools` = **117**（120 − `get/set/delete_skill_refresh_schedule` 3 个此版本无对应路由）；经 LiteLLM 的 `/hermes/liteadmin/mcp` tools/list = **119**（117 + `describe_admin_tool` + `read_admin_result`）。
- **两台 litellm 都要改**：nginx `litellm_pool` 主 = helix `100.66.66.102:4000`，备 = serverhome `litellm:4000`。debug 时分别打 `http://127.0.0.1:4000/user/info?admin_mcp=true` 和 `https://litellm.tail2e6efb.ts.net/user/info?admin_mcp=true` —— 两者返回不同数字就是没改到接流量的那台。
- 改 litellm 镜像/env 时一台一台来并盯 `docker inspect <c> --format '{{.State.Health.Status}}'`：曾在 helix（主）改完启动 3 分钟后卡死（health fails 101、CPU 0%、日志无错误），回滚 `docker-compose.yml.bak.<ts>` + `docker compose up -d litellm` 再来一次后稳定；卡死期间 nginx 自动 failover 到 serverhome 备节点继续服务。

### 2c. 验证（经 LiteLLM 路由，别只测 connector 直连）

```
POST https://litellm.tail2e6efb.ts.net/hermes/liteadmin/mcp
  1) initialize → 读响应头 mcp-session-id
  2) notifications/initialized（带 Mcp-Session-Id，返回 202）
  3) tools/list（带 Mcp-Session-Id）→ SSE `data:` 行解析；应 119 个，含 liteadmin-create_mcp_server 等
  4) tools/call liteadmin-list_mcp_servers → 返回分页 JSON（format litellm-admin-page-v1）
```

不先 initialize 直接 tools/list 会拿到空 body；不带 session id 的会话在 LiteLLM 侧会被 strip 后按新会话处理。

### 2d. 改完 LiteLLM 后 Hermes 侧 MCP 的恢复

- Hermes gateway 只在启动时注册 MCP（日志 `MCP: registered N tool(s) from M server(s)`）。
- LiteLLM 重启窗口里 gateway 的连接会 `CancelledError` / `TimeoutError`，连续 5 次后 **park**（`failed after 5 reconnection attempts, parking; self-probe after 300s, backing off to 1h`），不会自动很快补齐 → **重启 hermes-gateway**（远端 `systemctl --user restart hermes-gateway`；x1 本机是当前会话所在 gateway，用 `systemd-run --user --on-active=180s --unit=hermes-mcp-reloadN --collect /bin/systemctl --user restart hermes-gateway` 延迟重启，先让回复发完）。
- 验收：helix 11 个 server / 301 工具（178+123）；serverhome 5 个 / 252；x1tablet 11 个 / 301。

## 3. docs MCP（只读文档）

- `https://docs.litellm.ai/mcp`，只读、无需 key；可搜文档、查 API endpoint、查模型价格/上下文/`model:` 字符串。任何 MCP 客户端可直接加。

## 4. LiteLLM Skills Hub（技能分发，别和上面两个混）

- v1.110.0+ 自带 Skills Hub：`/skill-hub/skills`（list）、`/{name}/content`、`/{name}/archive`、`import`（从 GitHub / skills.sh 导入一个目录，或上传 ZIP），带版本/审批/发布/私有授权。
- 本网关 v1.115.0-rc.2 已可用（`GET https://litellm.tail2e6efb.ts.net/hermes/skill-hub/skills` 200），当时库内只有 1 条旧条目。
- 建议用法：Hermes 仍用 `local_share` 共享技能库（三机同步 + mcpChores），Skills Hub 只作为给非 Hermes agent 的单向镜像；不要两头各维护一份。LiteAdmin MCP 的 29 个 skill 工具（list_skills / get_skill_content / download_skill_archive / upload_skill…）让任何 agent 都能读/管它。
