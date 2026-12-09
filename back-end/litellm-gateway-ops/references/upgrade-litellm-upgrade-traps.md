# LiteLLM upgrade traps — the mechanisms behind the rules

Read this when a canary looks broken, a migration fails, or a group is "missing" after the bump.

## Where the model list actually lives

`config.yaml` holds only part of it. A proxy with a database keeps deployments in
`LiteLLM_ProxyModelTable` (credentials in sibling tables), so:

- a canary restored **schema-only** answers with a fraction of the groups;
- `/v1/models` on the new version can legitimately differ from production by a couple of names,
  because wildcard entries (`vendor/*`) are listed expanded;
- any group you "cannot find" must be checked in the DB before you edit YAML.

Count both sources: the proxy model table plus the YAML `model_list`.

## Why a schema-only restore fails the migration

Prisma records applied migrations in `_prisma_migrations`. Restore the schema without those rows
and the migrator believes it is on a fresh database, replays history, and dies on the first
statement that recreates something already present:

```
Migration name: 20250329084805_new_cron_job_table
Database error code: 42710
ERROR: type "JobStatus" already exists
```

Two working options: restore the full `-Fc` dump (best fidelity — it carries schema and history),
or restore schema + `pg_dump --data-only --table=_prisma_migrations`.
Record the migration count before and after start; the delta is the irreversible part of the
upgrade and belongs in the report.

## Directories the image needs mounted

| Path | Why |
|---|---|
| `/app/.config/litellm` | provider tokens (GitHub Copilot access token / api-key.json) |
| `/mcps` | stdio MCP server scripts referenced from `config.yaml` |
| custom entrypoint script | `/metrics` shim or similar wrapper |

The image runs as `nonroot` (uid 65532 in current builds). Files copied in with `600`/`700`
produce `Permission denied` from inside the container, which surfaces upstream as a provider auth
error — a misleading symptom. Match production's bits (typically `755` dirs, `644` files).

## Dump format and transfer

- Plain SQL of a proxy DB runs to hundreds of MB once spend logs accumulate; the same database as
  `-Fc` is tens of MB. Use `-Fc`.
- A gzip of a plain dump can end up truncated with no error at creation time. Verify with
  `pg_restore -l <file>` (archive) or `gzip -t <file>` (tarball) on **both ends**.
- `scp` of a multi-MB dump over a tailnet produced a size-correct but checksum-wrong file. Use
  `rsync --inplace` and compare `md5sum` before restoring.

## Endpoints that look broken but are not

| Probe | Behaviour |
|---|---|
| `GET /metrics` without key | 401 |
| `GET /metrics` with key | 307 to the trailing-slash route; follow with `curl -L` |
| `GET /health/readiness` | compact JSON; parse it, do not grep for spaces |
| group count vs production | wildcard expansion can differ by a few names |

## Spend-log growth

`LiteLLM_SpendLogs` is the table that grows: hundreds of MB over a few months at agent traffic
levels, while the daily rollups stay in single-digit MB. LiteLLM ships the cleanup:

```yaml
general_settings:
  maximum_spend_logs_retention_period: "30d"
  maximum_spend_logs_size: "300MB"
  maximum_spend_logs_cleanup_target_size: "200MB"   # must be below the size rule
```

`DELETE` + `VACUUM` frees rows but not disk; the relation keeps its size until `VACUUM FULL`,
which takes an exclusive lock — schedule it inside a restart window. The dump shrinks immediately
after the delete, because `pg_dump` reads only live rows.

## Host layout gotchas

- A host can run a **second Docker daemon** (`/run/docker-*.sock`). Pass `DOCKER_HOST` explicitly
  in every command and in any script, or you will list, start and stop unrelated containers while
  reporting success.
- A proxy with a large model list is memory-hungry (multi-GB resident). Check `docker stats` and
  free memory before deciding where the canary runs; a host already at its ceiling will OOM the
  second instance instead of testing it.
- Compose files that carry a `build:` stanza without a Dockerfile need `up --no-build`, otherwise
  the upgrade path can try to build instead of pull.
