---
name: mergerfs-pool
description: "Build, persist, and NFS-export a mergerfs disk pool."
version: 1.0.0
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
- Planning SnapRAID alongside mergerfs — the parity/data filesystem constraints apply before anything is formatted.

## Always-on rules

1. **Every branch must be a POSIX filesystem.** ext4 / xfs / btrfs / f2fs / zfs. exFAT and NTFS are mountable but break hardlinks, symlinks, xattr, ownership and case sensitivity — the decision table and measurements live in the `removable-media-inspection` skill, under its filesystem-suitability reference. When the user refuses to reformat, propose mixed branches (ext4 for permission-sensitive data, exFAT for large media) instead of insisting.
2. **One partition per disk, whole disk.** SnapRAID treats one disk = one filesystem, and mergerfs treats one mount = one branch. Leave ~1–2 MiB unallocated at the tail of old drives — that is where the backup partition table lives on fragile platters.
3. **Mount branches by `LABEL=` or `UUID=`, never by device letter.** Letters reshuffle the moment another disk joins the same controller; an fstab naming a raw device mounts the wrong disk — or a stale one — after any hardware change.
4. **State the write-placement policy explicitly.** The mergerfs 2.x default `category.create` is `pfrd` (random, weighted by free space) — rarely what a user means by "use my disks".
5. **Prove the mount happened before writing a single byte.** A mergerfs mount that fails leaves the mountpoint as an ordinary directory on the parent filesystem, and the next write quietly fills the root disk. Gate every write on `mountpoint -q` or on `/proc/mounts`.
6. **After any remount, confirm exactly one mergerfs layer.** `grep -c ' <mountpoint> ' /proc/mounts` must print 1. A second `mount -a` stacks a new FUSE layer on a mount that never released, and everything after that is measured against the wrong filesystem.
7. **Measure mergerfs' own overhead before tuning mergerfs.** Compare raw-branch throughput against through-pool throughput at the same file size. If the gap is ~10–13% (typical), no mergerfs option will move the needle — the limit is the USB link, the NIC, or the CPU, and the honest answer is a hardware recommendation.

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
LABEL=POOL80G   /mnt/pool80g   ext4   defaults,noatime,nofail,x-systemd.device-timeout=10   0 2
LABEL=POOL160G  /mnt/pool160g  ext4   defaults,noatime,nofail,x-systemd.device-timeout=10   0 2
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

## Pitfalls

- **Moving the exported path leaves live clients with `Stale file handle`.** Rewriting `/etc/exports` from an old path to the pool's real path does not migrate anyone: a client still mounted on `server:/oldpath` holds a file handle NFSv4 can no longer resolve, `ls` fails with `Stale file handle`, and `ls -la` of the parent shows that mountpoint as `d????????? ? ? ?` while `mount` still reports healthy options. The fix is client-side — `umount -l` the stale mount, then remount from the path the server exports now. Before changing an export path, find which hosts are still mounted on the old one, and treat an export path as a permanent identifier once a client has it in fstab.
- **`nofail` + a short `x-systemd.device-timeout` = a pool that never mounts and writes into the root filesystem.** The reboot test is the only way to catch it; `mount -a` by hand always succeeds because the disks are already up by then. 90s covers a slow USB bridge.
- **A failed mergerfs mount silently writes to the root filesystem.** When `mergerfs` exits non-zero (bad option, missing branch) the mountpoint stays an ordinary directory on the parent fs, so the next write reports a plausible-looking MB/s that is actually the boot disk. Any throughput number taken without confirming `mountpoint -q` is invalid — say so and re-measure rather than reporting it.
- **`fsname` is resolved against the current working directory.** `fsname=pool` set while the shell sits in a home directory makes `mount` display `/<home>/pool`, colliding with any real path of that name and confusing later diagnosis. `cd /` before mounting; `/proc/mounts` is the authoritative view.
- **`mount -a` stacks a second FUSE layer on a mount that never released.** An NFS export holds the pool open, so unmount returns `target is busy` and a later `mount -a` puts a new mergerfs on top of the old one. The sequence that actually clears it: release the export → unmount repeatedly while watching `/proc/mounts` → kill any leftover `mergerfs` processes → single mount. Verify the layer count is 1 before benchmarking anything.
- **The process list can show `mergerfs` instances with no matching mount.** Killing only what `mount` reports leaves orphans holding branches; clear by PID and re-check both the process list and `/proc/mounts`.
- **`lfs` and `mfs` are easy to swap by accident.** `lfs` = least free = fills the fullest disk; `mfs` = most free = keeps pushing onto the emptiest. Getting this backwards silently defeats a "fill the small disk first" request, and the only way to catch it is the post-write placement check.
- **A branch below `minfreespace` drops out of create candidates with no message.** Default is 4G; a small disk that stops receiving files while `df` still shows free space is hitting this filter, not a bug. `df` also uses `f_bfree` while mergerfs policies use `f_bavail`, so the two legitimately disagree on ext4 — never compare them directly.
- **`passthrough.io` is unavailable on older packaging and is usually not worth chasing.** It needs mergerfs ≥ 2.41, kernel ≥ 6.9, and mergerfs running as root; Debian trixie ships 2.40.2 and rejects the option with `fuse: unknown option`. Check `mergerfs --version` before offering it, and if mergerfs' own overhead is already ~10%, upgrading buys about one MB/s — fix the link instead.
- **`cache.files` should stay `off` on a low-RAM host.** Page caching through FUSE doubles the RAM held for the same data and upstream documents it as on average *slower*; on Linux ≥ 6.6 mmap still works without it. A pool host with ~400 MB RAM has no room for the alternative.
- **A directory created server-side can read as missing on the NFS client for a second.** The kernel caches the parent listing including negative entries, so `ls` and even a file creation right after a server-side directory creation can fail `No such file or directory` while the very next operation succeeds. Retry, or address the file directly — do not conclude the share is broken or re-create the directory.
- **A localhost self-test of an export fails by design when exports are subnet-scoped.** Mounting `127.0.0.1:/mnt/pool` returns `access denied by server` because loopback is not in the subnet list; test through the host's own LAN address instead. That is the exports file working, not a misconfiguration.
- **`find` over a USB-bridged multi-disk reader times out.** Walking a few GB of small files through one shared 480 Mb/s bridge can exceed a 5-minute command budget. Survey with targeted `ls -A <dir>` on the directories that matter and reserve full `find`/`du` sweeps for when the user explicitly wants counts.

