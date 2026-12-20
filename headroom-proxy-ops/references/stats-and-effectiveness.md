# Headroom 效果核对：字段表与按会话归因

回答「Headroom 这次有没有省 token / 有没有浪费 / 有没有多耗回合」时用。数据来源两个：代理的 `/stats`、Hermes 的 `~/.hermes/state.db`。

## 1. 取数

```bash
BASE=https://litellm.tail2e6efb.ts.net/headroom
curl -s -o "$HOME/.hermes/cache/scratch/hr-stats.json" "$BASE/stats"
curl -s -o "$HOME/.hermes/cache/scratch/hr-retrieve.json" "$BASE/v1/retrieve/stats"
```

用 `python3 -c "import json; d=json.load(open('...'))"` 读文件再聚合，不要用 shell 管道把网络响应直接送进解释器。

`docker inspect headroom --format '{{.State.StartedAt}}'`（serverhome）给出统计起点——容器重建后统计清零并重新累计。

## 2. `/stats` 字段表

| 字段 | 含义 | 判断用 |
|---|---|---|
| `summary.api_requests` / `summary.primary_model` | 累计请求数、主力模型 | 和 state.db `api_call_count` 对账 |
| `summary.compression.requests_compressed` | 实际被压缩的请求数 | 与 `api_requests` 比看覆盖 |
| `summary.compression.avg_compression_pct` / `best_compression_pct` / `best_detail` | 平均/最佳压缩率 | 「平均 15.1%，最好 25.5%（71,383→53,154）」这种量级是正常值 |
| `summary.compression.total_tokens_before` / `total_tokens_removed` | 压缩前总量、净省量 | 净省占比 = removed / before；13% 上下算有效 |
| `summary.uncompressed_requests` | 未压缩原因计数（如 `too_small`） | 小请求不压缩属正常 |
| `requests.failed` / `rate_limited` / `by_model` | 失败、限流、各模型请求数 | 非 0 才需追；`by_model` 用来剔除别的主机流量 |
| `overhead.average_ms` / `min_ms` / `max_ms` | 代理自身耗时（非上游） | 均值 75ms 量级可忽略 |
| `ttfb.average_ms` | 首个字节（缓冲流式代答会抬高） | 延时话题用，不是 token 话题 |
| `latency.average_ms` | 端到端 | 与上一个周期对比用 |
| `prefix_cache.by_provider.openai` | `cache_read_tokens` / `uncached_input_tokens` / `hit_rate` / `bust_count` | `bust_count` 非 0 说明压缩把前缀缓存打碎了 |
| `agent_usage.totals` | `requests` / `before_tokens` / `after_tokens` / `output_tokens` / `tokens_saved` / `savings_percent` | 一句话结论就用这组 |
| `savings_history` | `[[ISO时间, 累计节省], ...]` | **按会话窗切片**：找会话起止时间之间的首尾条目做差 |
| `recent_requests` | 逐请求：`input_tokens_original` / `input_tokens_optimized` / `savings_percent` / `tokens_saved` / `optimization_latency_ms` / `transforms_applied` | 判「有没有反而变多」：`optimized > original` 即效率倒挂 |
| `waste_signals` | `json_bloat` / `html_noise` / `whitespace` / `base64` / `repetition` / `reread` | 解释「省在哪」 |
| `tokens_saved_by_strategy` | 按压缩器（如 `smart_crusher`） | 说明手法 |
| `cost.*` | `without_headroom_usd` / `with_headroom_usd` | 模型没配 pricing 时全是 0.0，属计价缺失 |

`/v1/retrieve/stats` 的 `store`：`entry_count`（当前可取回的压缩条目）、`total_retrievals`（累计回捞次数）、`bytes_used`、`backend.db_path`；`recent_retrievals` 按 hash 列出最近的（hash 和会话里看到的 `<<ccr:xxxx>>` 标记一一对应）。

## 3. 按会话归因（脚本化，输小不输大）

