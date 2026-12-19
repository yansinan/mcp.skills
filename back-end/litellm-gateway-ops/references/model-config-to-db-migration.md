# config.yaml → DB 迁移 & 模型能力对齐（v1.115，2026-12-20 实测）

**现状（2026-12-20 已迁完）**：config.yaml 只剩 `model_list`（空）与 `general_settings.master_key`（`os.environ/...`，env 引用必须留 YAML）。
其余全在共享 DB：`router_settings`（16 条 fallbacks + 4 条 alias + num_retries/allowed_fails/cooldown_time/timeout）、
`litellm_settings.drop_params`、general_settings 的 spend 日志三项、6 个 MCP（`is_config=false`）、search_tool `searxng`、6 条 pass-through（`is_from_config=false`）、35 个模型 deployment。
helix `/health` 重启到 200 约 55s，serverhome 约 38s。

## 1) 哪些 section 可进 DB，怎么热生效

- DB 表 `"LiteLLM_Config"(param_name text PK, param_value jsonb)`，一行一个 section：`router_settings`（含 fallbacks / model_group_alias）、`litellm_settings`、`general_settings`。
- 管理 API（隐藏，admin）`POST /config/update`，body 同 config.yaml 的 section dict；写入即 `invalidate_config_param`。
- **优先级：config.yaml 赢**。YAML 里存在的 key 会被 `SettingsStore.rejected_writes` 拒绝写 DB（400 `... set in the config file and cannot be changed here`）；`owned_by_config` 看启动时加载的 YAML，所以先改 YAML 去掉该 key 再写 DB。
- `GET /router/settings`、`/model/info` 相关管理端点、fallback 管理、cost_tracking 等会内部 `proxy_config.get_config()`：重读磁盘 config.yaml → `_load_yaml_settings_stores` → `_update_config_from_db`。**借此可在不重启的情况下让改后的 YAML + DB 立即生效**（GET /router/settings 一发即可）。
- 直接 SQL 写 `LiteLLM_Config` **不会失效进程内缓存**（缓存里还是旧值）；验证会看到旧值（如 num_retries 2 / timeout 6000 的 stale 行）。解决：再用 `POST /config/update` 写一遍（或重启）。迁移前 DB 已有 stale `router_settings`：必须先写好 DB 再删 YAML，否则删 YAML 后旧 DB 值瞬间成为生效值。
- 只能留 YAML 的 general_settings key（`_reject_yaml_only_general_settings_update`）：`master_key` 等 4 个 YAML-only 常量外的都可以进 DB。`master_key: os.environ/...` 留 YAML。

## 2) 只有 DB 没有的：mcp_servers / search_tools / pass_through_endpoints

- YAML 里的这些在运行时只在内存（API 返回 `is_config: true` / `is_from_config: true`），DB 表（`LiteLLM_MCPServerTable`、`LiteLLM_SearchToolsTable`）里没有行。
- `mcp_servers` YAML 只在启动时由 `_init_non_llm_configs` → `load_servers_from_config` 加载（proxy_server.py:7647-7679），无热重载。search_tools/pass_through 同理来自 get_config 的 section。
- 所以迁移顺序：先删 YAML 里三段 → 重启 litellm → 立即用 API 创建 DB 记录：
  - MCP：`POST /v1/mcp/server` body `AdminNewMCPServerRequest`（server_name, transport, command, args, env, url, static_headers, allow_all_keys, description；不能带 `-`，重名报冲突）
  - search：`POST /search_tools` body `{"search_tool": {"search_tool_name":..., "litellm_params": {...}}}`
  - pass-through：`POST /config/pass_through_endpoint` body 即端点 dict（path/target/headers/methods/timeout/auth；`Bearer os.environ/VAR` 字符串在运行时解析）
- 同名与 config 内存记录冲突（`An MCP server with ... already exists`），所以必须重启后再创建。
- 重启：helix `/health` 需 ~55s 才 200，serverhome ~38s（dashboard 轮询 1s 内）。重启落在 tool 调用窗口内不会打断 Hermes 的 LLM 请求（下一轮模型调用在重启完成后才发起）。
- 验证：`GET /v1/mcp/server` 所有 `is_config=false`；`GET /search_tools/list` searxng 有 id 且 `is_from_config=false`；`GET /config/pass_through_endpoint` 6 条 `is_from_config=false`；`POST /<name>/mcp` initialize 200。

## 3) 模型能力对齐（model_info）

