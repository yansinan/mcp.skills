---
name: mergerfs-pool
description: "Build, persist, and NFS-export a mergerfs disk pool."
version: 1.3.0
author: hermes-x1tablet
license: MIT
tags: [mergerfs, storage-pool, jbod, nfs, ext4, snapraid]
metadata:
  hermes:
    tags: [mergerfs, storage-pool, jbod, nfs, ext4, snapraid]
    related_skills: [removable-media-inspection, hdd-usb-bad-sector-triage, server-disk-reclaim]
---

# mergerfs pool

Turn several independent disks into one merged mount point with mergerfs, choose where new files land on purpose, make it survive reboot, and export it over NFS to other hosts.

Device-level steps below are privileged operations performed as root on the pool host. They are stated as tool + flags so the sequence and the reasoning survive; adapt the invocation to the host.

## When to Use

- "Combine all these disks into one big storage area", JBOD/NAS out of spare drives.
- Changing where new files land — fill the small disk first, spread evenly, keep a directory on one disk.
- Adding or removing a branch, or replacing a failed disk.
- Exporting a pool over NFS (or planning Samba on top of it).
- Mounting that export on a workstation, or a client that reports `Stale file handle` / a `d?????????` mountpoint.
- **Ingesting an existing dataset into the pool** — tens of GB and tens of thousands of files coming from a client's USB disk over NFS: planning numbers, a resumable loop, verification before the source is deleted. See `references/bulk-ingest-over-nfs.md`.
- Planning SnapRAID alongside mergerfs — the parity/data filesystem constraints apply before anything is formatted.
- A branch vanished from the bus, the pool went read-only, or every process touching it is stuck in `D` — triage the USB bridge before touching the filesystems. See `references/usb-bridge-wedge-recovery.md`.

## Always-on rules

1. **Every branch must be a POSIX filesystem.** ext4 / xfs / btrfs / f2fs / zfs. exFAT and NTFS are mountable but break hardlinks, symlinks, xattr, ownership and case sensitivity — the decision table and measurements live in the `removable-media-inspection` skill, under its filesystem-suitability reference. When the user refuses to reformat, propose mixed branches (ext4 for permission-sensitive data, exFAT for large media) instead of insisting.
2. **One partition per disk, whole disk.** SnapRAID treats one disk = one filesystem, and mergerfs treats one mount = one branch. Leave ~1–2 MiB unallocated at the tail of old drives — that is where the backup partition table lives on fragile platters.
3. **Mount branches by `LABEL=` or `UUID=`, never by device letter.** Letters reshuffle the moment another disk joins the same controller; an fstab naming a raw device mounts the wrong disk — or a stale one — after any hardware change.
4. **State the write-placement policy explicitly.** The mergerfs 2.x default `category.create` is `pfrd` (random, weighted by free space) — rarely what a user means by "use my disks".
5. **Prove the mount happened before writing a single byte.** A mergerfs mount that fails leaves the mountpoint as an ordinary directory on the parent filesystem, and the next write quietly fills the root disk. Gate every write on `mountpoint -q` or on `/proc/mounts`.
6. **After any remount, confirm exactly one mergerfs layer.** `grep -c ' <mountpoint> ' /proc/mounts` must print 1. A second `mount -a` stacks a new FUSE layer on a mount that never released, and everything after that is measured against the wrong filesystem.
7. **Measure mergerfs' own overhead before tuning mergerfs.** Compare raw-branch throughput against through-pool throughput at the same file size. If the gap is ~10–13% (typical), no mergerfs option will move the needle — the limit is the USB link, the NIC, or the CPU, and the honest answer is a hardware recommendation.
8. **Damaged filesystems are read-only until the user approves any write.** Triage first with the read-only tools — `e2fsck` in no-write mode, a `ro,noload` mount, `tune2fs -l`, `blkid`. Any operation that repairs metadata in place, creates a filesystem or rewrites the partition table is a write: propose it as an option list with time and risk, then run only after the user picks one. State plainly when the ingest source is still intact and mounted read-only — that is what makes a repair-vs-rebuild choice safe to offer at all.
9. **Release the client mount before the export host is powered off, in that order.** `umount` on the client, then `systemctl stop` its `…automount` unit, and only then `poweroff` the server. A client still mounted when the server vanishes goes `stale`: anything touching the path lands in `D`, `kill -9` does not clear it, and only the server coming back or a client reboot recovers it. Stopping the automount is the half everyone forgets — without it the next access tries to remount the dead server.
10. **An export client must address the server by an address that cannot change.** A DHCP-assigned IP works until the lease or the reboot, then every mount on the client fails while both ends look healthy. Pin it (static lease on the host, reservation on the router) and put that same address in the client's fstab — verify with `ip route get <client-ip>` that the reply source is the interface you expect when the host is dual-homed.