```bash
# 1) 找会话 id 与用量（state.db 没有 updated_at 列，按 last_activity_at 排序）
python3 -c "
import sqlite3
c=sqlite3.connect('/home/dr/.hermes/state.db')
for r in c.execute('select id,model,api_call_count,tool_call_count,message_count,input_tokens,output_tokens,cache_read_tokens,reasoning_tokens,started_at,last_activity_at from sessions order by last_activity_at desc limit 3'):
    print(r)
"

# 2) 按会话时间窗切 savings_history（换成 UTC 起点）
python3 -c "
import json
h=json.load(open('/home/dr/.hermes/cache/scratch/hr-stats.json'))['savings_history']
idx=[i for i,x in enumerate(h) if x[0]>='2026-12-19T17:0']
i0=idx[0]
print('win_reqs',len(idx),'saved',h[-1][1]-(h[i0-1][1] if i0>0 else 0))
"

# 3) 逐请求有无「越压越大」
python3 -c "
import json
d=json.load(open('/home/dr/.hermes/cache/scratch/hr-stats.json'))['recent_requests']
print('worse', sum(1 for r in d if r['input_tokens_optimized']>r['input_tokens_original']))
"
```

会话时间在 `state.db` 里是 epoch 秒；`savings_history` 的时间戳是 UTC ISO（本机 CST = UTC+8，换算后再切片）。

## 4. 回合数怎么算

- `sessions.tool_call_count` / `api_call_count` = 本会话客户端看到的调用数。
- `messages` 表 `tool_calls` JSON 里按 `function.name` 计数：如果 `headroom_retrieve` 为 0 而 `/v1/retrieve/stats` 的 `total_retrievals` 在涨，说明回捞全部由代理侧代答（方案 A），没有占用客户端回合。
- 大工具输出被压缩成 `<<ccr:...>>` 后，如果模型不调 retrieve 而是重跑命令，每个重跑就是 +1 次 API 调用——汇报时如实指出这类「重跑换来的回合」和它对应的 token 成本（通常远小于省下的量）。
- **state.db 存的是工具结果原文，不是 `<<ccr:...>>` 标记**——标记只存在于发给模型的请求里，所以别用 `messages.content like '%<<ccr:%'` 数压缩（只会命中技能里写到该语法的文本）。要数压缩看代理：`/v1/retrieve/stats` 的 `store.entry_count`（当前可取回条目）、`docker logs headroom | grep -oE 'event=[a-z_]+' | sort | uniq -c`（`headroom_retrieve` = 模型主动回捞次数）；`CCR:` 日志里 `CCR: buffering streaming chat turn` 每请求一条、`CCR: retrieval tool call on the direct chat path` 每次回捞一条。

## 5. 「Headroom 导致重跑命令」怎么数

- 观察口径：工具结果大到被压成标记后，模型读不到键名/结构 → 下一步用更小的打印重跑同一查询。每个重跑 = 多 1 次 API 调用。默认阈值 `HEADROOM_SHELL_RESULT_MIN_CHARS=2000`（`terminal` 在 headroom 的 bash 类工具名单里），2KB 起就可能触发；serverhome 已调到 **8000**，≤8KB 的 terminal 输出原样直通（见 SKILL.md「压缩阈值与本地 AI 引擎」）。
- 近似计数：在 `state.db` 找 `len(content) >= 1800` 的 tool 消息，再看其后下一条 assistant tool_call 是否仍是同一工具——只是候选，要读命令内容才能判是重跑还是正常下一步；逐条记进自己的 ledger。
- 这个数字主要被**自己的调试打印**推高：`json.tool` 全量输出、完整列表、`grep` 全量日志都会被压缩（平均只省 ~14% 却丢结构）。先在 python 里聚合、只 print 几个数字，必要时 `cut -c1-160`；真需要原文就调 `headroom_retrieve`（x1tablet 插件经 nginx 可用），别重跑。
- 汇报时分开写：代理净省 token（`agent_usage.totals.tokens_saved` / `total_tokens_removed`）与重跑带来的额外 API 调用数（重跑次数 / `tool_call_count`），并说明重跑多为自打印过量所致。
