---
name: llm-gateway-upgrade
description: "Use when upgrading a self-hosted LLM gateway safely."
version: 1.0.0
author: Hermes Agent
license: MIT
tags: [litellm, gateway, upgrade, canary, postgres, rollback, devops]
metadata:
  hermes:
    tags: [litellm, gateway, upgrade, canary, postgres, rollback]
    related_skills: [llm-gateway-routing-debug, litellm-mcp-config, cross-host-service-deploy]
---

# LLM Gateway Upgrade

Upgrade a self-hosted LLM gateway (LiteLLM proxy behind nginx) that other agents, services and
cron jobs depend on — without an outage you cannot undo and without guessing afterwards.

A gateway upgrade is three problems at once: a new image, an **automatic, one-way database
migration**, and every consumer's model list. Treat all three as separate acceptance surfaces.

## When to Use

- The running gateway is behind upstream and the fix you need ships in a newer release.
- You need to bump a pinned gateway version on a schedule (or because of a CVE).
- A gateway needs DB/log growth brought under control as part of a maintenance window.

## Ground rules

1. **Pin explicit version tags.** Never upgrade to a rolling tag (`main-stable`, `latest`): those
   tags lag the release branch by weeks, so "latest" can silently be months old. Resolve the
   newest non-rc tag, then confirm the image exists (`docker manifest inspect <image>:<tag>`).
2. **Cutover is human-triggered; verification is automated.** Ship an acceptance script and a
   verify-only mode, and leave `apply` as a separate command a person runs. The user wants the
   evidence in advance, not an unattended switch.
3. **Never restart a gateway your own session is routed through.** Move the agent onto a direct
   provider first (see Maintenance mode).
4. **No separate agent profile for the window.** Pause other work and flip the main model to a
   direct provider; a parallel profile just hides which config is live.
5. **Take a full database dump immediately before cutover.** Migrations run forward only; the
   dump is the whole rollback story for data.
6. **Every acceptance item needs a pre-change baseline.** A delta you did not measure before the
   change is not a regression you can prove.

## Procedure

### 0. Preflight
- Resolve the target: newest stable tag from the repo tags API; confirm the image tag exists.
- Confirm the fix is actually in that release by reading the source **at that tag**, not `main`:
  `curl -s https://raw.githubusercontent.com/<org>/<repo>/<tag>/<path> | grep <new_symbol>`
- Size the target host: a second gateway instance is not free. Measure the live container first
  (`docker stats --no-stream`); a proxy with a large model list can sit at multiple GB. If the
  production host is near its memory ceiling, run the canary on a different host.
- Record the current image digest — that digest, not the tag, is the rollback target.

### 1. Maintenance mode (agent side, before touching anything)
Point the agent's main model at a provider endpoint that does not traverse the gateway, then
verify with a real turn. Auxiliary slots can be left alone: they will fail during the restart and
nothing in a shell-driven upgrade depends on them (the one exception is an approval-classifier
slot — if command approvals route through the gateway, set that one direct too).

### 2. Baseline
Collect, and keep on disk:
- image digest and container id
- full `/v1/models` list (the *names*, not just the count)
- one real reply per representative group (text + the modality you are upgrading for)
- `pg_dump -Fc` of the gateway database, verified with `pg_restore -l`

### 3. Canary on a second host
Separate compose project, loopback-only spare port, its own postgres with a **bind-mounted** data
directory (no named volume — the whole project must be deletable with one `rm -rf`).

- **Restore the full dump, not schema-only.** Model groups often live in the database; a
  schema-only restore produces a gateway that answers with a fraction of its groups and a Prisma
  migration that fails with `type ... already exists` because it replays history from zero.
- Mount every directory the production container mounts, including credential/token dirs, and
  match their permissions to production. Images that run as `nonroot` cannot read files you
  tightened to 600.
- Record the migration count before and after start (`select count(*) from _prisma_migrations`) —
  that delta is the irreversible part of the change and belongs in the report.

