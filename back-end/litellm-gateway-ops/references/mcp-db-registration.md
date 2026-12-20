# 用 DB 注册/管理 LiteLLM MCP（不走 config.yaml）与其他 DB 设置

LiteLLM 的 MCP 服务器有两套注册路径，互不相通：

| 路径 | 存哪 | 生效方式 | 备注 |
|---|---|---|---|
| `config.yaml` 的 `mcp_servers:` | 文件 | 改了要 `docker restart`/`--force-recreate` | 静态、git 可追踪；`allow_all_keys` 写在每个 server 下 |
| **DB** `LiteLLM_MCPServerTable` | 共享的 Postgres（serverhome `litellm_db`，库 `llmproxy`） | 管理 API 写入即热生效，**不用重启、不改 config、不用 git** | UI 的 MCP Servers 页面就是这个；`GET /v1/mcp/server` 返回里 `is_config: false` 即 DB 行 |

**判断一个 MCP 是哪种**：`GET /v1/mcp/server` 回显里 `is_config` 为 `true` 是 config 段；`false` 且 `server_id` 是 UUID 是 DB 行。**要改 DB 行就去改 DB/API，别去改 config.yaml**（改了也不生效、还会两边打架）。

## 管理 API（v1.115.0-rc.2 实测）

基址：LiteLLM 容器内的 `http://127.0.0.1:4000`。认证：`Authorization: Bearer <LITELLM_MASTER_KEY>`（key 在 litellm 容器 env 里，脚本用 `os.environ["LITELLM_MASTER_KEY"]` 读，**不要打印**）。
> **nginx 收口的真实范围**（`conf.d/sites/litellm-guard.conf`，11/13 server 块 include）：只拦 `^/(?:litellm/)?(?:hermes|dsh|temp|copilot|embedding|honcho|headroom)/(keys?|users?|teams?|…|models?|config|audit|spends?)(/|$|_)` → `/hermes/key/list`、`/hermes/model/info`、`/hermes/config/yaml` 是 403。**`/v1/mcp/server*` 不在拦截范围**：经 nginx `GET /hermes/v1/mcp/server` 是 200（不带 Authorization 也 200，nginx 注入渠道 key），所以读 MCP 清单不必进容器。代价是写方法也放行：空 body `POST /hermes/v1/mcp/server` 会真的 201 建一条 `server_name=null` 的垃圾行（`LiteLLM_MCPServerTable`），必须 `DELETE /v1/mcp/server/<id>` 清掉——**别用 POST 空 body 探测权限**；真正的管理写操作仍走容器 `127.0.0.1:4000`。

| 方法/路径 | 作用 |
|---|---|
| `GET /v1/mcp/server` | 列全部（DB + config）MCP 条目 |
| `POST /v1/mcp/server` | 新建（体 = `AdminNewMCPServerRequest`），成功返回 201/202 |
| `PUT /v1/mcp/server` | 更新（**必须带 `server_id`**；实测返回 **202**，响应 `is_config: false`） |
| `DELETE /v1/mcp/server/{server_id}` | 删除 |
| `GET /v1/mcp/server/health` | 逐 `server_id` 的真实健康检查（会实连上游）→ `[{"server_id": "...", "status": "healthy"}, ...]` |
| `POST /mcp-rest/test/connection` | 单独试连某个 server 配置（不写库） |
| `POST /mcp-rest/tools/list` / `/mcp-rest/tools/call` | 调试工具列表/调用 |
| `/v1/mcp/server/register`、`/v1/mcp/server/import` | 批量导入/一键注册 |
| `GET /v1/mcp/access_groups`、`POST/PUT /v1/mcp/toolset` | 访问组 / toolset |

**数据库**：serverhome `docker exec litellm_db psql -U $POSTGRES_USER -d $POSTGRES_DB`（库名 `llmproxy`，表 `"LiteLLM_MCPServerTable"`）。helix 的 litellm 通过 `litellm-dbtunnel`（ssh 隧道）连同一个库 —— 所以**在哪一台改 DB 都行，两台 litellm 同时生效**。注意 serverhome 有两个 docker daemon，litellm/litellm_db 在 `unix:///run/docker-second.sock`（用 `~/.local/bin/docker` 或显式 `docker -H`）。

