---
name: hermes-cron-job-maintenance
description: >-
  Diagnose and repair Hermes cron jobs: delivery targets, model drift, run
  budgets, and safe git commits. Use when a scheduled job silently fails,
  reports the wrong model, or its prompt needs auditing.
version: 1.0.0
author: hermes-agent-local
license: MIT
metadata:
  hermes:
    tags: [cron, delivery, inbox, model-drift, git-safety, maintenance]
    related_skills: [reset-bundle-skills, hermes-agent]
---

# Hermes 定时任务运维

## 何时使用

- 定时任务"跑了但没收到结果"
- 简报里的模型名与实际运行不符
- cron prompt 需要审计、瘦身、加约束
- 要在 cron 里提交 git 却担心误删

## 铁律 1：投递目标只认 `inbox`

| deliver | 实际结果 |
|---|---|
| `inbox` | `delivered` ✅（桌面/Web 收件箱，可回复） |
| `origin`（origin.platform=`webui`） | `failed: Unknown or unregistered plugin platform: webui` ❌ |
| `weixin` | `failed: iLink sendmessage session not ready` ❌ |

- 从 WebUI 会话创建的 job，`origin` 会被记成 `platform=webui`，而 WebUI **不是已注册的投递平台**，所以必然失败。
- 要"汇报到当前会话"就用 `deliver=inbox` + `attach_to_session=true`（可回复），不要用 `origin`。

## 铁律 2：验收只看落库字段，不看回执自述

cron 完成回执会写「output was delivered there by the job itself」，**该自述会撒谎**——已实测同一次运行回执说已送达、落库却是 `delivery_outcome=None`。

```bash
python3 -c "
import sqlite3
e=sqlite3.connect('/home/dr/.hermes/cron/executions.db')
print(e.execute(\"select started_at,status,delivery_outcome from executions where job_id=? order by started_at desc limit 5\",('JOB_ID',)).fetchall())
d=sqlite3.connect('/home/dr/.hermes/cron/deliveries.db')
print(d.execute('select status,error from deliveries order by rowid desc limit 5').fetchall())
"
```

判定标准：`executions.status='completed'` **且** `delivery_outcome='delivered'` **且** `deliveries.status='delivered'`。

## 铁律 3：模型名不要写死在 prompt 里

- `jobs.json` 的 `model` 是**配置**，`sessions` 表的 `model` 才是**本次运行实际值**。两者会漂移（实测连续 4 天简报写 `subscripe`、实际跑 `cheep`）。
- 默认不要 pin，让 job 跟随主 agent 模型（`pinned=false`），少一个漂移源。
- 报告模型用现成脚本，别写内联 `python -c`（cron prompt 里引号嵌套极易被 shell 吃掉）：
  ```bash
  python3 /home/dr/Scripts/cron-self-model.py
  ```

## 铁律 4：给 cron prompt 写死时间预算与反发散

cron 无人值守、没人打断，agent 会为一个"配置不一致"无限追根因。实测有一次验证运行因此空转 30 分钟、零交付。

prompt 里必须写：
- 明确总时限（如"目标 25 分钟，上限 40 分钟"）
- 单步等待上限（如"步骤 1 上限 15 分钟，超时记 ⚠️ 继续"）
- 一句禁令：「不要因为发现配置/模型/历史记录与预期不符就追根因，写进异常一行即可」

## 铁律 5：cron 里提交 git 必须逐路径 add

`local_share` 工作树长期有约 **103 个未暂存 ` D`**（curator 把 skill 移到 `.archive/` 的历史遗留，serverhome 的 mcpChores MCP 仍在服役）。

`git add -A` 会把这些删除一起提交并推上远端 → serverhome 的 MCP 工具集体消失。

```bash
# 只加真实改动
git add path/a path/b
# 自验：暂存区不能有删除
git diff --cached --name-status | grep -c '^D'   # 必须为 0
git show --name-status --format="" HEAD | grep -c '^D'   # 提交后必须为 0
```

## 环境约束

- `execute_code` 在 cron 会话可能被 `approvals.cron_mode` 拒绝 → 统一用 `terminal`
- `git push` 在 cron 里被拦（`BLOCKED: Command writes to a remote repository`），同刻 `git ls-remote` 能成功即证非网络问题；**本地 commit 保留**，简报写明待用户推送
- 日志永不写 `/tmp`（x1tablet 的 /tmp 是常年写满的 tmpfs），写 `~/.hermes/logs/` 或 scratch
- **不要改 `hermes-agent` 等 bundled skill**：每日 03:30 的 reset 会把改动冲掉；本地知识放 `local_share/`