# Honcho state inspection — schema facts and working SQL

Run SQL against the `database` container. The schema is not documented publicly; these are the
column and relation names that actually work.

---

## Running SQL without fighting quotes

`ssh host 'docker exec ... psql -c "..."'` mangles nested quoting — `$$`, `\x27`, and
double quotes inside a JSON payload get eaten by one shell layer or another, and each retry
costs a full round trip.

Write the SQL to a file, copy it in, run with `-f`:

```sh
# author the file locally, then:
scp q.sql serverhome:/tmp/q.sql
ssh serverhome 'docker cp /tmp/q.sql honcho-database-1:/tmp/q2.sql && \
  docker exec honcho-database-1 psql -U postgres -d postgres -f /tmp/q2.sql'
```

Use `\echo '=== section ==='` inside the file to label output when running several queries at
once. For a single trivial query with no quotes, inline `-c` is still fine.

---

## Timezone trap

`startTime` / `created_at` are stored as naive UTC. Two ways to display local time and only
one is correct:

```sql
-- CORRECT: shift the naive value
created_at + interval '8 hours'

-- WRONG: double-converts when the column is already naive or is timestamptz
created_at AT TIME ZONE 'Asia/Shanghai'
```

Confirm the session timezone first with `select now(), current_setting('TimeZone');`. If the
displayed hour is off by exactly the UTC offset, the `AT TIME ZONE` form is the culprit.

### Cross-table correlation: shift both sides or neither

When joining two sources that are **both** stored in UTC — e.g. `dream_runs.started_at` (naive
UTC in the DB container) against `LiteLLM_SpendLogs."startTime"` (also UTC) — apply the local
offset to **neither** side of the comparison, or to both. Adding `+ interval '8 hours'` to one
side only silently shifts the window by 8h and makes every dream call fall outside it, so the
result reads "all spend is dialectic, zero from dream" — a false conclusion that looks like a
finding. Debug it by printing the same row both shifted and unshifted before trusting the split.

### Numeric casts Postgres will demand

`round()` and `percentile_cont()` are only defined for `numeric` / `double precision`
respectively, not for the bigint or float that aggregates return:

```sql
-- ERROR: function round(double precision, integer) does not exist
round(avg(x)::numeric, 2)                            -- cast the aggregate, then round
round(percentile_cont(0.5) within group (order by y::numeric)::numeric, 0)
```

`sum(bigint)` returns `numeric` already, so `round(sum(spend)::numeric, 4)` is only needed when
the column is float. Cast inside `order by` for percentiles and cast the percentile result too.

---

## Schema facts (verified)

| Table | Key columns | Trap |
|---|---|---|
| `sessions` | `name`, `created_at` | joined by **name**, not id |
| `messages` | `session_name`, `peer_name`, `seq_in_session`, `created_at` | there is **no** `session_id` — join on `session_name` |
| `peers` | `name` | |
| `documents` | `level` (`explicit`/`deductive`/`inductive`), `observer`, `observed`, `created_at` | `explicit` counts toward the dream threshold; the other two are dream **output** |
| `queue` | `processed`, `task_type`, `work_unit_key`, `error`, `created_at` | the column is `error`, **not** `error_count` / `total_attempts` |
| `dream_run_changes` | `created_at`, `run_id`, `level`, `content` | column is `run_id`, **not** `dream_run_id`; `level` here is the dream output level |
| `dream_runs` | `started_at`, `finished_at`, `dream_type`, `status`, `created_count`, `removed_count` | time columns are `started_at` / `finished_at`, **not** `created_at`; one row = one dream run |
| `collections` | `observer`, `observed`, `explicit_count`, `newest_explicit_at` | this is where the dream threshold is actually compared — **cumulative** counter per (observer, observed) pair |
| `message_embeddings` | `embedding` | real dimension is `atttypmod` on `pg_attribute` |

---

## Recipes

### Queue health

```sql
select processed, count(*) from queue group by 1;
-- pending items are normal; only NON-NULL error means a real failure
select task_type, count(*), min(created_at + interval '8 hours') oldest
from queue where processed = false and error is not null group by 1;
```

Pending `representation` rows with `error IS NULL` are messages waiting for the batch
threshold or the `BATCH_MAX_AGE_SECONDS` age-out. Not a backlog.

### Reading dream activity — use `dream_runs`, not `documents`

Per-run truth: how many dreams actually ran, and how long each took.

```sql
select to_char(started_at + interval '8 hours','MM-DD') d,
       count(*) runs,
       count(*) filter (where status='completed') ok,
       round(avg(extract(epoch from (finished_at - started_at)))::numeric,0) avg_sec
from dream_runs where started_at > now() - interval '10 days'
group by 1 order by 1;
```

