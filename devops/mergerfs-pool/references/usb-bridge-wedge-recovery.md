# Recovering a wedged USB storage bridge

A pool of USB disks behind one bridge can fail as a unit. The filesystem messages are noise; the bridge is the fault. Recognise it fast, do not poke it, and escalate straight to a power cycle.

## Signature

All of these appear together, produced by one fault:

```
usb 1-1: reset high-speed USB device number 2 using dwc_otg   # repeating every ~35-40s, forever
I/O error, dev sdb, sector N op 0x1:(WRITE) -> Buffer I/O error on dev sdb1, lost async page write
ext4_read_inode_bitmap: Cannot read inode bitmap / unable to read itable block
```

Confirm with:

```bash
sudo dmesg | grep -cE 'reset high-speed'                        # >1 and still rising = looping
ps -eo pid,stat,comm | awk '$2 ~ /D/'                            # usb-storage + jbd2/sdX1-8 stuck is the tell
mount | grep <branch>                                            # ext4 may have self-remounted emergency_ro
```

`emergency_ro` and `lost async page write` mean ext4 protected itself from further writes. It does **not** mean the data is gone — but that branch needs a check before it is trusted again.

### The boot-time variant (looks nothing like the above)

When the bridge wedges while the pool host is booting, the symptom is not a busy pool but a pool that **never appears**:

```bash
systemctl is-active mnt-pool.mount nfs-server     # both: inactive
lsblk -o NAME,FSTYPE,LABEL                        # branches show size but no FSTYPE/LABEL
ps -eo pid,stat,etime,comm | awk '$2 ~ /D/'       # fsck, udev-worker, usb-storage stuck in D
```

`fsck` sitting in `D` for ten minutes is the whole story: systemd waits on the branch's device unit, every `mnt-*.mount` fails, `nfs-server` never starts, and a client sees the export vanish mid-job. "No FSTYPE" on a branch is **not** evidence the filesystem was destroyed — it is a `blkid` read that timed out at the superblock (`I/O error … sector 2048`). Read-only `e2fsck -n` after the power cycle is the whole response; treating the branch as lost storage is exactly the expensive mistake.

### The distro udev `hdparm` helper turns a flaky bridge into an unmountable boot

If the branches show sizes but no FSTYPE/LABEL **and** `ps` lists `hdparm` in `D`, the block is not the disk:

```
/lib/udev/rules.d/85-hdparm.rules → /usr/lib/udev/hdparm
  → /usr/lib/pm-utils/power.d/95hdparm-apm resume → hdparm -B254 /dev/sdX   [D state, never returns]
```

Every USB reset re-adds the device, udev re-runs the helper on that `add` event, the helper hangs again — the resets and the udev block feed each other, and `blkid`, `mount` and `fsck` all queue behind it. Recognise it by the combination: disks listed with no FSTYPE/LABEL, load average several times the core count, and `hdparm` + `usb-storage` + `udev-worker` in `D`.

`systemctl mask hdparm.service` is a dead end — Debian ships no such unit, so the mask lands on nothing (`Unit hdparm.service does not exist, proceeding anyway`) and the hang continues. The hook is the udev rule.

The fix is a comment-only override file carrying the **same filename** under `/etc/udev/rules.d/` — udev treats a same-named file in `/etc` as replacing the packaged one. Create `/etc/udev/rules.d/85-hdparm.rules` (as root) whose entire content is:

```
# override: udev hdparm helper wedges on unresponsive USB disks
```

Then reload the rules (`udevadm control --reload`) and verify with `udevadm test /sys/block/sda 2>&1 | grep -i hdparm` — the expected output is `Skipping overridden file '/usr/lib/udev/rules.d/85-hdparm.rules'` plus `Reading rules file: /etc/udev/rules.d/85-hdparm.rules`. The override applies to every later device event without a reboot. Already-stuck `hdparm` processes cannot be killed (`D` state) — the reboot clears those. Disabling the helper costs nothing on these hosts: spindown is firmware-driven anyway (see the SKILL.md spindown section), so the helper was never doing anything useful. Delete the override file to restore the packaged behaviour.

A hung storage stack also takes unrelated tooling down with it: any plugin or status script that stats mount points will block, and every tool call routed through such a hook fails with `plugin … timed out or is still running`. That is one wedged mount, not N broken tools — stop retrying, and hand the user the three commands above.

Freeze first: `umount -l` the branches (lazy, so it cannot hang on a dead device) and stop the exporter (`exportfs -u '*'`, `systemctl stop nfs-server`) so no client keeps pushing writes into a half-dead pool.

## What does NOT fix it

Each of these was tried and each left the pool in a worse state — fewer visible LUNs, then none:

