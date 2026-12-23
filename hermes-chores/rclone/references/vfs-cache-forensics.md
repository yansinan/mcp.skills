# VFS 缓存取证：从缓存反推是谁在下载

`--vfs-cache-mode full` 下，**任何进程「读」到文件内容，rclone 都会先整文件下载到本地缓存**。
缓存目录 = 谁读了什么、读了多少的取证现场。根分区被占满时按下面顺序查。

## 1. 目录布局（默认 `~/.cache/rclone`）

```
~/.cache/rclone/
├── vfs/<remote>/<path...>        ← 真实文件内容（体积来源，可 TB 级）
└── vfsMeta/<remote>/<path...>    ← 每个已列出/已访问对象的元数据 JSON（~280 字节/个）
```

- `vfs/` 有文件 = 内容被真实下载过（不只是列目录）。
- `vfsMeta/` 有文件但 `vfs/` 没有 = 只 stat/列过，没读内容。**`vfsMeta` 条目数 ≈ 扫描过的路径数**，
  可以据此判断是「递归 grep」还是「只读了几个文件」。
- 元数据内容（可据此还原访问时间与指纹）：
  ```json
  {"ModTime":"2026-12-12T05:36:02-08:00","ATime":"2026-12-12T05:36:02-08:00",
   "Size":531011,"Rs":null,"Fingerprint":"531011,2025-10-09 03:32:09 +0000 UTC,a94de8c6...","Dirty":false}
  ```

## 2. 三步定位

```bash
# ① 谁在读挂载点（真正的原因）
sudo ls -l /proc/*/fd/* 2>/dev/null | grep -F "$MOUNT" | head
ps -eo pid,ppid,etime,stat,args | grep -E 'grep -r|grep -R|find ' | grep -v grep
# 关注 PPID=1（孤儿，父进程已退出）与 STAT=D（阻塞在网络 IO，kill 不掉）

# ② 缓存里是什么（罪证画像）
du -sh ~/.cache/rclone/vfs/*/ ~/.cache/rclone/vfsMeta/*/
find ~/.cache/rclone/vfs -type f -printf '%s\t%p\n' | sort -nr | head -15   # 最大的文件
find ~/.cache/rclone/vfs -type f -printf '%TY-%Tm-%Td\n' | sort | uniq -c | tail  # 写入日期分布
find ~/.cache/rclone/vfs -type f -printf '%f\n' | sed 's/.*\.//' | sort | uniq -c | sort -rn | head  # 扩展名分布

# ③ 增长速率（证明「正在」写，不是历史遗留）
du -sb ~/.cache/rclone; sleep 15; du -sb ~/.cache/rclone
```

**`lsof +D <mount>` 会在遍历挂载点时超时**（FUSE 上每个文件都要 stat），
用 `ls -l /proc/*/fd/*` / `/proc/*/cwd` 代替。

## 3. 常见触发源（已实测）

| 触发源 | 特征 |
|---|---|
| 会话里发出的 `grep -r` on `~` 或 `/home/dr/` | 最常见。一行式 `bash -c grep ...`，PPID=1，STAT=D，可挂几天 |
| `find ~/.hermes ... \| while read f; do grep ...` | 同上，`find` 本身只碰 vfsMeta |
| 备份 / 索引工具、`du`、`rsync`、`tar` | 都会整文件拉 |

挂载点被 `~` 覆盖是最根本的风险：`grep -r PATTERN ~` 顺手把云盘全量下载。
**约定**：递归检索加 `--exclude-dir=oss.aliyun --exclude-dir=onedrive`。

## 4. 配置坑：`[vfs]` 段不被 `rclone mount` 读取

`rclone.conf` 里的 `[vfs]` 对 `rclone mount` **无效**（它只作用于 rclone 自己的 remote 配置），
普通 flag 必须写在 `ExecStart` 命令行上。

实测反证：config 里写着 `cache-dir = ./rclone-cache`，而实际目录是默认的 `~/.cache/rclone`，
`/rclone-cache` 与 `~/rclone-cache` 都不存在 → 整段 `[vfs]`（含 `vfs-cache-max-size`/`max-age`）都被忽略。

正确写法（systemd）：
```ini
ExecStart=/usr/bin/rclone mount oss.aliyun:bucket /home/dr/oss.aliyun \
  --allow-other --vfs-cache-mode full \
  --vfs-cache-max-size 5G --vfs-cache-max-age 2h --vfs-cache-min-free-space 2G
```
超限仍可能溢出：`--vfs-cache-poll-interval`（默认 1m）之内不检查，且**被打开的文件无法驱逐**。
`journalctl -u rclone-xxx` 里的 `vfs cache: cache is out of space 92/10` 是 cleaner 的计数，不是配额单位。

## 5. 应急止血顺序

1. `kill -9` 触发下载的进程（`D` 状态杀完要等网络 IO 返回，`ps -o stat` 复查）
2. 确认写入停止：`du -sb` 两次采样 + `journalctl --since '-1 minutes'` 无新条目
3. 不要急着删缓存：先拿到画像再删
4. 删除：`systemctl stop` 挂载 → `rm -rf ~/.cache/rclone/vfs` → 需要时再 start

## 6. 2026-12-20 ServerHome 现场记录（存量画像）

规模：`vfs` 9.5G（oss 9.5G / onedrive 144M）+ `vfsMeta` 368M，19360 + 19361 个文件。

- 目录集中：`ArchiveWorks/onedrive-曾经做过的事业-20261210` 5.2G、
  `ArchiveWorks/507Design/d大项目` 4.2G（其中 `sj和有-李宁` 1.8G、`sj和有-宜昌` 605M）
- 文件类型 Top：`.avi` 1.78G/25 个、`.jpg` 1.75G/3928 个、`.rar` 1.73G/64 个、
  `.psd` 1.71G/145 个、`.gcode` 981M/171 个、`.mp3` 855M/218 个、
  `.assets` 796M/7 个（Unity）、`.fla` 628M/195 个、`.stl` 304M/169 个
- 单个最大：`BFB/BFB/oculusAd/videoCZY/czy.avi` 727MB、`sj和有-李宁/幻影成像/Comp.avi` 284MB、
  `HeavenIsland/HellDog/Crash/sources/design/test.psd` 280MB
- 写入日期：**14161 个集中在 2026-12-10，5159 个在 2026-12-14** → 两波批量扫描，
  与孤儿 grep 的存活时段吻合，而非长期零散访问
- `vfsMeta` 顶层含 `Downloads/`、`Storage/xwechat_files`、`Storage/kuaipanHelix_docs20171207` 等，
  说明扫描路径遍历过整个 bucket 树，不是单个项目的定向读取
- onedrive 侧只有 `图片/` 与 `_dedupe_trash/`，20 jpg + 11 heic，量级可忽略

判读口诀：**`vfsMeta` 数量大而 `vfs` 稀疏 → 只列了目录；两者都大 → 递归读了内容；
`vfs` 的日期集中在某几天 → 找那几天的会话/定时任务。**