### 4. Acceptance
Run `scripts/accept.sh <base_url> <expected_group_count> <env_file>`. It checks liveness,
readiness+db, group count, text on several groups, the modality under test, embeddings, `/metrics`
and MCP reachability. Anything that fails is compared against the step-2 baseline **on the live
instance** before it is called a regression.

### 5. Human gate
Report: target version + digest, migration delta, per-item PASS/FAIL, every pre-existing problem
found, and the exact rollback command. Then wait.

### 6. Cutover
1. Fresh `pg_dump -Fc`, verified.
2. Tag the current image locally so rollback needs no registry: `docker tag <id> <repo>:rollback`
3. Edit the image reference in compose to the pinned tag.
4. `docker compose up -d --no-build` — `--no-build` matters when the compose file carries a
   `build:` stanza with no Dockerfile; without it compose can try to build instead of pull.
5. Wait for the healthcheck, then run the same acceptance script against production.

### 7. Rollback
- **L1** — container will not start: point compose back at the rollback tag, `up -d --no-build`.
- **L2** — starts but misbehaves: L1 plus restore the verified dump (the new version has already
  migrated the schema; the old image will not read it).
- **L3** — config restore as well, then rebuild from the previous compose file.

### 8. Post-upgrade
- `VACUUM FULL` the largest tables **inside the restart window** — it takes an exclusive lock, and
  the service is already down, so the lock is free.
- Prune superseded dumps and any plain-SQL copies, but keep the pre-cutover rollback dump and any
  dump that still holds rows a cleanup rule deleted by mistake — those are the only way back.
- Write the run back into this skill (traps that cost time, group-name deltas worth expecting).

## Keeping the gateway database small

LiteLLM ships its own spend-log cleanup; do not write a cron for it. Under `general_settings`:

```yaml
general_settings:
  maximum_spend_logs_retention_period: "30d"      # age rule
  maximum_spend_logs_size: "300MB"                # size rule: start trimming above this
  maximum_spend_logs_cleanup_target_size: "200MB" # size rule: trim down to this
```

Daily rollup tables (`LiteLLM_Daily*Spend`) are separate and hold the reporting data, so deleting
raw rows does not lose cost history. `DELETE` plus plain `VACUUM` frees rows but **not** disk —
the relation keeps its size until `VACUUM FULL`. Dump size, however, drops immediately, because
`pg_dump` only reads live rows.

**The size rule measures the physical relation, bloat included — so a cap below the current
bloated size deletes every row and still never satisfies itself.** Set or lower the size rule only
*after* `VACUUM FULL` has collapsed the relation, otherwise the cleanup job keeps trimming to an
unreachable target and wipes the table. Order: `DELETE` old rows → `VACUUM FULL` in the restart
window → then rely on the size rule.

Measured on one real upgrade (189k spend-log rows, ~6.5 months): `DELETE` of rows older than 30d
removed 150k rows; `-Fc` dump went 30 MB → 7 MB (plain SQL 608 MB → 12 MB gzipped); `VACUUM FULL`
took the relation 471 MB → 98 MB in 5 seconds. Expect the compose recreate to add ~90s beyond the
healthcheck — budget ~2 minutes of downtime, not 40 seconds.

## Keeping container logs from eating the disk

A Compose service with no `logging:` block uses the `json-file` driver with **no size limit**, and
a chatty service (a memory/deriver worker is the usual offender) writes hundreds of MB of plain
text nobody reads. Find it, truncate it, then cap it:

```bash
# locate the real file — the path is not always under /var/lib/docker
sudo docker inspect <container> --format '{{.LogPath}}'
sudo truncate -s 0 "$(sudo docker inspect <container> --format '{{.LogPath}}')"
```

- **`truncate` needs root even when you own the Docker socket.** The `-json.log` file is created by
the daemon as root, so a plain `truncate`/`> file` answers `Permission denied` — that is a
ownership fact, not a broken container.
- **Prefer truncation over a restart.** Zeroing the file reclaims the space with no service
  interruption; `docker compose restart` does not shrink an already-large log file anyway.