| Attempt | Result |
|---|---|
| SCSI rescan `echo "- - -" > /sys/class/scsi_host/host0/scan` | LUN set reshuffles; disks appear and disappear between calls |
| `authorized` toggle 0→1 on `/sys/bus/usb/devices/N-M/` | Eventually `echo: I/O error` and every disk disappears |
| `systemctl reboot` | Clears the stuck kernel threads but **not** the bridge state: 1 of 3 LUNs enumerated |
| Unbind/rebind `usb-storage` | Hangs behind the same `D`-state thread |

Do not run these in sequence hoping one lands. Every attempt costs another enumeration churn and risks a disk being written under a shifted device letter.

## What does fix it

**Physically power cycle the reader.** Unplug its USB cable or its power supply, wait **20 seconds** (five is not enough — the bridge needs its capacitors drained), replug. This is the only intervention observed to restore all LUNs.

The Pi's own supply is not usually the cause: check `vcgencmd get_throttled` — `throttled=0x0` with a healthy `measure_temp` means no undervoltage was ever recorded, which points at the bridge or the controller, not the PSU.

## After it comes back

1. Confirm all LUNs enumerated: `lsblk -o NAME,SIZE,LABEL,MOUNTPOINT`. Match by **LABEL**, not by letter — the bridge re-numbers LUNs between resets.
2. **`e2fsck -n` every branch that logged I/O errors, before mounting anything.** A branch left `emergency_ro`, or one that reported lost async writes, may still mount — which is exactly how a repairable metadata problem becomes a lost directory. `tune2fs -l <dev> | grep 'Filesystem state'` tells you dirty/clean; `e2fsck -n` (read-only, writes nothing) tells you how bad:

   | `e2fsck -n` output | Meaning | Next |
   |---|---|---|
   | clean pass with inode/block counts | untouched | mount it |
   | `Filesystem still has errors`, counts still printed | metadata inconsistent, superblock readable | repair with `-f -y`, then re-check |
   | `The journal superblock is corrupt … Cannot proceed with file system check` | journal damaged by the outage | repair rebuilds the journal; inspect read-only first |

   **Inspect a damaged branch without changing it:** mount it `-o ro,noload`. `noload` skips journal replay — the only way to see the tree when the journal is unusable. Whatever it shows is the lower bound of what survived.

   **Map which branch actually holds the job's data before choosing repair vs rebuild.** With `eplfs`/`lfs` new files concentrate on the least-free branch, so the branch whose journal is corrupt may hold none of the work: a per-branch `find "<inspect>/<target-dir>" -type f | wc -l` settles it. Healing one branch in minutes beats re-ingesting everything overnight.

   **LABEL + UUID match against the pre-incident inventory is the evidence the superblock survived** — `blkid` returning the same UUIDs it did before the outage means the filesystem is damaged, not destroyed. Record LABEL/UUID per branch when the pool is built so this comparison is available later.
3. Mount branches, then confirm one layer: `grep -c ' <mountpoint> ' /proc/mounts` must print 1.
4. Re-export (`exportfs -ra`, `systemctl start nfs-server`) and verify from a client before declaring the pool healthy.

## Driver conflict on Pi-class hosts

Config can name two mutually exclusive host-mode drivers. On a Pi Zero:

```
/boot/firmware/config.txt
  otg_mode=1                     # forces legacy dwc_otg
  dtoverlay=dwc2,dr_mode=host    # would load modern dwc2
```

The legacy line wins and `dwc2` is never loaded, yet both lines look correct when skimmed. Verify with `ls /sys/module/ | grep dwc` and by the driver named in the reset messages. Keep only `dtoverlay=dwc2,dr_mode=host` to get the modern driver. (Switching the driver is the principled fix for repeated resets; it is untested on this host — treat it as a hypothesis to evaluate, not a proven repair.)

## Probe hygiene when driving these checks over SSH

Every step here runs as a remote heredoc, and quoting errors cost real time by burning a long timeout instead of failing fast:

- `sed "s/^/  $path: /"` breaks the moment `$path` contains `/` (`unknown option to 's'`). Use a different delimiter (`s#^#  #`) or drop sed and `printf`.
- Nested quotes inside `awk '... "..." ...'` in a quoted heredoc are the other repeat offender. Prefer a small `st()`/`info()` shell function over inline awk on each line.
- Wrap every remote command in `timeout`: on a wedged device a plain `tune2fs`/`umount` blocks forever and swallows the whole command budget.
- **A killed probe leaves a live `D`-state process behind.** `timeout 60 ssh … mount /dev/sdX1 …` returns, but the remote `mount` stays stuck and keeps the branch claimed — later mounts stack on it and fail for reasons unrelated to a real holder. Count probes before running one, and treat a reboot as the way to clear them rather than adding more.