## 更新 payload（把 headroom 从 docker DNS 名改成 https 路由的真实例子）

```json
{
  "server_id": "cc31be67-09ae-46ae-a8b4-b9fd5ab2602a",
  "server_name": "headroom",
  "description": "Headroom 上下文压缩层 MCP: compress / retrieve (CCR 原文) / stats",
  "transport": "http",
  "auth_type": "none",
  "url": "https://litellm.tail2e6efb.ts.net/headroom-mcp/mcp",
  "allow_all_keys": true,
  "available_on_public_internet": true,
  "allowed_tools": [],
  "mcp_access_groups": []
}
```

`transport` 枚举 `sse|http|stdio`；`auth_type` 枚举 `none|api_key|bearer_token|basic|authorization|oauth2|...`。远端 HTTP MCP 用 `transport: http` + 完整 `/mcp` 结尾的 url。

## 必须处理的坑

1. **`allow_all_keys` 决定虚拟 key 能不能调。** 新/旧 DB 行常见 `false` + `mcp_access_groups: {}` → Hermes 自己的 key（`hermes`）调 LiteLLM 的 MCP 路径会 **403 `The key is not allowed to access the requested MCP servers`**。要把 Hermes/DSH 等应用端的 key 都放行，设 `allow_all_keys: true`（与 config 段的三个搜索 MCP、以及本库 `github`/`miot` 一致）。只给单个 key 授权则走 key 的 `object_permission.mcp_servers`（或 `mcp_access_groups`）。
2. **URL 必须对「真正接流量的那个 LiteLLM」可达，且因为 DB 行全局共享、必须对两台都可达。** 当前 nginx `/hermes/` → `litellm_pool`：`100.66.66.102:4000`（helix，主）+ `litellm:4000`（serverhome 容器，备）。DB 行里的 url 是给 LiteLLM 服务器自己去连的 → 如果 MCP 服务像 `headroom-mcp` 那样被并进了 serverhome 的 nginx netns（端口 8788 只在 nginx netns 里，没有 publish 到宿主机、也没有 docker DNS 名），helix 的 litellm 根本解析不到 `headroom-mcp`，必须经 nginx https 路由：
   - 在 `13-litellm-site.conf`（vhost `litellm.tail2e6efb.ts.net`）加：
     ```nginx
     location /headroom-mcp/ {
       proxy_pass http://127.0.0.1:8788/;
       proxy_http_version 1.1;
       proxy_set_header Connection "";
       proxy_set_header Host "nginx:8788";   # 必须命中 MCP 的 allowed hosts
       proxy_buffering off;
       proxy_request_buffering off;
       proxy_read_timeout 3600s;
       proxy_send_timeout 3600s;
     }
     ```
     （Streamable HTTP 必须 `proxy_buffering off` + 长超时；`Host` 值必须在上游 `HEADROOM_MCP_ALLOWED_HOSTS` 里，headroom-mcp 当前是 `nginx:8788`。）
   - DB 行的 `url` 写成 `https://litellm.tail2e6efb.ts.net/headroom-mcp/mcp`。
   - 两台 litellm 容器都能访问 `https://litellm.tail2e6efb.ts.net/...`（ts.net 证书被容器信任；实测 `/headroom/health` 200）。
   - 这种「让 LiteLLM 能连到 MCP 上游」的 https 路由不是客户端直连路由——站规仍然成立：**客户端只连 `https://litellm.tail2e6efb.ts.net/hermes/<server_name>/mcp`**。
3. **`server_name` 不能含 `-`（SEP-986）**：带连字符整个 proxy 起不来。用下划线。`headroom` 没问题。
4. **工具名会被 LiteLLM 加前缀**：客户端在 LiteLLM 网关看到的是 `<server_name>-<tool>`。实测 headroom：`headroom-headroom_compress` / `headroom-headroom_retrieve` / `headroom-headroom_stats`。Hermes 侧再包一层就是 `mcp__<受管 server 名>__<这个名>`。
5. **`status` 列/API 回显里的 `status: null` 不代表不健康**——真实状态看 `GET /v1/mcp/server/health`（跑一次会实连并回填）。
6. **不重启、不改 config 就能生效**（MCP 行在 DB）；如果发现改完没生效，先查是不是改到了 config 拥有段、或者 URL 不可达，而不是先重启 LiteLLM。

