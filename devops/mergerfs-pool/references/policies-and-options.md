# mergerfs policies and mount options

Reference depth for `mergerfs-pool`. Everything here comes from the upstream `functions_categories_policies.md` and `options.md` docs, cross-checked against the version actually installed on the target host — the docs describe `latest`, and packaged releases lag.

## How a policy works

mergerfs groups POSIX functions into three categories, each with one policy:

| Category | Covers | Default |
|---|---|---|
| `action` | chmod, chown, truncate, utimens, setxattr … | `epall` |
| `create` | create, mkdir, mknod, symlink | **`pfrd`** |
| `search` | getattr, open, access, readdir … | `ff` |

A policy only *chooses branches*. It never moves data. Individual functions can be overridden with `func.<name>=<policy>`, but **options are evaluated in order**, so a later `category.*` setting overrides an earlier `func.*` one.

### Filtering (applies before the policy sorts anything)

- `search` policies filter nothing.
- `action` policies drop branches mounted read-only or tagged `RO`.
- `create` policies additionally drop branches tagged `NC` (no-create) **and any branch whose available space is below `minfreespace`**.
- If everything is filtered out the call fails with `EROFS` or `ENOSPC`.

That last bullet is why a small disk can stop accepting files while `df` still shows free space.

### Path preservation

Policies starting with `ep` (`epff`, `eplfs`, `eplus`, `epmfs`, `eprand`) only consider branches where the relative path already exists, and clone the directory onto whichever branch they pick. Non-`ep` policies consult every branch, which means **the same directory name can end up living on several branches** — reads still work, but a later `ls` sees the union and a `du` on one branch looks wrong.

## Full policy list

| Policy | Selects |
|---|---|
| `pfrd` | random branch, probability proportional to its share of total free space |
| `rand` | all candidates, then random — one branch |
| `mfs` | branch with the **most** free space |
| `ff` | first branch in mount order |
| `lfs` | branch with the **least** free space (i.e. the fullest disk) |
| `lup` | branch with the lowest *used percentage* |
| `lus` | branch with the least *used space* (absolute) |
| `all` | mkdir/mknod/symlink apply to all; create behaves like `ff` |
| `epmfs` | among branches holding the path, most free |
| `eplfs` | among branches holding the path, least free |
| `eplus` | among branches holding the path, least used space |
| `epff` | among branches holding the path, first in mount order |
| `eprand` | among branches holding the path, random |
| `eppfrd` | among branches holding the path, free-space-weighted random |
| `epall` | mkdir/mknod/symlink on all found; create behaves like `epff` |
| `msppfrd` | like `eppfrd`, but falls back to the parent directory on failure, up to the branch root |
| `mspmfs` | like `epmfs`, same parent-directory fallback |
| `msplfs` | like `eplfs`, same parent-directory fallback |
| `msplus` | like `eplus`, same parent-directory fallback |
| `newest` | the file/directory with the largest mtime |

## Choosing a create policy

| Goal | Create policy | Trade-off |
|---|---|---|
| Consume the smallest disk first | `lfs` | directories can straddle branches |
| Consume the smallest disk first, keep directories together | **`eplfs`** | none worth worrying about |
| Keep the emptiest disk in reserve | `mfs` / `epmfs` | small disks stay idle until big ones fill |
| Spread proportionally | `pfrd` (default) | placement not predictable or explainable |
| Deterministic, explainable | `ff` / `epff` | fills branch 1 completely before branch 2 |
| Balance by percentage used | `lup` | ignores absolute capacity |

### Measured placement on a mixed-size pool

Pool of 74.5 GiB + 149 GiB + 149 GiB, with the small disk holding 61 GiB free and each large disk 145 GiB free. Three 50–100 MiB files written per policy:

| Policy | Result |
|---|---|
| `epmfs` | two files on large disk A, one on large disk B, **small disk received nothing** |
| `lfs` | **all three files on the small disk** |
| `eplfs` | directory + three files, plus a later fourth file, **all on the small disk**, directory not cloned to other branches |

The `epmfs` row is the failure mode to watch for: the user asked for the small disk to be used, `df` looked healthy, and nothing went there.

### Why creating the directory on another branch does not divert writes

Pair that table with the `minfreespace` pitfall in `SKILL.md`: a saturated branch under an `ep*` policy makes one directory unwritable, and the intuitive repair — `mkdir` the same relative path on a roomier branch — only works for `epmfs`.

Measured on the same pool, after the small disk fell to 4.29 GB free (below a `minfreespace=4G`, which is 4,294,967,296 B) and the affected path was manually created on a 145 GB-free branch as well, so two branches held it:

| Policy | Branches holding the path | Where the next file landed |
|---|---|---|
| `eplfs` | small + large | the **small, saturated** branch — it picks the least free of the candidates |
| `epmfs` | small + large | the **large** branch |
| `eplfs` | none (staging cleared) | the fullest branch globally — `lfs` fallback |
| `epmfs` | none | the emptiest branch globally — `mfs` fallback |

The bottom two rows are the decisive part: `epmfs` is the only create policy that reaches the empty branch in **both** states, and `eplfs` reaches the saturated one in both. `moveonenospc` does not rescue the `eplfs` case — it relocates a file that has already failed with ENOSPC, so the retry lands elsewhere while the next new file restarts the cycle on the pinned branch.

Diagnose in bytes, not rounded units — `df -h` rendered that branch as a comfortable "4.0G" while `df -B1 --output=avail` showed it 856 KB short of the threshold.

## Mount options that matter, by group

### Branch and mountpoint