### 8. Pooling a remote branch (NFS) alongside local disks

mergerfs will accept an NFS mount as a branch, and measured overhead is negligible (20 MiB write: 2.2 MB/s direct NFS vs 2.5 MB/s through mergerfs). That is the only good news. Before agreeing to it on someone's primary workstation, run these checks:

- **An NFS branch that unmounts silently redirects writes to the root filesystem.** Lazy-unmount the branch while the pool is mounted and the branch path becomes an ordinary directory on the parent filesystem; mergerfs reports no error and writes proceed at full local disk speed into the system disk. This is the same failure mode as a pool that never mounted, except it happens hours after boot. A local-vs-NFS branch reachable at 155 MB/s vs 2 MB/s makes the wrong destination look *faster*, which hides it completely.
- **`mfs` sends writes to the remote branch.** The pool's free space includes the remote filesystem, so `mfs` prefers it over a smaller local disk: measured 2.3 MB/s instead of 83.8 MB/s on the same pool — a 36× swing decided purely by policy. `lfs` picks the locally-fullest branch instead, but then a *full* remote branch is the one that gets avoided, so the choice has to be made per deployment and verified by writing a file and locating it on the branches.
- **A `hard` NFS mount turns a remote outage into a client freeze**, not an error. Use `soft,timeo=100,retrans=2` if the branch is going to be attached to an interactive machine, and add `x-systemd.automount` so a missing server does not stall boot.
- **`statfs` reports the sum across branches**, so a client can see hundreds of GB "free" that are all behind a 2 MB/s link. Never size a job from `df` on a mixed local/remote pool.

Given the above, the honest recommendation for a workstation is usually not to merge: keep the network share at its own mountpoint and either sync on a schedule or move the disks into the workstation where a local branch can run at full speed.

## Support files

- `references/policies-and-options.md` — every merge policy and mount option with its default, the "which one to choose" decision table, and the measured placement behaviour of `epmfs` vs `lfs` vs `eplfs` on a mixed-size pool.
## Free CPU before buying hardware

On a single-core pool host, look for an audio/desktop stack left over from the machine's previous life. On a Pi Zero W converted from AirPlay receiver, `pipewire` + `pipewire-pulse` ran as **user** units under `dr` and burned ~19% of the only core; disabling `shairport-sync` alone changed nothing because it is a separate stack. Disabling both raised CPU idle 60.9% → 91.0% and moved throughput +14% write / +11% read — no purchase required. Check with `systemctl --user is-enabled pipewire` as the owning user, and `mask` the units (not just `disable`) when the distro ships them enabled in **global** scope, which `disable` in user scope does not override.