## Procedure

### 1. Prepare each branch as its own filesystem

Inventory the disk first — load `removable-media-inspection` and prove it holds nothing the user needs before erasing anything. Then, per disk, three tools in this order:

| Step | Tool | Key flags / geometry | Why |
|---|---|---|---|
| Clear old signatures | `wipefs` | `-a` against the whole disk | Removes a stale `55 aa` / exFAT / NTFS magic that makes later tools report the wrong type |
| One partition, MBR | `sfdisk` | `--wipe always --label dos`, geometry `,,L` (start 2048, rest of disk, type 83) | 1 MiB aligned; MBR keeps away from the fragile GPT backup table at the tail |
| Filesystem | `mke2fs` | `-t ext4 -m 1 -L <LABEL> -F` | `-m 1` returns ~4 GiB of the default 5% reserve on a 150 GiB disk |

Use `-m 0 -T largefile4` instead of `-m 1` if the disk is destined to be a SnapRAID **parity** disk — parity is one enormous file and the SnapRAID FAQ specifies both options for that case.

Verify by writing, remounting, and re-reading, not by `df` alone: digest a ~1 GiB random file, unmount, mount again by label, recompute the digest, and compare. Then check the kernel log for `I/O error` / `medium error` since the mount — a clean run is the evidence that the branch is usable.

### 2. Mount the branches by label

```fstab
LABEL=POOL80G   /mnt/pool80g   ext4   defaults,noatime,nofail,x-systemd.device-timeout=90   0 2
LABEL=POOL160G  /mnt/pool160g  ext4   defaults,noatime,nofail,x-systemd.device-timeout=90   0 2
```

`nofail` keeps the host bootable with a disk unplugged; `noatime` removes a write per read on a pool several clients will read.

**Set `x-systemd.device-timeout=90`, not the 10s that looks reasonable.** A USB-bridged reader enumerates its disks one at a time over several seconds — three drives on one bridge were not all attached until 17.5s into boot. With a 10s timeout systemd gives up on the device unit, every `mnt-*.mount` fails with `result 'dependency'`, and `nfs-server` fails with it. `nofail` only stops that from blocking boot — it does **not** retry, so the pool silently stays unmounted and the mountpoint degrades to a directory on the root filesystem. Verify persistence with an actual reboot, never from the fstab text alone.

### 3. Pick the write-placement policy on purpose

The policy decides which branch a **new** file or directory lands on. Short version:

| What the user asked for | Policy |
|---|---|
| "Fill the small disk first" / "use up the oldest disk" | `lfs`, or `eplfs` to also keep a directory on one branch |
| "Spread across disks" / "use the emptiest" | `mfs`, or `epmfs` to also keep a directory on one branch |
| Deterministic, first branch wins | `ff` / `epff` |
| mergerfs 2.x default | `pfrd` (random, free-space weighted) |

**`lfs` means least FREE space — i.e. the fullest disk.** The naming reads backwards from the goal but is correct: it keeps feeding whichever disk is closest to full, so a small disk is consumed before a large one. The `ep*` prefix adds path preservation: only branches where the relative directory already exists are considered, so one directory never straddles two disks. For a pool of mixed sizes, `eplfs` is usually the right answer.

Full policy list, every mount option with its default, and the measured placement behaviour: `references/policies-and-options.md`.

### 4. Mount the pool and prove the policy works

Invoke `mergerfs` as root with the branch list colon-separated, then the mountpoint:

