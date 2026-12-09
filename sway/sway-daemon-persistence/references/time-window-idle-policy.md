# 时间窗口门控的 idle 策略（timeout + 窗口判断）

适用：只在指定时段才关屏/屏保/待机（如“夜间才 suspend，白天只屏保”）。

## 一、一次性触发语义（最重要的规则）

ext-idle-notification 在**每段 idle 期只触发一次**；触发后必须等用户重新活动（input 事件）才重新武装。

推论：`timeout N + 窗口判断` 的真实语义是：

> **最后活动时间 + N（触发点）必须落在窗口内，命令才会执行。**

- 触发点落在窗口外 → 该次 skip，且**当晚不会再检查**（不是“到点就循环重试”）。
- 所以不要用“现在几点了、在不在窗口内”来直觉推理行为——要算触发点。

## 二、触发点算术表（示例：N=3.5h=12600s，窗口 22:00–02:30）

| 最后活动 | 触发点 | 窗口 | 结果 |
|---------|--------|------|------|
| 17:00 | 20:30 | 白天 | skip，整晚不再待机 |
| 18:29 | 21:59 | 白天 | skip，整晚不再待机 |
| 18:30 | 22:00 | 夜间 | s2idle |
| 21:00 | 00:30 | 夜间 | s2idle |
| 22:59 | 02:29 | 夜间 | s2idle |
| 23:00 | 02:30 | 白天 | skip，整晚不再待机 |
| 00:00 | 03:30 | 白天 | skip，整晚不再待机 |

结论：只有“最后活动 ∈ [窗口起点−N, 窗口终点−N)”这一小段才会真的待机；其他活动时间都导致 skip。
用户视角的说法“11 点后动过鼠标 → 整晚不待机”是对的，但两个例外要主动告知：
- 22:00–22:59 活动 → 触发点 01:30–02:29，仍会待机
- 18:30 前活动（下午用完就走）→ 触发点 < 22:00，也整晚不待机（不是用户直觉里的“只有深夜活动才导致”）

## 三、半点边界实现

小时整数比较表达不了 02:30 这类半点边界，用分钟制：

```python
NIGHT_START = 22 * 60      # 22:00
NIGHT_END   = 2 * 60 + 30  # 02:30
m = time.localtime().tm_hour * 60 + time.localtime().tm_min
is_night = m >= NIGHT_START or m < NIGHT_END
```

shell 版（避免 Bash 八进制陷阱）：

```sh
# ❌ date +%H 在 08/09 点返回前导零，$((08*60)) 报 "value too great for base"
# ✅ 显式 10# 强制十进制
m=$(( 10#$(date +%H) * 60 + 10#$(date +%M) ))
if [ "$m" -ge 1320 ] || [ "$m" -lt 150 ]; then systemctl suspend; fi
```

## 四、改窗口的安全流程

1. 只改脚本里的窗口常量（不要散落到多个脚本）
2. 用 Python 边界表模拟：对每个边界/典型时刻（21:59、22:00、02:29、02:30、12:00）打印 `is_night` 和预期结果，全部符合再重启
3. 重启 swayidle（`-w` 卡 SIGTERM 时：stop → `pkill -9 -x swayidle` → `reset-failed` → `start`）
4. 用**当前时刻**实测一次：在白天窗口跑 `--suspend-if-night` 应输出 skip 且系统不睡；验证不依赖睡下去

## 五、“白天流程 vs 夜间流程”双分支写法

同一个 timeout 量级下，两条 timeout 各带窗口判断，互斥生效：

```
timeout 600   '.../sway-session --screensaver-day'   resume '.../sway-session --screensaver-close'   # 窗口外=白天 → 屏保
timeout 12600 '.../sway-session --suspend-if-night'                                                   # 窗口内=夜间 → s2idle
```

两个脚本各自开头调同一个 `_is_night()`；窗口移动只改一处常量。

## 六、若需要“窗口内每 N 分钟检查一次”

timeout 一次性触发做不到。改用 systemd --user timer：每 10–30 分钟跑一次判定脚本（窗口内 + 距最后活动超阀值 → suspend）。timeout 方案只适合“最后活动 + N 落在窗口”这种单点语义。

## 七、本机当前生效参数（基线，改动前先对比）

```
timeout 60    --mark-idle / --mark-active        （idle 标记，供 daemon 跳过保存）
timeout 600   --screen-off-internal / --screen-on-internal   （10 分钟无活动关内置 eDP-1）
timeout 600   --screensaver-day / --screensaver-close        （白天窗口 → Chrome kiosk 屏保）
timeout 12600 --suspend-if-night                              （3.5h，夜间窗口 22:00–02:30 → s2idle）
```

`systemctl suspend` 在 user service 里可直接用（logind/polkit 对 active session 授权），无需 sudo；子进程会在**唤醒后**才返回，所以 suspend 之后的那行日志要等醒来才出现。