| Option | Default | Note |
|---|---|---|
| `branches` | — | colon-delimited list |
| `mountpoint` | — | |
| `fsname` | derived from branch list | **resolved against the working directory** — `cd /` first |
| `config` | — | path to a `key=val` file, `#` comments |
| `branches-mount-timeout` | 0 | seconds to wait at startup for branches to be real mounts |
| `branches-mount-timeout-fail` | false | exit instead of continuing when that timeout expires |
| `lazy-umount-mountpoint` | false | lazy-unmount the mountpoint before mounting (live upgrades) |

### Space and write failure

| Option | Default | Note |
|---|---|---|
| `minfreespace` | **4G** | a branch below this is no longer a create candidate |
| `moveonenospc` | `pfrd` | on ENOSPC/EDQUOT, relocate the file to another branch and retry |
| `statfs` | `base` | `full` restricts `statfs` to branches holding the path |
| `statfs-ignore` | `none` | `ro`/`nc` to exclude read-only or no-create branches from the total |

### inode and links

| Option | Default | Note |
|---|---|---|
| `inodecalc` | `hybrid-hash` | how inodes are synthesised; matters for NFS and dedupe tools |
| `link-cow` | false | copy-on-open for files with link count > 1 |
| `link-exdev` | unset | emulate cross-branch link with a symlink |
| `rename-exdev` | unset | emulate cross-branch rename with a symlink |
| `ignorepponrename` | false | rename ignores path preservation and stays on the source branch |

### Caching and IO

| Option | Default | Note |
|---|---|---|
| `cache.files` | **off** | `off`/`partial`/`full`/`auto-full`/`per-process`. Keep `off` on low-RAM hosts |
| `cache.entry` | 1 s | name-lookup cache |
| `cache.attr` | 1 s | attribute cache |
| `cache.negative-entry` | 0 s | negative lookup cache — the cause of transient ENOENT on NFS clients |
| `cache.statfs` | 0 s | |
| `cache.writeback` | false | kernel writeback; incompatible with `passthrough.io` |
| `dropcacheonclose` | false | recommended when `cache.files` is not `off` |
| `direct-io-allow-mmap` | true | Linux ≥ 6.6: keep mmap working with page cache disabled |
| `parallel-direct-writes` | true | Linux ≥ 6.2 |
| `passthrough.io` | `off` | requires mergerfs ≥ 2.41, kernel ≥ 6.9, and root |
| `passthrough.max-stack-depth` | 1 | 2 allows stacking mergerfs on another fs |
| `readahead` | 0 KB | |
| `async-read` | true | |
| `flush-on-close` | `opened-for-write` | relevant when writing through to a network fs |
| `fuse-msg-size` | 1M | max pages per FUSE message |

### Threads and scheduling

| Option | Default | Note |
|---|---|---|
| `read-thread-count` | 0 (auto by core count) | on a single-core host, more threads usually lowers throughput |
| `process-thread-count` | -1 (disabled) | separate processing pool |
| `process-thread-queue-depth` | 2 | |
| `pin-threads` | unset | |
| `scheduling-priority` | -10 | |
| `proxy-ioprio` | false | |

### Permissions and security

| Option | Default | Note |
|---|---|---|
| `xattr` | `passthrough` | `noattr`/`nosys` to hide or disable |
| `posix-acl` | false | |
| `security-capability` | true | |
| `kernel-permissions-check` | true | the FUSE `default_permissions` flag |
| `allow-idmap` | true | |

### Network export

| Option | Default | Note |
|---|---|---|
| `export-support` | **true** | marks the fs as NFS-exportable |
| `nfsopenhack` | `off` | `git`/`all` works around create-then-chmod-to-readonly failures |
| `never-forget-nodes` | false | upstream: only needed when exporting over NFS; guards against stale handles |

### Everything else

| Option | Default | Note |
|---|---|---|
| `symlinkify` / `symlinkify-timeout` | false / 3600 | present old read-only files as symlinks |
| `follow-symlinks` | `never` | `directory`/`regular`/`all` resolves symlinks into targets |
| `nullrw` | false | no-op reads/writes, for benchmarking the filesystem layer |
| `debug` / `log.file` | false / stderr | FUSE message trace |

## Two accounting rules that cause real mistakes

1. **mergerfs policies read `f_bavail` (blocks available to unprivileged users); `df` reads `f_bfree`.** On ext4 with a 5% reserve the two differ by gigabytes, so a branch "under `minfreespace`" per mergerfs may look comfortably free in `df`. Never compare the two.
2. **Only the branch's base mount point is measured**, not nested mounts inside it. A bind-mount or loop-device under a branch does not contribute its free space to policy decisions.

## Filesystem notes relevant to SnapRAID

- **Data disks**: ext4 and XFS are the recommended choices on Linux; Btrfs/ZFS are supported and additionally allow snapshots. The FAT family is explicitly discouraged upstream — duplicate-inode reports, which is exactly what SnapRAID's change detection depends on.
- **Parity disks**: the parity lives in one enormous file, so the filesystem must handle huge files and `fallocate`. ext4 is fine up to 16 TB; format it with `-m 0 -T largefile4` because there is nothing but that one file on it. NTFS cannot be used for parity on Linux for lack of `fallocate`.
- **SnapRAID does not require mergerfs, and mergerfs does not require SnapRAID** — they only compose well. A pool can be built and evaluated on its own first.

## Checking capabilities rather than assuming them

Before recommending a feature, confirm the installed build supports it:

```bash
mergerfs --version
```

Packaged releases lag upstream by a wide margin — Debian trixie ships 2.40.2, which predates `passthrough.io` (2.41) by more than a year. An option that the online docs describe may simply not exist in the binary, and it fails at mount time with `fuse: unknown option` rather than at any earlier point.
