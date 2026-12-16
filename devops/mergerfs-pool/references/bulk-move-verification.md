# 批量搬迁与验收（SUNNY→pi0w 实战）

把一整块移动硬盘的有效数据搬到 mergerfs 池，并证明“数据真落地”。
核心结论：**复制成功 ≠ 数据落地**。只比文件数/路径会静默漏掉崩溃残留。

## 验收必须三层，缺一层就会漏

1. **全量 `路径+字节` diff**（决定性）
   - 源：`find . -type f -printf '%P\t%s\n' | LC_ALL=C sort > src.size`
   - 目标：同命令经 ssh 在 pi 上跑，落 `dst.size`
   - `diff` 为空才算过。**只比路径不比 size 会漏掉 0 字节文件。**
2. **抽样 md5**（内容层）：随机 40 个 + 按 size 排序的最大 N 个。
   - 注意脚本里 `budget` 上限会把最大文件直接 `continue` 跳过 → 大文件是盲区，必须单独补。
3. **大文件分位抽样**：首/中/尾各 4 MB 哈希对比。15 GB 级文件全量 md5 在 exfat 上要读 3 小时，不划算。
   ```bash
   dd if="FILE" iflag=skip_bytes,count_bytes bs=1M skip=$off count=4194304 | md5sum
   ```

## 三个真实坑

- **`e2fsck -fy` 会把崩溃瞬间在写的文件清零成 0 字节**，而 rsync 早就报过“传输成功”。
  实测 27 个文件变 0 字节，且 mtime 仍是 2007 年（rsync 已设过 mtime），rsync 后续 `--files-from` 也不会重传。
  → 只有第 1 层的 size diff 能抓出来；修法是按差异清单重推，再逐个 md5 验证。
- **`dd bs=1 skip=N` 逐字节跳过**，5 GB 偏移会卡死。必须 `iflag=skip_bytes,count_bytes bs=1M`。
- **`while read` 循环里的 `ssh` 会吃掉 stdin**，只跑第一个条目。加 `ssh -n`。

## 传输通道选择（实测）

| 通道 | 速率 | pi 单核 CPU |
|---|---|---|
| ssh 到 `pi0w`（解析成 Tailscale IP） | 0.03–0.5 MB/s 剧烈抖动 | `tailscaled` 63% + softirq 21% |
| **ssh 到 LAN IP** | **3.21 MB/s 稳定** | `tailscaled` 0%，`sy 63%`(FUSE+ext4) |
| **NFS4.2 到 LAN IP**（512MB 对照） | **3.11 MB/s** | `nfsd` 15.7% + `mergerfs` 9.4% |
| **ssh 到 LAN IP**（同一 512MB 对照） | **3.09 MB/s** | `sshd-session` ~18% + `mergerfs` ~3% |
| **NFS4.2 走有线 eth0**（256MB，默认参数） | **6.33 MB/s** | `mergerfs` 14.0s + `nfsd` 10.9s / 40s |
| **ssh 走有线 eth0**（同一 256MB） | 4.42 MB/s | — |

**结论：**
- 无线（LAN）上 NFS ≈ ssh，协议不是瓶颈；**换有线后 NFS 6.33 > ssh 4.42**，因为 WiFi 的 `kworker`+软中断原本吃掉约一半单核，有线把这部分还给了 nfsd/mergerfs。
- CPU 始终 99% 打满 → **天花板是 Pi Zero W 单核**，链路不是。
- `nconnect=4` 实测 **不如默认**（5.88 vs 6.33）——别默认它一定有收益。

**为什么 Tailscale 会塌**：主机名解析到 Tailscale IP 时，每个字节在单核上叠两层加密（WireGuard + ssh），吞吐掉到 1/10。核查 `ss -tnp | grep :22` 看对端是 `100.66.66.x` 还是 `192.168.x.x`；切换成本只是改一行目标地址 + 重启 rsync（`--partial` + `--files-from` 保证不重传）。

CPU 组成（无线传输中 `top` 采样）：USB+WiFi 的 `kworker` 28.9% / 软中断 22.4% / sshd-session 18.4% / mergerfs 2.6% / idle 0。换有线后这两块几乎消失，同一份数据从 3.11 涨到 6.33 MB/s。
**但别把网卡标称速率当答案**：AX88179 单独在总线上能跑 ~11 MB/s，经 mergerfs 落盘只有 6.33 MB/s —— 瓶颈从 `si` 转到了单核上的 nfsd + mergerfs。

## 客户端挂载：地址必须可预期