## 验证四步（照做，别只看 DB）

```bash
# 1) DB 行回显（容器内，用 master key）
docker exec litellm python3 -c '...GET http://127.0.0.1:4000/v1/mcp/server...'   # url / allow_all_keys / is_config:false
# 2) 健康
GET /v1/mcp/server/health                                                        # 该 server_id -> "healthy"
# 3) 上游直连（绕过 LiteLLM，证明 https 路由 + Host 白名单 OK）
curl -s -D- -o /dev/null -X POST https://litellm.tail2e6efb.ts.net/headroom-mcp/mcp \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}'
#    → HTTP 200 + mcp-session-id 头
# 4) 客户端路径（带 Hermes 的 litellm key）：initialize → tools/list → tools/call
#    POST https://litellm.tail2e6efb.ts.net/hermes/headroom/mcp
#    请求头 Accept: application/json, text/event-stream、Content-Type: application/json、Authorization: Bearer <hermes key>
#    之后每次带收到过的 Mcp-Session-Id；返回是 SSE（data: {...}）或 JSON，两种都要会解析
```

Hermes key 在 `~/.hermes/config.yaml` 的 `custom_providers`（`base_url: https://litellm.tail2e6efb.ts.net/hermes` 那条的 `api_key`）。脚本里 `re` 提取，打印只打 `key found: True`。

## LiteLLM 「其他设置」走 DB/API 的速查

| 要改什么 | 走哪 | 归属 |
|---|---|---|
| MCP 服务器 | `/v1/mcp/server` (GET/POST/PUT/DELETE) + `/v1/mcp/server/health` | **DB**（UI 也是它） |
| 模型组（deployment、价格、timeout） | `/model/new`、`/model/update`、`/model/delete`（§2） | DB 拥有的行（`model_info.id` 是 UUID）；config 组的 update 会误删 |
| 虚拟 key | `/key/generate`、`/key/list`、`/key/regenerate`（§4） | DB（明文只在 generate 时返回一次） |
| MCP 访问组 / toolset | `/v1/mcp/access_groups`、`/v1/mcp/toolset` | DB |
| `router_settings` / `litellm_settings` / `general_settings` 段 | `POST /config/update`（隐藏端点，admin）或 `GET /router/settings` 触发 `get_config()`；直接 SQL 写 DB 会命中旧缓存 | **DB**（2026-12-20 起）。YAML 里有同名 key 时 DB 值被忽略：先删 YAML 再写 DB |
| `router_settings.fallbacks` / `model_group_alias` | `POST /fallback` 或 `/config/update` | DB |
| `pass_through_endpoints` / `search_tools` / `mcp_servers` | `/config/pass_through_endpoint`、`/search_tools`、`/v1/mcp/server` | DB（三者 YAML 版只在启动/内存里；先删 YAML、重启一次 litellm，再立即用 API 建 DB 记录） |

经验规则：**能走管理 API 的 → 走 API 热改，不要动 config.yaml、不要重启。** 改 `router_settings` 等 section 用 `POST /config/update`（热生效）；只改 YAML 时，`GET /router/settings` 会触发 `get_config()` 重读磁盘 YAML 并叠加 DB。细节：`references/model-config-to-db-migration.md`。

## 2026-12-19 headroom 实例变更记录

- DB 行 `cc31be67-09ae-46ae-a8b4-b9fd5ab2602a`：`url` 从 `http://headroom-mcp:8788/mcp`（未并入 nginx netns 时的 docker DNS 名，并入后 DNS 名消失、helix 也解析不到）→ `https://litellm.tail2e6efb.ts.net/headroom-mcp/mcp`；`allow_all_keys` false → true。PUT 返回 202 `is_config:false`。
- nginx `13-litellm-site.conf` 增 `location /headroom-mcp/`（↗ `127.0.0.1:8788`，Host `nginx:8788`，buffering off，3600s）。
- 验证：`GET /v1/mcp/server/health` → `cc31be67...: healthy`；客户端 `/hermes/headroom/mcp` initialize 200，tools = `headroom-headroom_compress|headroom-headroom_retrieve|headroom-headroom_stats`，tools/call retrieve 通。