`documents` with `level in ('deductive','inductive')` only shows dream **output** — a run that
consolidated nothing (or only card-refreshed) leaves zero rows there and looks like "dream is
dead" when it ran fine. Confirm liveness from `dream_runs`.

### Why `DREAM_DOCUMENT_THRESHOLD` is usually a no-op

The threshold compares against `collections.explicit_count`, a **cumulative per-pair** counter,
not the daily growth rate. A mature workspace holds thousands per collection:

```sql
select count(*) collections,
       min(explicit_count), max(explicit_count),
       count(*) filter (where explicit_count >= 100) ge100
from collections;
```

If `min(explicit_count)` is already well above the threshold you are considering, changing the
threshold does nothing — the gate is satisfied permanently and dream cadence is set by
`MIN_HOURS_BETWEEN_DREAMS` × number of active collections instead. Verify with this query before
editing `DREAM_DOCUMENT_THRESHOLD`, or you will "tune" it and see no change.

### Daily explicit growth (volume context, not the dream gate)

```sql
select to_char(created_at + interval '8 hours','MM-DD') d, count(*)
from documents where level = 'explicit'
  and created_at >= now() - interval '7 days'
group by 1 order by 1;
```

Useful for understanding overall write volume and future collection growth. It does **not** set
dream frequency on an established workspace — see the section above.

### Session size distribution and empty sessions

```sql
with c as (
  select s.name, count(m.id) cnt
  from sessions s left join messages m on m.session_name = s.name
  group by s.name
)
select case when cnt = 0 then '0 msg'
            when cnt <= 5 then '1-5'
            when cnt <= 50 then '6-50'
            when cnt <= 500 then '51-500'
            else '500+' end as bucket,
       count(*) sessions, sum(cnt) msgs
from c group by 1 order by 1;
```

### Deleting empty sessions

An empty session (zero rows in `messages`) is safe to remove, but two things bite:

**1. The foreign keys are `NO ACTION`, not `CASCADE`.** Every child table references `sessions`
with `confdeltype = 'a'`, so a bare `DELETE FROM sessions` fails on any row that still has
children. Check and order the deletes explicitly:

```sql
select conname, confdeltype from pg_constraint where confrelid = 'sessions'::regclass;
```

Delete the child rows first (`session_peers` is the one that holds empty sessions), then the
session. `messages` / `documents` / `message_embeddings` need no attention for a genuinely empty
session — but running the child delete anyway keeps the statement correct if the boundary moved.

**2. A session created moments ago can read as empty because its messages have not flushed yet.**
Excluding by age is what stops you deleting the live session:

```sql
\set ON_ERROR_STOP on
BEGIN;
create temp table _kill on commit drop as
select s.name from sessions s
left join messages m on m.session_name = s.name
group by s.name, s.created_at
having count(m.id) = 0
   and s.created_at <= now() - interval '2 hours';   -- age guard

delete from session_peers where session_name in (select name from _kill);
delete from sessions      where name in (select name from _kill);
COMMIT;
```

Report the before/after session count and confirm the expected number of empty sessions remains
(the recently-created one). Join on `session_name` — there is no `session_id` column on `messages`.

### Verifying a config change landed in the running process

`settings` is a module-level singleton, so `docker inspect` proves the env reached the container
but not that the value parsed into the settings object. Read the live value directly:

```sh
docker exec honcho-api-1     /app/.venv/bin/python -c 'from src.config import settings; print(settings.LLM.MAX_TOOL_OUTPUT_CHARS)'
docker exec honcho-deriver-1 /app/.venv/bin/python -c 'from src.config import settings; print(settings.LLM.MAX_TOOL_OUTPUT_CHARS)'
```

There is no reload endpoint (`/admin/reload`, `/reload-settings` → 404); a running process keeps
its startup values until recreated. `from src.config import settings` is a light import — unlike
`src.utils.agent_tools`, which pulls the whole `crud`→`dreamer` chain and fails outside the app.

### Real embedding dimension

```sql
select atttypmod from pg_attribute
where attrelid = 'message_embeddings'::regclass and attname = 'embedding';
```

Authoritative over any comment or `VECTOR_STORE_DIMENSIONS` value.

### Database footprint

```sql
select relname, pg_size_pretty(pg_total_relation_size(relid)) sz
from pg_catalog.pg_statio_user_tables
order by pg_total_relation_size(relid) desc limit 10;
select pg_size_pretty(pg_database_size(current_database()));
```

`documents` is normally the largest table and grows with dream output plus derived conclusions.
