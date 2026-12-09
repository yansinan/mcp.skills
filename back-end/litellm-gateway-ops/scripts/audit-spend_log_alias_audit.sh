#!/usr/bin/env bash
# Audit which upstream model actually serves each gateway alias.
#
# Run ON THE GATEWAY HOST. Two halves:
#   1. GET /model/info  -> deployments the running router actually holds per alias
#   2. LiteLLM_SpendLogs -> alias/upstream call counts + last seen (what really served traffic)
#
# Usage: spend_log_alias_audit.sh [days] [alias_pattern]
#   days          look-back window for the spend log (default 3)
#   alias_pattern SQL LIKE pattern on model_group (default '%')
#
# Requires LITELLM_MASTER_KEY in the environment. The gateway env file holds it quoted;
# export it there first, e.g.
#   export LITELLM_MASTER_KEY=$(grep '^LITELLM_MASTER_KEY=' <gateway-env-file> | cut -d= -f2- | tr -d '"'"'"' ')
#
# Env overrides:
#   LITELLM_BASE_URL   default http://127.0.0.1:4000
#   LITELLM_ENV_FILE   default <dir>/.env  (used only to locate the key if not exported)
#   LITELLM_DB_CONTAINER default litellm_db
#   LITELLM_DB_USER    default taken from the DB container's POSTGRES_USER
#   LITELLM_DB_NAME    default litellm

set -euo pipefail

DAYS="${1:-3}"
PATTERN="${2:-%}"

# Both are interpolated into the SQL below -- validate before they reach the query.
case "$DAYS" in (''|*[!0-9]*) echo "ERROR: days must be a positive integer." >&2; exit 2;; esac
[ "$DAYS" -gt 0 ] 2>/dev/null || { echo "ERROR: days must be a positive integer." >&2; exit 2; }
case "$PATTERN" in (*[!A-Za-z0-9_%.*-]*) echo "ERROR: alias_pattern may only contain A-Za-z0-9 _ % . * -" >&2; exit 2;; esac
BASE_URL="${LITELLM_BASE_URL:-http://127.0.0.1:4000}"
DB_CONTAINER="${LITELLM_DB_CONTAINER:-litellm_db}"
DB_NAME="${LITELLM_DB_NAME:-litellm}"

# --- master key -------------------------------------------------------------
if [ -z "${LITELLM_MASTER_KEY:-}" ] && [ -n "${LITELLM_ENV_FILE:-}" ]; then
  LITELLM_MASTER_KEY="$(grep '^LITELLM_MASTER_KEY=' "$LITELLM_ENV_FILE" \
    | cut -d= -f2- | tr -d "\"' ")"
fi
if [ -z "${LITELLM_MASTER_KEY:-}" ]; then
  echo "ERROR: set LITELLM_MASTER_KEY (or LITELLM_ENV_FILE) before running." >&2
  exit 2
fi

echo "=============================================================="
echo " PART 1  registered deployments (GET /model/info)  <- router truth"
echo "=============================================================="
python3 - "$BASE_URL" "$LITELLM_MASTER_KEY" <<'PY'
import json, sys, urllib.request

base, key = sys.argv[1], sys.argv[2]
req = urllib.request.Request(
    base.rstrip("/") + "/model/info",
    headers={"Authorization": "Bearer " + key})
try:
    data = json.load(urllib.request.urlopen(req, timeout=30))
except Exception as exc:
    print("ERROR: /model/info failed:", exc)
    sys.exit(1)

rows = data.get("data", []) if isinstance(data, dict) else data
by_alias = {}
for r in rows:
    if not isinstance(r, dict):
        continue
    lp = r.get("litellm_params", {}) or {}
    by_alias.setdefault(r.get("model_name", ""), []).append(
        lp.get("model") or "(no model)")
for alias in sorted(by_alias):
    ups = by_alias[alias]
    mark = "  <-- MULTIPLE" if len(ups) > 1 else ""
    print(f"{alias:24} -> {', '.join(ups)}{mark}")
print("\nnote: a group listed twice under the SAME model_name in the gateway")
print("      YAML registers only ONE deployment -- count /model/info, not YAML entries.")
PY

echo
echo "=============================================================="
echo " PART 2  spend log: what actually served traffic (last ${DAYS}d)"
echo "=============================================================="

# The DB role is the compose POSTGRES_USER, not 'postgres' and not the DB name.
DB_USER="${LITELLM_DB_USER:-}"
if [ -z "$DB_USER" ]; then
  DB_USER="$(docker inspect "$DB_CONTAINER" \
    --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
    | sed -n 's/^POSTGRES_USER=//p' | head -1)"
fi
DB_USER="${DB_USER:-llmproxy}"

# SQL goes through a file: quoting SQL inside an ssh one-liner mangles it.
# Temp dir: honour the host's scratch convention instead of /tmp (often full).
AUDIT_TMPDIR="${LITELLM_TMPDIR:-${HOME}/.cache/hermes-model-audit}"
mkdir -p "$AUDIT_TMPDIR"
SQL_FILE="$(mktemp "${AUDIT_TMPDIR}/spendlog-XXXXXX.sql")"
trap 'rm -f "$SQL_FILE"' EXIT
cat > "$SQL_FILE" <<SQL
select "model_group" as alias,
       "model" as upstream,
       count(*) as calls,
       max("startTime") as last_seen
from "LiteLLM_SpendLogs"
where "startTime" > now() - interval '${DAYS} days'
  and "model_group" like '${PATTERN}'
group by 1,2
order by calls desc;
SQL

docker cp "$SQL_FILE" "$DB_CONTAINER:/tmp/spend_log_alias_audit.sql" >/dev/null
docker exec "$DB_CONTAINER" \
  psql -U "$DB_USER" -d "$DB_NAME" -f /tmp/spend_log_alias_audit.sql
docker exec "$DB_CONTAINER" rm -f /tmp/spend_log_alias_audit.sql

echo
echo "Alias = the group name that was requested. Upstream = the model that answered."
echo "Group by BOTH: one alias can be served by several upstreams over time."
