---
name: nginx-subdomain-proxy
description: 在 serverhome 的 nginx 上加/改 z-core.cn 子域名反代（走 Tailscale）。
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [nginx, reverse-proxy, subdomain, z-core.cn, tailscale, serverhome]
    related_skills: [litellm-gateway-ops, homeassistant-homebridge-ops, port-registry]
---

# serverhome nginx 子域名反代

## When to Use（何时用）
- dr 要 "在 nginx 上加一个子域名 X.z-core.cn 指到某服务"
- 要排查 z-core.cn 家族站点 404 / 502 / WebSocket 不通

## 硬约束
- 只有 dr 明确要求时才改 serverhome 的 nginx 配置；他只让你查，就只报告 + 给方案。
- 改完只 `git add` 本次新增/改的那个文件，不碰在途改动（`/srv/dockers/nginx.docker` 常有别人未提交的 14-*.conf / sites/*.conf 改动）。不 commit，dr 自己提交。

## 位置与操作
- 配置仓库：`serverhome:/srv/dockers/nginx.docker`（git 仓库），`conf.d/` 只读挂进容器 `nginx:alpine` 的 `/etc/nginx/conf.d`。
- 热加载：`ssh serverhome 'docker exec nginx nginx -t && cd /srv/dockers/nginx.docker && sh reload.sh'`（reload.sh 就是 `nginx -s reload`）。
- 不要用 `run.sh`：它会 `docker rm -f nginx` 重建容器，容器 ID 变化会连带 headroom / liteadmin-mcp（`network_mode: container:nginx`）失效，虽会自动重建但风险大且无必要。
- 若 `docker ps` 看不到 nginx，先 `export DOCKER_HOST=unix:///run/docker-second.sock`（nginx 跑在 second daemon）。
- 没有 443：证书已过期删除，443 被 tailscale serve 占着。z-core.cn 家族一律裸 http，靠 Tailscale 内网 + DNS 解析到 `100.66.66.203`。

## DNS
- `*.z-core.cn` 泛解析已指向 `100.66.66.203`（serverhome Tailscale IP）。加一级子域名（`ha.z-core.cn`）无需改 DNS，先 `dig +short X.z-core.cn A` 确认即可。
- 两级子域名 `服务.主机.z-core.cn` 由 `12-z-core-site.conf` 的正则 server 块按 `$route_key="svc.machine"` 路由。

## 加法 A（默认，dr 要求的方式）：泛域名 map 加一行
`conf.d/00-http-common.conf` 的 `map $route_key $backend_target` 里加一行即可，不新建文件：
```
    "ha"                    http://100.66.66.102:8123;  # Home Assistant（helix，走 Tailscale）
    "homeassistant"         http://100.66.66.102:8123;  # 别名，同一后端
```
由 `12-z-core-site.conf` 的正则 server 块（`location /` 引用 `sites/proxy-wildcard-loc.conf`）接。
- 键名就是子域名第一段（`ha` → `ha.z-core.cn`）；两级子域用 `svc.machine` 键（如 `code.helix`）。
- **别名 = 再加一个键指向同一后端**（见上 `ha` / `homeassistant`）。dr 明确说「别自己弄新的」——不要为别名另开 server 块。
- 实测 map 路径也支持 WebSocket：HA 的 `/api/websocket` 经 wildcard 拿到 101 + `{"type":"auth_required"}`（`proxy-wildcard-loc.conf` 已含 `proxy_http_version 1.1`、`Upgrade`、`Connection upgrade`、86400s 超时）。

## 加法 B（仅当 A 不够时）：专用站点文件
只在需要自定义 upstream（主备池）、`client_max_body_size`、buffering、独立超时等 A 表达不了的东西时，才照 `14-honcho-site.conf` 新建 `conf.d/NN-<svc>-site.conf`（序号取现有最大 +1）。精确 `server_name` 优先于 12-z-core-site.conf 的正则泛域名。模板见 `templates/subdomain-site.conf`。

要点：
- `include /etc/nginx/conf.d/sites/header.conf;` —— 统一设置 Host / X-Real-IP / X-Forwarded-Proto / X-Forwarded-For / X-Original-URI。
- 跨机上游一律写 Tailscale IP：helix `100.66.66.102`、serverhome `100.66.66.203`、x1tablet `100.66.66.249`；同机容器写容器名或 `127.0.0.1:PORT`。
- WebSocket 用 `00-http-common.conf` 里已有的 `$connection_upgrade`：`proxy_http_version 1.1` + `Upgrade $http_upgrade` + `Connection $connection_upgrade`。
- 上传类/备份类接口加 `client_max_body_size 100m`（与现有站点一致）。

## 验证（必须自己跑）
```
curl -s -o /dev/null -w '%{http_code}\n' http://X.z-core.cn/        # 200
curl -s -o /dev/null -w '%{http_code}\n' http://X.z-core.cn/api/    # 401/404 属于正常（后端鉴权）
# WebSocket 握手
curl -s -i -N -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
  -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
  http://X.z-core.cn/<ws-path> | head -12                        # 期望 101
```
`curl -I` 打在只允许 GET 的后端会得到 405（带 `Allow: GET`）——那是后端行为不是 nginx 问题，改用 `-o /dev/null -w '%{http_code}'` 测 GET。

## Home Assistant 特例
- 现有配置：map 里 `ha` 和 `homeassistant` 两个键 → `http://100.66.66.102:8123`（HA 容器在 helix）。
- HA 前端必须 WebSocket（`/api/websocket`，等 `{"type":"auth_required"}`），握手 101 才算通（map 路径已验证）。
- HA `configuration.yaml` 默认没有 `http:` 段也能用（实测无反代警告），但 HA 侧看到的客户端 IP 是 `100.66.66.203`。要真实 IP 才加 `http: use_x_forwarded_for: true` + `trusted_proxies: [100.66.66.203]`（nginx 在 serverhome 经 Docker NAT 出网，源地址是 serverhome 的 Tailscale IP）。