```
-o allow_other,use_ino,fsname=pool,category.create=eplfs,\
   minfreespace=4G,moveonenospc=true,cache.files=off
/mnt/pool80g:/mnt/pool160g:/mnt/pool160s  /mnt/pool
```

Run it from `/` — `fsname` is resolved against the working directory (see pitfalls).

Do not trust the policy, measure where files actually landed: write three ~50 MiB random files through the pool, then list each branch directory directly and report which branch each file is on. That distribution IS the evidence for the policy choice — present it as a table rather than asserting the policy works.

### 5. Persist across reboot

```fstab
/mnt/pool80g:/mnt/pool160g:/mnt/pool160s  /mnt/pool  fuse.mergerfs  allow_other,use_ino,fsname=pool,category.create=eplfs,minfreespace=4G,moveonenospc=true,cache.files=off,nofail,x-systemd.requires-mounts-for=/mnt/pool80g,x-systemd.requires-mounts-for=/mnt/pool160g,x-systemd.requires-mounts-for=/mnt/pool160s  0 0
```

`x-systemd.requires-mounts-for=` per branch is what forces the branches to mount first; without it the pool can mount over empty mountpoints. Follow with `systemctl daemon-reload`, then prove persistence by a full teardown and rebuild:

1. release the NFS export first (`exportfs -u '*' <mount>`), otherwise unmount reports `target is busy`;
2. unmount the pool, repeating until `/proc/mounts` shows none;
3. `mount -a`, then `grep -c ' /mnt/pool ' /proc/mounts` — must be 1.

`findmnt --verify` emits "fuse.mergerfs seems unsupported by the current kernel" and "unreachable source" for a mergerfs line — it inspects `/proc/filesystems`, where a userspace FUSE type never appears. Both are expected; a clean `mount -a` is the real check.

### 6. Export over NFS

Install `nfs-kernel-server`, then in `/etc/exports` list **each subnet explicitly**:

```
/mnt/pool 192.168.1.0/24(rw,sync,no_subtree_check,no_root_squash,fsid=2) \
          100.66.66.0/24(rw,sync,no_subtree_check,no_root_squash,fsid=2)
```

Then `exportfs -ra` and read the effective options back with `exportfs -v`.

- mergerfs needs `allow_other` and `use_ino` for a usable export; `export-support` already defaults to true.
- Include the **tailnet** subnet alongside the LAN one when clients reach the host over Tailscale — a request arriving on `tailscale0` carries the tailnet source address and is refused by a LAN-only list.
- **The pool root belongs to root and is mode 755, so ordinary users cannot create anything at its top level.** Make one shared directory under the pool and give it to the uid:gid a client will actually connect as, with mode 2775. The setgid bit makes files created inside inherit the group, which is what keeps a family share writable by everyone in it. Check `id` on **both** hosts and match the numeric ids rather than assuming 1000.
- That shared directory should live on a single branch — `eplfs` keeps its contents there, which is what you want.

### 7. Verify end to end from a client

Mount the export on the client with `nfs4`, then measure both directions:

- **write**: place a 100 MiB file into the mounted share and note the reported rate;
- **read**: drop the page cache first (write `3` to `/proc/sys/vm/drop_caches` as root), then read the file back to the null device and note the rate.

Without dropping caches the read number is page cache, not the network — a "3 GB/s read over Wi-Fi" is the tell.

The server may cap `rsize`/`wsize` below what was requested; read the negotiated values from `mount | grep <mountpoint>`. Do not chase this while a wireless link is the real bottleneck.

For integrity rather than throughput, use rclone with **plain paths**:

```bash
rclone copy  "$SRC" /mnt/client-pool/share/rclonetest --stats=0
rclone check "$SRC" /mnt/client-pool/share/rclonetest --checksum
echo $?   # 0 = every file matched
```

`local:` is treated as a remote name and fails with `didn't find section in config file ("local")`; a bare path is the local backend. And read `$?` from `rclone` itself, not from a pipeline that ends in `tail`.

### 8. Mount the export on a client — automount, never a boot-time mount

On an interactive workstation the export is not a disk; it is a disk that can vanish while the user is working. Mount it so that a missing server is an error, not a freeze:

