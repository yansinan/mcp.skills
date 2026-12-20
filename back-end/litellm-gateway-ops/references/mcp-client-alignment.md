# 对齐：某台 Hermes 的 MCP 清单 ↔ LiteLLM 提供的 MCP 清单

场景：用户要求「把 <host> 上的 Hermes MCP 跟 LiteLLM 提供的 MCP 对齐」。交付物是“集合一致 + 路由一致 + 网关真连上”的可验证状态，不是只改配置文件。

## 1. 权威清单在 LiteLLM 数据库，不在 config.yaml

LiteLLM 的 MCP 注册表存在 DB 里，`~/workspace/liteLLM.docker/config.yaml` 里没有 `mcp_servers`——去 grep config 会得出“未注册”的错结论。正确做法：在 serverhome 上读 `~/workspace/liteLLM.docker/.env` 里的 master key，带 `Authorization: Bearer <key>` 访问 `http://127.0.0.1:4000/v1/mcp/server`，用 python 读响应只打印 `server_name` 和 `url`。

列表里的 `url` 是 LiteLLM 的上游（如 `https://api.githubcopilot.com/mcp/`），**不是**下发给客户端的地址；客户端一律用 `https://litellm.tail2e6efb.ts.net/hermes/<server_name>/mcp`。

清单也可以直接经 nginx 读：`https://litellm.tail2e6efb.ts.net/hermes/v1/mcp/server`（带不带 Authorization 都 200，nginx 注入 hermes 渠道 key），不必进容器；只有被 `sites/litellm-guard.conf` 覆盖的 admin 路径（`/hermes/key/list`、`/model/info`、`/config/yaml`）才是 403。**不要把 `/v1/mcp/server` 加进 403 收口**——用户要求它保持开放，Hermes 用 DB API 维护 LiteLLM 的 MCP。也别用空 body `POST /v1/mcp/server -d '{}'` 探鉴权：它会真的建一行（201，`server_name=null`），误建后 `DELETE /v1/mcp/server/<server_id>`（202）。

输出要压小：把响应存成文件再在 python 里聚合，只打印最后几个字段。长输出会被压成 `<<ccr:...>>`，反而让模型看不到内容而要重跑。

## 2. 读客户端现状

读目标主机的 `~/.hermes/config.yaml` 的 `mcp_servers` 段（python 截取字符串打印即可）。系统 python 通常没装 pyyaml（helix 没有，也没有 `~/.hermes/venv`），不要写 `import yaml` 去校验；YAML 是否合法由“网关能启动 + 注册日志完整”反证。被取消的任务重新接手时先重读现状，别重复写入。

## 3. 对齐规则

- 客户端 URL 统一 `https://litellm.tail2e6efb.ts.net/hermes/<server_name>/mcp`，`enabled: true`，`timeout: 30`。
- 清单里有的一个不能少；多出来的先问用户。
- **直连上游条目也要改走 LiteLLM 路由**：典型是 `github` 在客户端写成 `https://api.githubcopilot.com/mcp/` 加 `headers.Authorization: Bearer ...`。serverhome 的 Hermes 用的是 `/hermes/github/mcp`（无额外 header，token 由 LiteLLM 侧持有），且该路由 initialize 直接 200。按「所有应用端 MCP 从 LiteLLM 获取」的约定改；但先看目标机原来怎么写（x1tablet 仍直连，不一致属常态，未获指示不要改其它主机，只需在汇报里点出）。
- 同机不要同时启用与 MCP 同名的本地插件（例：`headroom` MCP 的 `headroom_retrieve` vs 本地 `headroom_retrieve` 插件），用户偏好只留一套。

## 4. 改配置

1. 改前把目标机的 `~/.hermes/config.yaml` 拷一份带时间戳的 `.bak`。
2. 用 python 按锚点块替换（文件工具对 `config.yaml` 拒写；不要 yaml.dump 重写整文件，会丢注释）。块级正则只匹配子键的 4 空格前缀（如 `  github:\n(?:    .*\n|      .*\n)+`），遇到下一个 2 空格键就停。

## 5. 生效与验证

重启目标机的 `hermes-gateway`（systemd --user），等 30–60 秒：MCP 是启动时顺序连接的，全量注册需要几十秒，刚重启就看日志会得空。

验证只看网关日志：`~/.hermes/logs/agent.log`（不是 `~/.hermes/agent.log`）里搜 `MCP: registered`，期望 `MCP: registered <N> tool(s) from <M> server(s)`，`M` = 清单长度；逐行 `MCP server '<name>' (HTTP): registered <n> tool(s)` 可对账每个服务器的工具数。

检查连接用 `hermes mcp test <name>`（`hermes mcp --help` 还有 add/remove/list/get/configure/enable/disable/login/logout）：输出 `Transport: HTTP → <url>` / `✓ Connected (…ms)` / `✓ Tools discovered: <n>`。校验改后的 YAML 能解析用 `hermes config get mcp_servers.<name>`（回显该条目即可；系统 python 和 hermes 自带 python 都不一定有 pyyaml）。`hermes status` 只用来确认 provider/网关是否起来。

MCP 连接只在 gateway 启动时注册（`~/.hermes/logs/agent.log` 的 `MCP: registered` 只在启动时出现），改完配置必须重启 gateway。重启会打断你正在回的这个会话——用定时器把重启排到回复之后：`systemd-run --user --on-active=420s --unit=hermes-mcp-reload --collect /bin/systemctl --user restart hermes-gateway`，用 `systemctl --user list-timers --all | grep hermes-mcp-reload` 确认已排上。

## 6. 汇报

给出：补了哪几个服务器、修正了哪个（路由）、网关日志原文行（server/tool 数）、备份路径；并指出还没对齐的主机。