- 修改用 `PATCH /model/{model_id}/update` body `{"model_info": {...partial...}}`（只改给的字段，credential/litellm_params 不动）。
- 关键字段：`supports_vision`、`supports_reasoning`、`supports_function_calling`、`supports_tool_choice`、`supports_response_schema`、`max_input_tokens`、`max_output_tokens`、`reasoning_effort_levels`（`litellm/litellm_core_utils/reasoning_effort_capability.py`，合法值 none/minimal/low/medium/high/xhigh/max）。
- LiteLLM 自带注册表和 provider registry 会错/缺：`minimax/MiniMax-M4` 官方多模态但 `supports_vision=False`；`openai/deepseek-flash` 注册表 vision=False reason=False；`step-5` 无 provider 支持（custom_openai）。**只有 deployment 的 model_info 参与 reasoning_effort 解析（`deployment_reasoning_effort_levels`），所以必须在 DB model_info 上声明**。
- 官方档位：DeepSeek deepseek-flash `reasoning_effort` low/high/max（thinking 开关 `{"thinking":{"type":"enabled/disabled"}}`，默认开）；MiniMax M4 / M3.1-Flash low..max 默认 max、不能关 thinking；StepFun step-5 low/medium/high；Gemini 4 Neon/Hydrogen thinking_level low/medium/high/xhigh（无 minimal）。
- 阿里云百炼（qwen_ai_platform/dashscope）：hybrid thinking 用 `extra_body {"enable_thinking": bool}` + `thinking_budget`；LiteLLM dashscope adapter 的 supported params 里有 `reasoning_effort` 但 enable_thinking 需 extra_body。
- `deepseek-native` 目前用 `openai/deepseek-flash`：2026-12 官方月限额 ¥40 用完时返回 402（不是配置问题）。

---

## 历史：model_list 镜像（本次之前的老流程，仍适用于 config 里的 model_list）

目标：模型改动不再依赖重启。`/model/new`、`/model/delete` 是热写；config.yaml 的 model_list 只能在启动时读。

## 步骤

1. **先备份**（模型改动也会写 DB，别省这一步）：
   ```bash
   docker exec litellm_db pg_dump -U llmproxy -d litellm -Fc -f /tmp/litellm-before.dump
   docker cp litellm_db:/tmp/litellm-before.dump ~/workspace/liteLLM.docker/
   cp -a config.yaml config.yaml.bak.$(date +%Y%m%d-%H%M%S)-before-db-mirror
   ```
2. **幂等镜像**：
   ```bash
   python3 scripts/model-mirror-config-to-db.py \
     --config ~/workspace/liteLLM.docker/config.yaml \
     --env-file ~/workspace/liteLLM.docker/.env
   ```
   判定键是 `(model_name, litellm_params.model)`；DB 已有同一上游就跳过，避免同名重复 deployment。
3. **验证**：`GET /model/info` 里每个 config 条目都能找到 `db_model=true` 的等价项。
4. **过渡态**：config 与 DB 同名组会同时加载，形成负载均衡池。用 `x-litellm-model-id` 响应头确认两个来源都在服务。
5. **平稳后再退役 config**：把 `model_list:` 整段注释掉（或改成空列表）并重启一次；之后所有模型改动都可热加载。

## 已踩的坑

- **v1.112.1 的 DB 写入会顺带热重读 config**：`/model/new`、`/model/block` 等操作走 `clear_cache()`，其中 `_update_llm_router()` 会调用 `proxy_config.get_config()`。实测改完 config 的 `model_list` / `router_settings.fallbacks` 后，再做一次 DB 模型写入，**无需重启**即可生效。验收必须看 `GET /fallback/{model}` + 真实请求，不能只看文件。
- **`/model/block` 仍只支持 DB deployment**：config 来源的条目要先在 config.yaml 注释/删除，再触发上述 reconcile（或重启）。
- **镜像后别立刻删 config 条目**：DB 副本有独立 `model_info`/加密 key，先验证真实请求再退役。
- **`model_group_alias` 不改变 fallback 查找键**：`cheep: cheap` 能让请求路由到 `cheap` 的 deployment，但 fallback 仍按请求名 `cheep` 查链。canonical 名和旧名**各写一条 fallback**，否则旧名会直接 429（实测）。
- **`free` 组的 403/404 不一定是镜像错**：DashScope 免费额度耗尽会报 `Free quota exhausted`，模型名失效会报 `Model not exist`；这些在镜像前就存在。
- **同名组翻倍会让上游错误率按比例出现**：验证时用 `x-litellm-model-id` 区分来源，不要只看整体成功率。

## 验证片段

```python
# 响应头里能拿到实际命中的 deployment id
r = urllib.request.urlopen(req)
print(r.headers.get("x-litellm-model-id"))
```

同一个 model_name 多次请求，若出现两个不同 id，说明 config 与 DB 都在参与负载均衡。