- **A `logging:` block only applies when the container is (re)created.** Adding `max-size`/`max-file`
  to the compose file changes nothing about the currently running container — the caps take effect
  on the next `up -d` that recreates it. Say so instead of implying growth is already stopped.

```yaml
services:
  <name>:
    logging:
      driver: json-file
      options: { max-size: "10m", max-file: "3" }
```

## Pitfalls

- **Schema-only restore invalidates the canary.** Prisma replays migrations from zero when the
  history table is empty and collides with tables that already exist. Restore the full dump, or
  at minimum schema + the `_prisma_migrations` rows.
- **Mounted credential dirs must be readable by the container user.** Matching production's
  permission bits is part of copying the deployment; `chmod go-rwx` on secrets breaks a
  `nonroot` image in ways that look like a provider auth failure.
- **A plain-SQL dump is not a backup artefact, a `-Fc` dump is.** Plain dumps run to hundreds of
  MB and their gzip copies can be truncated without any error at creation time. Use
  `pg_dump -Fc`, verify with `pg_restore -l`, and prefer `rsync` over `scp` for moving it —
  compare checksums on both ends.
- **`/metrics` returning 401 or 307 is not a regression.** It is auth-gated and redirects to the
  trailing-slash route; check it with the master key and `curl -L`, and compare against the live
  instance before flagging it.
- **Group counts drift across versions without anything breaking.** Wildcard groups get expanded
  into concrete model names, so `N` becomes `N+k` while the literal wildcard name disappears.
  Diff the name lists, then grep every consumer config for the literal name before caring.
- **A gateway host can run more than one Docker daemon.** Confirm which socket owns the container
  and pass `DOCKER_HOST` explicitly in every command and script. Pointing at the default socket
  silently operates on unrelated containers. An exported `DOCKER_HOST` persists in the session's
  shell, so scope it per command (`DOCKER_HOST=unix://... docker ...`) or unset it afterwards —
  otherwise a later plain `docker` call targets the wrong daemon and fails with a connect error
  that reads like the daemon died.
- **Set a log-size cap only against a de-bloated table.** The size rule compares against
  `pg_total_relation_size` (heap + indexes + TOAST), which still carries dead tuples after a plain
  `VACUUM`. A cap below that figure is unsatisfiable: the cleanup job deletes oldest-first until the
  table is empty and the rule is still violated.
- **`VACUUM FULL (ANALYZE)` is a syntax error.** The parenthesised form takes every option inside
  the brackets: `VACUUM (FULL, ANALYZE) "Table"`. Get this right *before* the window — a syntax
  error during downtime costs a restart while the service is already down.
- **Write remote commands as a script file, not as a nested-quote one-liner.** Anything with SQL,
  JSON or `$()` inside `ssh host '...'` breaks on quoting, usually *after* it has already stopped
  the service. Write the script locally, `scp` it, run `bash /tmp/x.sh` — and dry-run the
  destructive parts with a `--apply` flag first.
- **A background-process notification can arrive long after you fixed the cause.** Compare its
  timestamps with your last change before reacting; a stale 4/10 result is not a new regression.
- **The canary directory holds a copy of the production database and its credentials.** Delete the
  whole project when you are done, remove any throwaway container you used for cleanup, and
  `docker rmi` the image the canary pulled — a multi-GB gateway image outlives the project delete.
  Confirm `docker ps -a --filter ancestor=<image>` is empty before removing it.
- **Do not hardcode production's exact group count in the suite.** Pass the expected count per
  target; the canary and production legitimately differ by the wildcard expansion above.

## Support files

- `scripts/accept.sh` — re-runnable acceptance suite: liveness, readiness+db, group count, text,
  vision, embeddings, `/metrics`, MCP. Takes base URL, expected group count, env file.
- `templates/canary-compose.yml` — canary compose skeleton: pinned image, spare port, own postgres
  on a bind mount, credential-dir mount, healthcheck.
- `references/litellm-upgrade-traps.md` — the mechanisms behind the pitfalls: why Prisma replays
  history, where model groups actually live, which directories the image needs, and the numbers
  to expect for DB/log growth.
