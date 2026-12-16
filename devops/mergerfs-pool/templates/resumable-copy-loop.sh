#!/bin/bash
# Resumable bulk copy into a pool mount. Copy this file, adapt the defaults, run with: bash copy-loop.sh
# Keep the log markers intact — status scripts and cron jobs parse them.
#
#   SRC=/mnt/usb/dataset DST=/mnt/pool/dataset EXPECT_FSTYPE=nfs4 bash copy-loop.sh
set -u

SRC=${SRC:?set SRC to the source directory}
DST=${DST:?set DST to the destination directory}
LOGDIR=${LOGDIR:-$(dirname "$(readlink -f "$0")")}
LOG="$LOGDIR/rsync.log"
PROG="$LOGDIR/progress.log"
MAX_ATTEMPTS=${MAX_ATTEMPTS:-30}
RETRY_WAIT=${RETRY_WAIT:-120}
SAMPLE_EVERY=${SAMPLE_EVERY:-600}
# Space-separated rsync --exclude flags; intentionally unquoted at use site.
EXCLUDES=${EXCLUDES:---exclude='$RECYCLE.BIN/' --exclude='System Volume Information/' --exclude='.Spotlight-V100/' --exclude='.fseventsd/'}

log() { echo "$(date -Is) $*" >> "$LOG"; }

# Gate: never write into a plain directory when the destination should be a mount.
if [ -n "${EXPECT_FSTYPE:-}" ]; then
  fst=$(findmnt -n -o FSTYPE -T "$DST" 2>/dev/null)
  if [ "$fst" != "$EXPECT_FSTYPE" ]; then
    log "ABORT dst_fstype=${fst:-none} expected=$EXPECT_FSTYPE dst=$DST"
    exit 2
  fi
fi

log "LOOP_START src=$SRC dst=$DST"

# Out-of-band progress samples: bytes via du (may fail), files via find.
(
  while true; do
    b=$(du -sb --exclude=.rsync-partial "$DST" 2>/dev/null | cut -f1)
    n=$(find "$DST" -type f ! -path '*/.rsync-partial/*' 2>/dev/null | wc -l)
    echo "$(date -Is) bytes=${b:-0} files=${n:-0}" >> "$PROG"
    sleep "$SAMPLE_EVERY"
  done
) & MON=$!

rc=1
for i in $(seq 1 "$MAX_ATTEMPTS"); do
  log "ATTEMPT=$i START"
  # shellcheck disable=SC2086  # EXCLUDES is a flag list on purpose
  rsync -a --partial --partial-dir=.rsync-partial $EXCLUDES "$SRC"/ "$DST"/ >> "$LOG" 2>&1
  rc=$?
  log "ATTEMPT=$i RSYNC_EXIT=$rc"
  # 0 = done; 24 = source files vanished mid-run (expected on a live source)
  if [ "$rc" -eq 0 ] || [ "$rc" -eq 24 ]; then break; fi
  log "RETRY_IN_${RETRY_WAIT}s"
  sleep "$RETRY_WAIT"
  # A retry after a vanished mount is pointless: re-check before continuing.
  if [ -n "${EXPECT_FSTYPE:-}" ]; then
    fst=$(findmnt -n -o FSTYPE -T "$DST" 2>/dev/null)
    [ "$fst" = "$EXPECT_FSTYPE" ] || { log "ABORT dst_fstype=${fst:-none} after retry"; break; }
  fi
done

kill "$MON" 2>/dev/null
log "LOOP_DONE rc=$rc bytes=$(du -sb --exclude=.rsync-partial "$DST" 2>/dev/null | cut -f1) files=$(find "$DST" -type f ! -path '*/.rsync-partial/*' 2>/dev/null | wc -l)"