```fstab
server:/export  /mnt/pool  nfs4  soft,timeo=100,retrans=2,vers=4.2,_netdev,nofail,x-systemd.automount,x-systemd.idle-timeout=600,x-systemd.mount-timeout=30  0 0
```

| Option | Why it is there |
|---|---|
| `soft,timeo=100,retrans=2` | `hard` is the default and retries forever, so a pool host that goes away freezes every process touching the mount instead of returning an error. Failing after ~20 s is long enough for a slow LAN and short enough not to wedge the desktop. |
| `x-systemd.automount` | Nothing mounts until something touches the path, so boot never waits on the server — and when the server is down the access *errors* instead of leaving an empty mountpoint that mergerfs/rsync would happily write into. |
| `x-systemd.idle-timeout=600` | Releases the mount after 10 minutes idle, so the next access re-mounts from scratch. **This is what self-heals `Stale file handle` after the server reboots or its export is rebuilt:** the client no longer holds a file handle across the server's lifetime. |
| `_netdev`, `nofail` | Ordering after the network, and a missing server does not block boot. |

**Verify the automount without rebooting.** A reboot is not needed to prove the unit works:

1. `systemctl daemon-reload`, then `systemctl list-unit-files 'mnt-*'` — the `…automount` and `…mount` units must now exist.
2. Unmount any hand-made mount on that path (see the busy-mount pitfall) and `systemctl start` the automount unit.
3. Before touching the path, `systemctl show <unit> -p SubState` reads `waiting` and `mount | grep <mountpoint>` shows only the `autofs` placeholder. That is the correct pre-access state — do not "fix" it.
4. `ls <mountpoint>` then triggers the real mount. Re-check `mount`, `df`, and a write/read round trip.

Unit names escape `-` as `\x2d`: `/mnt/pool-test` becomes `mnt-pool\x2dtest.automount`. Quote it in the shell.

**Renaming the mountpoint later.** Sweep every reference to the old path first: fstab, `/etc/systemd/system/*.service` and any `*.service.d/*.conf` (the path hides in `Environment=` lines), `systemctl --user` units, crontab, and the project directories. Scope that grep — `grep -rln` across a home directory full of caches and logs runs past the 180 s command budget without finishing, so name the directories and exclude `.git`, `node_modules`, `.cache` and logs. A stale path left in a service's `Environment=` does not fail loudly: it recreates the old directory on the parent filesystem and writes there.

Editing fstab alone is also not enough — the old generated unit is still loaded and keeps the old path alive. In order: `systemctl stop` the old `…automount` unit, `umount -l` whatever sits on the old path, edit fstab, `mkdir` the new path, `systemctl daemon-reload` (systemd regenerates the units from fstab and warns the old unit file changed on disk — that warning is expected), `systemctl start` the new escaped unit, `ls` the new path to trigger it, then `rmdir` the old directory. Removing the stale empty directory matters: it is an ordinary directory on the parent filesystem, so anything that later writes to the old path fills the root disk.

Verify with `findmnt -T <newpath>`, `df`, a read of an existing file, **and a write into a subdirectory the connecting user actually owns**. A write test at the pool root fails `Permission denied` (root:root 755) and a write in a saturated staging directory fails `ENOSPC`; either reads as "the rename broke the share" when both are pre-existing pool facts. Pick a directory the job itself writes to, and check it before blaming the rename.

**Renaming the host that exports the pool.** Clients address the export by the IP in their own fstab and the kernel NFS client never consults the server's hostname, so renaming a live pool host does not disturb established mounts or an in-progress write. Split the work by what it restarts:

| Safe while clients are writing | Never while clients are writing |
|---|---|
| `hostnamectl set-hostname <new>`, then the `127.0.1.1` line in `/etc/hosts` | `systemctl restart nfs-kernel-server` |
| `systemctl restart smbd nmbd avahi-daemon` — SMB drops only if a session exists, so check `ss -tn state established '( sport = :445 or sport = :139 )'` first | anything that unmounts or remounts the pool, including the generated `mnt-<escaped>.mount` unit |
| `tailscale set --hostname=<new>` then `restart tailscaled` — the node keeps its `100.x` address and only its DNS name changes; LAN traffic to the export never traverses it | a reboot |

