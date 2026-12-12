#!/usr/bin/env bash
# Attribute spend in a TIME WINDOW to the actual caller (user_agent), not to the api_key.
#
# Why: one gateway key routinely fronts several callers (agent, CLI harness, probe script,
# memory service). api_key and model_group only give their SUM. The caller identity is in
# LiteLLM_SpendLogs.metadata->>'user_agent'. Bucketing by hour is what separates
# "one service misbehaving" from "three unrelated workloads in different hours".
#
# Run ON THE GATEWAY HOST.
#
# Usage: audit-spend_window_by_caller.sh <start_utc> <end_utc> [utc_offset_hours]
#   start/end   bare UTC timestamps matching startTime's storage form, e.g.
#                 '2026-12-11 16:00:00'         (this is 2026-12-12 00:00 at UTC+8)
#   utc_offset  hours to ADD for local display (default 8 -> Asia/Shanghai)
#
#   Local 09:00-12:00 at UTC+8  ->  pass  '2026-12-12 01:00:00' '2026-12-12 04:00:00'
#
# Requires LITELLM_MASTER_KEY? No -- this script reads only the spend log, no HTTP.
#   LITELLM_DB_CONTAINER default litellm_db
#   LITELLM_DB_USER      default from the DB container's POSTGRES_USER, else llmproxy
#   LITELLM_DB_NAME      default litellm

set -euo pipefail

START="${1:-}"
END="${2:-}"
OFFSET="${3:-8}"

if [ -z "$START" ] || [ -z "$END" ]; then
  echo "Usage: $0 <start_utc 'YYYY-MM-DD HH:MM:SS'> <end_utc> [utc_offset_hours]" >&2
  exit 2
fi

# Both are interpolated into SQL -- allow only the timestamp shape and an integer offset.
case "$START" in (*[!0-9:-]*) echo "ERROR: start_utc looks malformed." >&2; exit 2;; esac
case "$END"   in (*[!0-9:-]*) echo "ERROR: end_utc looks malformed." >&2; exit 2;; esac
case "$OFFSET" in (''|*[!0-9-]*) echo "ERROR: utc_offset must be an integer." >&2; exit 2;; esac

DB_CONTAINER="${LITELLM_DB_CONTAINER:-litellm_db}"
DB_NAME="${LITELLM_DB_NAME:-litellm}"

DB_USER="${LITELLM_DB_USER:-}"
if [ -z "$DB_USER" ]; then
  DB_USER="$(docker inspect "$DB_CONTAINER" \
    --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
    | sed -n 's/^POSTGRES_USER=//p' | head -1)"
fi
DB_USER="${DB_USER:-llmproxy}"

TMPDIR_LOCAL="${LITELLM_TMPDIR:-${HOME}/.cache/hermes-model-audit}"
mkdir -p "$TMPDIR_LOCAL"
SQL_FILE="$(mktemp "${TMPDIR_LOCAL}/window-XXXXXX.sql")"
trap 'rm -f "$SQL_FILE"' EXIT

cat > "$SQL_FILE" <<SQL
\echo '=== 0. window sanity (db now vs local now) ==='
select now() as db_now_utc, now() + interval '${OFFSET} hours' as local_now;

\echo ''
\echo '=== 1. by caller (user_agent) -- WHO ==='
select coalesce(left(s."metadata"->>'user_agent', 48), '(none)') as caller,
       count(*) calls, sum(s."total_tokens") tok,
       round(sum(s."spend")::numeric,4) spend
from "LiteLLM_SpendLogs" s
where s."startTime" >= '${START}' and s."startTime" < '${END}'
group by 1 order by tok desc nulls last;

\echo ''
\echo '=== 2. by key (entry point) ==='
select coalesce(k.key_alias,'(unknown)') as who, left(s."api_key",12) kp,
       count(*) calls, sum(s."total_tokens") tok, round(sum(s."spend")::numeric,4) spend
from "LiteLLM_SpendLogs" s
left join "LiteLLM_VerificationToken" k on s."api_key" = k.token
where s."startTime" >= '${START}' and s."startTime" < '${END}'
group by 1,2 order by tok desc nulls last;

\echo ''
\echo '=== 3. by alias + upstream ==='
select coalesce("model_group",'(none)') grp, "model",
       count(*) calls, sum("total_tokens") tok, round(sum("spend")::numeric,4) spend
from "LiteLLM_SpendLogs"
where "startTime" >= '${START}' and "startTime" < '${END}'
group by 1,2 order by tok desc nulls last limit 20;

\echo ''
\echo '=== 4. hour x caller -- the time sequence (local time) ==='
select to_char("startTime" + interval '${OFFSET} hours','HH24:00') local_hour,
       coalesce(left("metadata"->>'user_agent',24),'(none)') caller,
       count(*) calls, sum("total_tokens") tok, round(sum("spend")::numeric,4) spend
from "LiteLLM_SpendLogs"
where "startTime" >= '${START}' and "startTime" < '${END}'
group by 1,2 having sum("total_tokens") > 0 or sum("spend") > 0
order by 1, 4 desc;

\echo ''
\echo '=== 5. total (excludes zero-token passthrough noise) ==='
select count(*) calls, sum("total_tokens") tok, round(sum("spend")::numeric,4) spend
from "LiteLLM_SpendLogs"
where "startTime" >= '${START}' and "startTime" < '${END}'
  and "total_tokens" > 0;
SQL

docker cp "$SQL_FILE" "$DB_CONTAINER:/tmp/spend_window_by_caller.sql" >/dev/null
docker exec "$DB_CONTAINER" \
  psql -U "$DB_USER" -d "$DB_NAME" -f /tmp/spend_window_by_caller.sql
docker exec "$DB_CONTAINER" rm -f /tmp/spend_window_by_caller.sql

echo
echo "startTime is a bare UTC timestamp: pass UTC bounds, add the offset only for display."
echo "Row '=== 0 ===' confirms the two clocks; if local_now is off, your offset is wrong."
echo "Rows with total_tokens=0 (call_type=pass_through_endpoint) are probe traffic, not spend."
