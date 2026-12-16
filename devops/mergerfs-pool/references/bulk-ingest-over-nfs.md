# Ingesting an existing dataset into the pool over NFS

Use this when a client machine holds a real dataset (tens of GB, tens of thousands of files) on a USB disk and the goal is to land it in the pool, then delete the source **only after** verification passes.

## 1. Size the job, and separate bytes from file count

```bash
cd <src> && du -sb --exclude='.rsync-partial' --exclude='\$RECYCLE.BIN' \
  --exclude='System Volume Information' --exclude='.Spotlight-V100' --exclude='.fseventsd' .
find . -mindepth 1 -type f ! -path './\$RECYCLE.BIN/*' ! -path './.Spotlight-V100/*' | wc -l
```

- Report **bytes and file count separately**. On a Wi-Fi pool host the file count is what sets the schedule, not the byte total: ~58 GB in 74k files ran at 0.8–1.3 MB/s where the same link did 2.6 MB/s on a 200 MiB sequential write.
- On an exFAT source, `$RECYCLE.BIN`, `System Volume Information`, `.Spotlight-V100` and `.fseventsd` are filesystem bookkeeping, not user data (here ~180 MB of the 64 GB used). Exclude them and say so in the report.
- Mount the source **read-only** (`mount -t exfat -o ro,uid=<uid>,gid=<gid>`) so no step of the job can alter the original.

## 2. Measure the route twice before promising a window

Write a 200 MiB file into the destination with `oflag=direct`, note the rate; then read it back with `iflag=direct` and note that rate (pipe through `wc -c`, or read `dd`'s own stderr summary). Delete the probe file afterwards.

Then take a **180-second real rsync sample** of the actual tree and compute the rate from it. That number — not the sequential probe — is the one to quote; it is typically 2–3× worse because of per-file round trips.

Try one larger block size, then stop: a Raspberry Pi `nfs-kernel-server` negotiates `rsize/wsize=65536` even when 1 MiB is requested, so `-o wsize=1048576` buys nothing. Read the negotiated values back and move on.

## 3. Decide physical move vs network, with the arithmetic

If the pool host has a free USB port and the link is the bottleneck, carrying the disk over is an order of magnitude faster — 58 GB at ~25 MB/s is under an hour versus 16–24 hours at 1 MB/s. **Offer that explicitly with the numbers**; a day-long transfer is a decision the user should make knowingly, not something to quietly start.

If they still choose the network, run it with the resumable loop below and report ETA from measured samples.

## 4. Run it as a resumable loop, not a bare rsync

Use `templates/resumable-copy-loop.sh`. What makes it survivable over a flaky link:

- retry budget with a wait between attempts (`rsync` exit 24 = "some source files vanished" is a success, not a failure);
- `--partial --partial-dir=.rsync-partial` so a killed attempt resumes instead of restarting;
- an fstype gate (`EXPECT_FSTYPE=nfs4`) that aborts instead of writing into a plain directory when the mount is missing;
- a sampler appending `bytes= files=` every 10 minutes;
- stable log markers `LOOP_START` / `ATTEMPT=n START` / `ATTEMPT=n RSYNC_EXIT=n` / `RETRY_IN_…` / `LOOP_DONE rc= bytes= files=` so a status script parses state instead of guessing.

Launch it as tracked background work with persist-on-release: the job must outlive the chat session, and a killed session must not orphan a half-written tree.

## 5. Progress and ETA without hammering the mount

- `df -B1 --output=used <mount>` deltas are cheap; `du -sb` across 70k files over NFS is minutes-slow and times out status scripts.
- `bytes=0` with a non-zero `files=` in a sample means the stat failed — check `findmnt -T <path>` immediately. If `df` names the parent filesystem, the mount is gone and the path is now an ordinary directory (see the SKILL.md pitfall).
- A status script that shells out to the pool host over SSH needs timeouts on every call, or one hung mount blocks the whole report.

## 6. Verify before deleting the source

Cheap-to-expensive, in this order:

1. **counts + total bytes** on both sides (excluding junk dirs on the source side);
2. **metadata diff**: `rsync -an --itemize-changes <src>/ <dst>/` — a non-empty list is drift, and it costs no data read;
3. **md5 sample**: a random handful plus the largest files; for anything huge hash head and tail chunks rather than the whole file;
4. **kernel log for the job window only** (uptime-filtered), plus `df` to confirm the pool still has headroom.

A full checksum read-back over NFS is often not affordable — at ~1.4 MB/s reading 58 GB back is another ~12 hours. Say that explicitly in the report instead of implying the data was verified byte-for-byte.

**Deletion is a separate step with its own gate.** Keep it out of the copy script; do it only after the verification block is shown, and prefer asking once more before erasing the last copy of someone's data.

## 7. Report cadence

For multi-hour jobs, schedule a status briefing (cron, `deliver=inbox`) that runs a status script and translates its output. Keep the judgement inside the script — see `hermes-cron-job-maintenance` for the delivery and script-path constraints — so the same numbers mean the same thing every six hours.