Samba only needs that restart when `smb.conf` leaves `netbios name` at its `%h` default; a hardcoded name has to be edited instead. Verify the new name with `hostname` and `hostname -f` — the `-f` form also proves the `/etc/hosts` line is right, and a wrong one costs ~5 s on every later `sudo`.

To swap two hosts' names, transit through a temporary one — `A→Atmp`, `B→A`, `Atmp→B` — so no moment has two hosts answering to the same name (otherwise avahi logs `Host name conflict` and rebinds one as `<name>-2`). Address every command by IP throughout; never let the renaming task depend on the name it is changing.

Prove an in-progress transfer survived by its process pattern: a writer that spawns one process per file (an `rclone copyto` loop) is healthy when the PID keeps changing across the rename, while a single long-lived writer must show the *same* PID unchanged. Report that chain as the evidence rather than asserting the job was unaffected.

## Pitfalls

- **Moving the exported path leaves live clients with `Stale file handle`.** Rewriting `/etc/exports` from an old path to the pool's real path does not migrate anyone: a client still mounted on `server:/oldpath` holds a file handle NFSv4 can no longer resolve, `ls` fails with `Stale file handle`, and `ls -la` of the parent shows that mountpoint as `d????????? ? ? ?` while `mount` still reports healthy options. The fix is client-side — `umount -l` the stale mount, then remount from the path the server exports now. Before changing an export path, find which hosts are still mounted on the old one, and treat an export path as a permanent identifier once a client has it in fstab. A client mounted with `x-systemd.automount,x-systemd.idle-timeout=` never holds a handle across the server's lifetime, so it avoids the permanent version of this — see step 8.
- **`nofail` + a short `x-systemd.device-timeout` = a pool that never mounts and writes into the root filesystem.** The reboot test is the only way to catch it; `mount -a` by hand always succeeds because the disks are already up by then. 90s covers a slow USB bridge.
- **A failed mergerfs mount silently writes to the root filesystem.** When `mergerfs` exits non-zero (bad option, missing branch) the mountpoint stays an ordinary directory on the parent fs, so the next write reports a plausible-looking MB/s that is actually the boot disk. Any throughput number taken without confirming `mountpoint -q` is invalid — say so and re-measure rather than reporting it.
- **`fsname` is resolved against the current working directory.** `fsname=pool` set while the shell sits in a home directory makes `mount` display `/<home>/pool`, colliding with any real path of that name and confusing later diagnosis. `cd /` before mounting; `/proc/mounts` is the authoritative view.
- **`mount -a` stacks a second FUSE layer on a mount that never released.** An NFS export holds the pool open, so unmount returns `target is busy` and a later `mount -a` puts a new mergerfs on top of the old one. The sequence that actually clears it: release the export → unmount repeatedly while watching `/proc/mounts` → kill any leftover `mergerfs` processes → single mount. Verify the layer count is 1 before benchmarking anything.
- **The process list can show `mergerfs` instances with no matching mount.** Killing only what `mount` reports leaves orphans holding branches; clear by PID and re-check both the process list and `/proc/mounts`.
- **`lfs` and `mfs` are easy to swap by accident.** `lfs` = least free = fills the fullest disk; `mfs` = most free = keeps pushing onto the emptiest. Getting this backwards silently defeats a "fill the small disk first" request, and the only way to catch it is the post-write placement check.
- **A branch below `minfreespace` drops out of create candidates with no message — and under an `ep*` policy that can make a whole directory permanently unwritable.** Default is 4G; `df` also uses `f_bfree` while mergerfs policies use `f_bavail`, so the two legitimately disagree on ext4 — never compare them directly. The bad case: `eplfs`/`epmfs` only consider branches where the relative directory already exists, so a directory that lives on one branch is pinned to that branch. When that branch drops below `minfreespace`, every branch is filtered out and the write fails `ENOSPC` while `df` on the pool still reports hundreds of GB free — and NFS clients see `No space left on device` on a path that worked yesterday. Diagnose in bytes, never rounded units: `df -B1 --output=avail <branch>` against the option's byte value (`4G` = 4,294,967,296, so a branch that `df -h` renders as "4.0G" can be 856 KB short and excluded), then `[ -d <branch>/<relpath> ]` on every branch to confirm the path exists on only one. Prove the pool itself is healthy by creating a fresh directory at the pool root as root and reporting which branch it lands on. Fix depends on the policy, and getting it backwards wastes an experiment: under **`eplfs`**, `mkdir`ing the same relative path on a roomier branch does **not** divert writes — it selects the *least* free of the branches holding the path, so the saturated branch wins the election again. The `eplfs` cure is to relocate the directory itself: `mv` it onto the roomy branch and `rmdir` the empty copy on the saturated branch, so exactly one branch still holds the path (host-local move, no round trip through the client — a 1 GiB / 1,300-file staging tree moved in seconds) — writes then resume on the roomy branch. Under **`epmfs`** it does divert them, and `epmfs` is moreover the only create policy that still reaches the empty branch when no branch holds the path at all (`ep*` degrades to its non-`ep` twin: `epmfs`→`mfs` emptiest, `eplfs`→`lfs` fullest). `moveonenospc` does not rescue the `eplfs` case either — it only relocates a file that has already failed. Lowering `minfreespace` restores writes but merely postpones the same wall. All three are fstab changes needing a remount: Debian/Raspbian ship no `mergerfs-tools`, so there is no `mergerfs.ctl` live tweak to reach for — schedule the window when no client is writing. Measured placement for each combination: `references/policies-and-options.md`.
- **`passthrough.io` is unavailable on older packaging and is usually not worth chasing.** It needs mergerfs ≥ 2.41, kernel ≥ 6.9, and mergerfs running as root; Debian trixie ships 2.40.2 and rejects the option with `fuse: unknown option`. Check `mergerfs --version` before offering it, and if mergerfs' own overhead is already ~10%, upgrading buys about one MB/s — fix the link instead.
- **`cache.files` should stay `off` on a low-RAM host.** Page caching through FUSE doubles the RAM held for the same data and upstream documents it as on average *slower*; on Linux ≥ 6.6 mmap still works without it. A pool host with ~400 MB RAM has no room for the alternative.
- **A directory created server-side can read as missing on the NFS client for a second.** The kernel caches the parent listing including negative entries, so `ls` and even a file creation right after a server-side directory creation can fail `No such file or directory` while the very next operation succeeds. Retry, or address the file directly — do not conclude the share is broken or re-create the directory.
- **A localhost self-test of an export fails by design when exports are subnet-scoped.** Mounting `127.0.0.1:/mnt/pool` returns `access denied by server` because loopback is not in the subnet list; test through the host's own LAN address instead. That is the exports file working, not a misconfiguration.
- **`umount` reports `device is busy` because a shell is parked inside the mountpoint.** On a workstation the holder is usually the user's own terminal, not a service: `fuser -vm <mountpoint>` and a sweep of `/proc/*/cwd` name it. Never kill that shell — `umount -l` detaches the mount from the namespace and leaves the session intact; tell the user to `cd` out and back in so the automount re-arms.
- **`find` over a USB-bridged multi-disk reader times out.** Walking a few GB of small files through one shared 480 Mb/s bridge can exceed a 5-minute command budget. Survey with targeted `ls -A <dir>` on the directories that matter and reserve full `find`/`du` sweeps for when the user explicitly wants counts.
- **A wedged USB bridge looks like several unrelated failures at once.** One `reset high-speed USB device` loop produces `emergency_ro` remounts, `lost async page write` entries, `ext4_read_inode_bitmap` errors, permanently stuck `usb-storage` + `jbd2/sdX1-8` threads, and hung `tune2fs`/`umount`. Do not "fix" each symptom — one bridge caused all of them. Diagnose before mutating: `dmesg | grep -E 'reset high-speed|I/O error'`, then `ps -eo pid,stat,comm | awk '$2 ~ /D/'`.
- **`lsblk -o … | grep '^sd'` hides every partition.** Child rows carry tree glyphs (`└─sda1`), so the filter keeps only whole-disk lines and a healthy set reads as "no partitions found" — enough to chase a phantom enumeration failure for minutes. For machine checks use `lsblk -rno NAME,SIZE,FSTYPE,LABEL` or `/proc/partitions`: partitions show there even while `blkid` still cannot name the filesystem.
- **A client-side NFS mount that vanishes mid-copy writes into the local root filesystem.** After a server reboot or an automount idle-timeout race, the path degrades to an ordinary directory and `rsync` keeps writing "successfully" onto the system disk. The proof is `df -h <mountpoint>` naming the parent device (e.g. the LVM root) instead of the export; confirm with `findmnt -T <path> -o SOURCE,FSTYPE`. Stop, remove what landed locally so a later run cannot resume into it, remount, restart — `--partial-dir` restores the rest.
- **`du -sb` over a mounted export is not a progress meter.** Across ~70k files one `du -sb` can exceed a five-minute budget, and inside `$(...)` its failure is silent — an empty string that reporters print as `0 bytes`. `bytes=0` next to a non-zero `files=` means the stat failed, never "nothing copied". Use `df -B1 --output=used` deltas plus a sampler appending `bytes= files=` every 10 minutes, and derive ETA from consecutive samples rather than a one-off `dd`.
- **Order a "no errors" claim by kernel uptime, not by `grep -c`.** `dmesg` is a ring buffer that still holds failures from disks that were pulled hours earlier; a bare `grep -c 'I/O error'` reported 3 hits that had nothing to do with the running job. Only count entries whose `[seconds]` exceed `uptime_now − (now − job_start)`; otherwise the report is either a false alarm or, worse, a stale-data clean bill of health.
- **`pkill -f '<pattern>'` matches the shell that issues it.** The wrapper's own command line contains the pattern, so `pkill -f 'rsync -a'` kills its own caller (observed: exit -15 with no output at all). Use a bracket class — `pkill -f '[r]sync -a'` — or kill by the PIDs `pgrep` returned.
- **A long copy launched straight from a freshly written script exits 126.** Scripts created by write tools land at mode 644, so `./copy-loop.sh` fails `Permission denied` and reads as "the process was killed on start". Launch with `bash <script>` (or `chmod +x` first). The harness also refuses `nohup`/`setsid` wrappers — use its tracked background runner with persist-on-release so the job outlives the session.

