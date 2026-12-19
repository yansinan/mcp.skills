# LiteLLM 客户端入口盘点（换网关主机前的全舰队对账）

网关要从一台主机搬到另一台时，唯一能「改服务端就全体跟随」的条件是：所有调用方都写**同一个
Tailscale 服务名**。这份文件把全舰队引用点列齐。

## 规范入口

- 客户端统一写 `https://litellm.tail2e6efb.ts.net/<path>`。背后是 Tailscale 服务
  `svc:litellm`（在承担服务的主机上用 `tailscale serve status` 可见），当前落在 serverhome 的
  nginx；迁到 helix 只需重挂这个服务。
- serverhome nginx 的 vhost `13-litellm-site.conf`（宿主机
  `/home/dr/workspace/dockers/nginx.docker/conf.d/13-litellm-site.conf`，经 `docker-second` 容器读）
  覆盖的路径：**短通道别名** `/hermes/ /dsh/ /honcho/ /headroom/ /embedding/ /copilot/ /temp/`，
  以及历史长路径 `/litellm/{hermes,dsh,temp,copilot,embedding,honcho,headroom}/`；`/models` 与
  `/v1/models` 是 nginx 注入 key 的免密入口。
- **客户端一律用短路径，不带 `/litellm` 前缀**：`https://litellm.tail2e6efb.ts.net/hermes/...`、
  `.../dsh/v1`、`.../honcho/<slot>/v1/`、`.../honcho/embed/`、`.../headroom/v1`；MCP 是
  `.../hermes/mcp/<id>` 与 `.../hermes/<search>/mcp`。迁移时**删掉旧 URL 的 `/litellm/` 前缀**，
  不是只换 host 保留长路径（`/litellm/...` 只是给还没迁的旧配置兜底）。
- 替换规则：`http://(serverhome(.tail2e6efb.ts.net)?|100.66.66.203|litellm:4000|host.docker.internal:4000)/litellm/`
  → `https://litellm.tail2e6efb.ts.net/`；容器内名 `http://nginx/litellm/...`（serverhome honcho）同理；
  已经改成 `https://litellm.tail2e6efb.ts.net/litellm/…` 的再去掉 `/litellm`。
- 通道验收（短路径矩阵）：`/hermes/v1/models`、`/dsh/v1/models`、`/honcho/embed/v1/models`、
  `/headroom/v1/models` 200；POST `…/dsh/v1/chat/completions` 200；MCP 端点
  `/hermes/mcp/<id>` 返回 400 或 200（400 = 已到网关、缺握手，不是坏）。

## 引用点在哪（逐台对账）

| 组件 | 文件 | 需要改的字段 |
|---|---|---|
| Hermes（每台） | `<HERMES_HOME>/config.yaml`（`systemctl --user cat hermes-gateway.service` 确认 HERMES_HOME） | `model.base_url`、`fallback_providers[].base_url`、`auxiliary.*.base_url`、`custom_providers.*.base_url`、`image_gen.base_url`、`mcp_servers[].url`（MCP 路径同样去 `/litellm` 前缀） |
| DSH（Linux） | `~/.dsh/profiles/<profile>/cordis.patch.yml`（x1tablet 是 `web`） | `providers[].baseURL`（`…/litellm/dsh/v1`）、MCP `url:`、image-gen `baseURL` |
| DSH（Windows 桌面版） | `C:\Users\Dr\.dsh\profiles\desktop\cordis.patch.yml` | 同上（桌面 profile 叫 `desktop`，不是 `web`） |
| Honcho（每台） | honcho compose 目录的 env 文件（helix: `~/workspace/hermes.docker/honcho/`；serverhome 也有同名一份） | `*_MODEL_CONFIG__OVERRIDES__BASE_URL`（9 个槽位 + EMBEDDING）。值可能是 docker 内名：helix 写 `http://serverhome/litellm/honcho/…`，serverhome 写 `http://nginx/litellm/honcho/…`；均改成 `https://litellm.tail2e6efb.ts.net/honcho/<slot>/v1/`（embedding `…/honcho/embed/`） |
| headroom | `~/workspace/headroom.docker/` 的 `.env` + 两份 compose | `OPENAI_TARGET_API_URL`（当前 `http://100.66.66.203/litellm/hermes`）。serverhome 上它是 **systemd --user 服务** `headroom.service`（`EnvironmentFile=` 该 `.env`，`headroom proxy` 进程直接听 :3999），不是容器 → 改完 `systemctl --user restart headroom.service`，用 `/proc/<MainPID>/environ` 确认新值 |
| mem0 | `~/workspace/mem0/server/` 的 env 文件 | `OPENAI_BASE_URL=http://host.docker.internal:4000`（docker 宿主 → serverhome:4000） |
| easy-tts（dewfor） | `~/workspace/easy-tts/` 的 env 文件 | `LLM_BASE_URL`（当前 `http://100.66.66.203/litellm/hermes`） |
| epaper 余额屏（pi0wh） | 该服务的容器配置 | 已指向规范入口，可作范例 |