- **DHCP 地址会让挂载点随机失效**：pi0w 换成有线后 eth0 拿到 `192.168.1.232`（DHCP），而 x1 的 fstab 仍写着 wlan0 的 `192.168.1.78`。上电后不核查就等于等着某次重启后挂载失败。做法：`nmcli con mod <con> ipv4.method manual ipv4.addresses <ip>/24 ipv4.gateway <gw> ipv4.dns <dns>`（Raspberry Pi OS Bookworm 用 NetworkManager，`/etc/dhcpcd.conf` 里没有配置是正常的），改前先布一个 `sleep 120` 的自回滚网（ping 网关失败则退回 `ipv4.method auto`），避免把自己锁在门外。
- **同网段双网卡要看路由度量**：eth0 metric 100 / wlan0 metric 600 时才不会出现「用 A 地址连、回包从 B 发出」的 ARP 回源错乱；核查命令 `ip route get <client-ip>`，输出必须显示期望的 dev 和 src。
- **fstab 挂 NFS 必带 `soft,timeo=100,retrans=2`**：`hard` 默认值会让客户端在服务器掉线时把进程拖进 D 状态（不可 kill，只能重启客户端）。
- 改完 `/etc/fstab` 要 `systemctl daemon-reload` + 重启对应 `.automount`；`findmnt --verify --tab-file /etc/fstab` 能先查语法。

## 对照测速的正确做法

- 基座数据放在**快盘**（x1 本地 btrfs 512MB 随机数据），否则 exfat 源盘 1.4–4 MB/s 的读速会把两条通道都压平，测不出差异。
- 两组之间 `rm -rf` 目标目录 + `echo 3 > /proc/sys/vm/drop_caches`，保证写落盘、不吃 page cache。
- **不要用“传输结束后快照”统计 per-connection 进程 CPU**：`sshd-session` 在 rsync 返回时立刻退出，事后快照永远是 0.1s 这种假值。要在传输中途 `top -bn1` 采样。常驻进程（`nfsd`、`mergerfs`）用前后差值才可靠。
- 不要把 rsync 的 stderr 丢进 `/dev/null`：池根目录属 root，NFS 客户端（uid 1000）建目录会 `Permission denied`，静默重定向会让你看到 10240 MB/s 这种荒谬数字还以为在测速。
- 池根目录属 root：`rm -rf` 空目录也要父目录写权限，得 `sudo -n`。

## 关机 / 搬迁顺序（关键）

**先卸客户端，再关服务器。** 顺序反了会制造 D 态事故：

```bash
# 客户端侧
lsof +f -- /mnt/pi0w-pool          # 确认无句柄
sudo umount /mnt/pi0w-pool
sudo systemctl stop 'mnt-pi0w\x2dpool.automount'   # 必停，否则下次访问会尝试重挂
# 服务器侧
sudo poweroff
```

Pi 断电而客户端仍挂着时：挂载点变 stale，任何碰它的进程进 **D 状态**（`kill -9` 无效），只能等服务器回来或硬重启客户端。

## pi0w 现状（硬件 / 网络）

- 型号：Raspberry Pi Zero W Rev 1.1，单核 ARMv6，`vcgencmd get_throttled = 0x0`
- USB 链（经 Genesys Logic HUB）：DisplayLink USB-VGA + Innostor IS611 三盘读卡器 + **AX88179 千兆网卡（eth0 已存在，缺的只是网线）**
- 地址：`eth0`（有线）= **192.168.1.232 静态**（客户端 fstab 走这个）/ `wlan0` = 192.168.1.78（metric 600，备份路径）/ `tailscale0` = 100.66.66.78
- 导出：`/mnt/pool` → `192.168.1.0/24` 与 `100.66.66.0/24`，`rw,sync,no_subtree_check,no_root_squash,fsid=2`
- 换有线后 IP 会变：客户端 fstab 写死旧地址会失效 → 给 eth0 设静态或 DHCP 固定租约（已设为静态）；改用 Tailscale IP 会掉一个量级

## 通用脚本坑：`ssh -n` 吃掉 heredoc

`ssh -n host 'cat > /path' <<'PY' … PY` 会写出**空文件**：`-n` 把 stdin 接到 `/dev/null`，heredoc 内容根本没进去。远程部署脚本时：要么去掉 `-n`，要么本地 `write_file` 后 `scp`。
与上面的 `while read` 坑方向相反，别记混：**推送脚本内容时不能带 `-n`，读 stdin 的循环里必须带 `-n`**。

- **协议耐抖性也是选型项**：NFS 客户端在写路径过载时会进 D 态（`rpc_wait_bit_killable`）杀不掉，ssh 只是报错重试。所以“吞吐差不多”时：单机推数据选 ssh，多机共享才上 NFS。

## 危险动作提醒

- **禁止 `pkill -f '<脚本名>'`**：自己的 shell 命令行里含同样字符串，会把自己杀掉（实测两次 `-15`）。
  改用 PID：`pgrep -x rsync` 取 PID 后 `kill -TERM <pid>`；或用括号技巧 `pkill -f 'verify-big[f]iles.sh'`。
- 源盘在验收全过 + 用户明确点头之前，一个字节都不动。