## Pooling a remote branch (NFS) alongside local disks

mergerfs will accept an NFS mount as a branch, and measured overhead is negligible (20 MiB write: 2.2 MB/s direct NFS vs 2.5 MB/s through mergerfs). That is the only good news. Before agreeing to it on someone's primary workstation, run these checks:

- **An NFS branch that unmounts silently redirects writes to the root filesystem.** Lazy-unmount the branch while the pool is mounted and the branch path becomes an ordinary directory on the parent filesystem; mergerfs reports no error and writes proceed at full local disk speed into the system disk. This is the same failure mode as a pool that never mounted, except it happens hours after boot. A local-vs-NFS branch reachable at 155 MB/s vs 2 MB/s makes the wrong destination look *faster*, which hides it completely.
- **`mfs` sends writes to the remote branch.** The pool's free space includes the remote filesystem, so `mfs` prefers it over a smaller local disk: measured 2.3 MB/s instead of 83.8 MB/s on the same pool — a 36× swing decided purely by policy. `lfs` picks the locally-fullest branch instead, but then a *full* remote branch is the one that gets avoided, so the choice has to be made per deployment and verified by writing a file and locating it on the branches.
- **A `hard` NFS mount turns a remote outage into a client freeze**, not an error. Use `soft,timeo=100,retrans=2` if the branch is going to be attached to an interactive machine, and add `x-systemd.automount` so a missing server does not stall boot.
- **`statfs` reports the sum across branches**, so a client can see hundreds of GB "free" that are all behind a 2 MB/s link. Never size a job from `df` on a mixed local/remote pool.