## 算「还在走旧 host」的写法

同一网关在舰队里有多套 host 写法，grep 要一次全搜：
`serverhome.tail2e6efb.ts.net/litellm`、`http://serverhome/litellm`、`http://100.66.66.203/litellm`、
`http://litellm:4000`、`http://host.docker.internal:4000`、容器内名 `http://nginx/litellm`
（外加 `https://serverhome.tail2e6efb.ts.net/litellm`）。改完还要再查一遍有没有残留
`litellm.tail2e6efb.ts.net/litellm/`（域名换了但前缀没去掉，同样是没改完）。

- 搜时排除 `node_modules`/`sessions`/`logs`/`.cache`，否则结果被日志和会话垃圾淹没。
- 容器侧另用 `docker inspect` 看实际 env（honcho/nginx 在 serverhome 的 `docker-second` daemon 上，普通 `docker ps` 看不到）。
- **ssh 超时/Tailscale 离线的机器（macbook-neo、sunny Mac）要写成「未检查」，不能写「无引用」**。
- Windows：`ssh` 落到 cmd.exe，复杂 PowerShell 用 `powershell -NoProfile -EncodedCommand <base64(utf-16-le)>`。

## 切完的收尾

每个客户端改完必须重启才读新 base URL：Hermes gateway（本机用 `reload` = SIGUSR1 restart-when-idle）、
DSH `dsh-web.service` 或桌面 app（Windows 桌面版只能重启 app）、honcho `docker compose up -d --no-build api deriver`
（serverhome 要 `DOCKER_HOST=unix:///run/docker-second.sock`；重建前确认镜像 tag 与共享库 alembic head 一致，
见 honcho-memory-ops）、其它容器各自 restart。

## 重启后的自验

**Hermes `config.yaml` 改完先过 YAML 解析**，用该主机 hermes 自己的 venv python（存在性因主机而异）：

```sh
# serverhome
/home/dr/workspace/hermes.docker/hermes-agent/.venv/bin/python -c \
  "import yaml; print(len(yaml.safe_load(open('/home/dr/.hermes/config.yaml'))))"
# helix / x1tablet
~/.hermes/hermes-agent/venv/bin/python -c \
  "import yaml; print(len(yaml.safe_load(open('$HOME/.hermes/config.yaml'))))"
```

解析失败先修 YAML 再重启（坏 YAML 会让 gateway 起不来）；解析通过再 `restart`/`reload`。

**journal 要按 `Started …` 行划界看。** 重启 Hermes gateway 后 `journalctl --user -u hermes-gateway --since …`
会把旧进程退出前的报错一起带出来（weixin iLink `send failed … session not ready`、`ClientDisconnected` 的
WebSocket Traceback、`lifecycle_ledger: Previous gateway life … exited UNCLEANLY`）——那是旧 PID 的噪声，
不是新配置的问题。找到 `Started hermes-gateway.service` 那一行，只读它之后的行。

**改完的计数要对得上**：`grep -c litellm.tail2e6efb.ts.net <file>` 应等于替换前旧 URL 的条数（Hermes
`config.yaml` 的 base_url 条数 + MCP `url:` 条数），且「旧 host 残留」grep 结果为 0。