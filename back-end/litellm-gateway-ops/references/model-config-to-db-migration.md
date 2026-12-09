# config.yaml 模型 → DB 镜像（为热加载铺路）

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