Given the above, the honest recommendation for a workstation is usually not to merge: keep the network share at its own mountpoint and either sync on a schedule or move the disks into the workstation where a local branch can run at full speed.

## USB bridge health and disk spindown

A pool on USB-attached disks fails at the bridge far more often than at the filesystem. Two facts to establish before blaming a disk:

1. **Drives park themselves with no host configuration at all.** An empty `/etc/hdparm.conf`, no systemd unit, `power/control=on` on the storage device, and `hdparm -B` reading `off` do **not** mean the platters keep turning. Spinning disks carry their own idle timer in firmware. Read the actual state with `hdparm -C`; on this host two of three branches sat in `standby` while every piece of host config said "no power management".
2. **Never wake a parked disk by reading its raw block device while the filesystem is mounted read-write.** On a marginal bridge the spin-up transition is exactly what wedges the shared USB stack. If you must prove the disk wakes, read a file through the mounted filesystem — or accept the uncertainty. A raw `dd if=/dev/sdX` probe is not worth the outage.

When the bridge does wedge, the symptoms are unmistakable and the instinctive fixes all make it worse — the full triage and recovery sequence is in `references/usb-bridge-wedge-recovery.md`. The one-line version: **physical power cycle, 20 seconds, nothing else.**

**Check for a distro udev helper hanging before you blame the disk.** Debian's `/lib/udev/rules.d/85-hdparm.rules` runs `hdparm -B254 /dev/sdX` on every block-device `add`, and on a disk that is not answering that call sits in `D` forever — the udev worker blocks, `blkid` can no longer read any label, so the branches appear as bare devices and the pool never mounts. Masking `hdparm.service` does nothing (Debian has no such unit); override the rule with a comment-only `/etc/udev/rules.d/85-hdparm.rules` and reload the rules. Mechanism and verification: `references/usb-bridge-wedge-recovery.md`.

**Verify which USB driver is actually loaded before trusting `config.txt`.** On a Pi Zero the two host-mode switches conflict: `otg_mode=1` forces the legacy `dwc_otg` driver and silently overrides `dtoverlay=dwc2,dr_mode=host`, so the modern `dwc2` never loads. Check `ls /sys/module/ | grep dwc` and the driver named in the kernel's reset messages (`using dwc_otg` vs `using dwc2`) rather than reading the config file. `dwc_otg` is the one that locks up under storage load.

**A USB NIC's interface name and static IP follow the dongle, not the host.** Raspbian ships `/etc/systemd/network/73-usb-net-by-mac.link`, which names USB Ethernet adapters deterministically from their MAC, and NetworkManager profiles typically bind `interface-name=eth0`. Moving the whole USB topology (hub + adapter + disk bridge) onto a different board therefore keeps `eth0` and the address already recorded in clients' fstab — a board swap does not necessarily change the client-facing address. Read the `.link` file and each profile's `interface-name=` before predicting which address a relocated host will answer on, instead of assuming the IP moves with the hardware.

## Free CPU before buying hardware

On a single-core pool host, look for an audio/desktop stack left over from the machine's previous life. On a Pi Zero W converted from AirPlay receiver, `pipewire` + `pipewire-pulse` ran as **user** units under `dr` and burned ~19% of the only core; disabling `shairport-sync` alone changed nothing because it is a separate stack. Disabling both raised CPU idle 60.9% → 91.0% and moved throughput +14% write / +11% read — no purchase required. Check with `systemctl --user is-enabled pipewire` as the owning user, and `mask` the units (not just `disable`) when the distro ships them enabled in **global** scope, which `disable` in user scope does not override.

## Support files

- `references/usb-bridge-wedge-recovery.md` — signature of a wedged USB storage bridge, the fixes that make it worse, the physical power-cycle recovery, and the post-recovery `fsck` order.
- `references/policies-and-options.md` — every merge policy and mount option with its default, the "which one to choose" decision table, and the measured placement behaviour of `epmfs` vs `lfs` vs `eplfs` on a mixed-size pool.
- `references/bulk-ingest-over-nfs.md` — moving an existing dataset into the pool over NFS: sizing, honest rate measurement, physical-move-vs-network decision, the resumable loop, and verification before deleting the source.
- `templates/resumable-copy-loop.sh` — the loop to copy and adapt: retry budget, `--partial-dir`, fstype gate, progress sampler, and the log markers a status script parses.
- `references/bulk-move-verification.md` — proving a finished bulk move actually landed: the three verification layers, channel throughput measured wireless vs wired vs Tailscale, client-mount addressing, shutdown ordering, and the `ssh -n` vs heredoc trap.
