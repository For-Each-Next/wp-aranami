---
name: aranami-toolforge-deployment
description: Rehearse Aranami source packaging offline, verify a committed distribution, or deploy it to Toolforge. Use for source rollout checks, failed deployments, and rollbacks to retained generations.
---

# Aranami Toolforge source deployment

Run verification offline from the Aranami Git root. Use existing maintainer
access for live work and observe the Toolforge maintenance window and
credential boundaries. Upload, promotion, service restarts, rollback and
cleanup require authorization for the action being performed.
[Toolforge operations guide](../../../docs/administration.md#maintain-on-toolforge)

## Rehearse source packaging offline

In the prepared local environment, set `aranami_archive` to a new `.tar.gz`
path in an existing directory.

```shell
uv run --offline --no-cache --locked --no-sync python scripts/upload_toolforge.py \
  --dry-run --committed --archive "$aranami_archive"
```

The uploader checks the reviewed file inventory and locked runtime metadata
from Git `HEAD`. It writes the archive with file hashes and prints the version,
revision, and manifest SHA-256. The dry run completes the archive rehearsal
locally. Use distribution verification for the full fixture and artifact checks.

## Verify and upload the committed revision

Confirm the intended Git revision in a clean checkout and verify its distribution.
[Distribution workflow](../../../docs/workflows.md#build-and-verify-the-distributions)

```shell
npm run verify:distribution
```

Upload the verified revision when requested.

```shell
uv run --locked python scripts/upload_toolforge.py --committed
```

Record the version, Git revision, source manifest SHA-256 and staging path.
`TOOLFORGE_SSH_TARGET` overrides the configured maintainer target, and
`TOOLFORGE_KNOWN_HOSTS` can select an existing verified host file. Keep SSH
host verification enabled.

## Promote and verify the rollout

Use the uploader's printed `Promote` command from the maintainer account.
From the tool account, the same command starts with `sh` and uses the exact
staging path in both positions.

```shell
sh /data/project/aranami/app-staging-<id>/scripts/toolforge/deploy-source.sh /data/project/aranami/app-staging-<id>
```

Wait for the web rollout and confirm that the hub and data maintenance service
have switched generations after draining their active workers.
[Promotion contract](../../../docs/administration.md#promote-the-uploaded-generation)

Check the public site and compare `/api/config` with the promoted version and
revision. If the web process still reports the previous generation, verify
that the new `app` selector is visible inside the private backend pod. Restart
`aranami-webservice` and repeat the version check. Inspect the scheduled job
outcomes separately. [Job and log commands](../../../docs/administration.md#inspect-operation)

Before removing superseded staging directories, check the generation in use
by each service and confirm that rollback and versioned assets still have the
source and receipts they need. [Generation retention](../../../docs/administration.md#promote-the-uploaded-generation)

## Recover a failed deployment

Inspect `app`, actual jobs, pods, logs, and the promotion backup under
`deployment-backups/source-<id>/`. The backup can contain `jobs.yaml`, the
setup receipt, web replica counts, and the `app.before` symlink. Interpret its
target relative to tool home.

- Before source selection, confirm that the previous selection remains active.
  Inspect a retained `deployment.lock/` if setup shutdown is unconfirmed. Wait
  for confirmed exit and resolve the lock before retrying. Upload a fresh copy
  of the verified revision if the failed transaction used the staging ID.
- After source selection, preserve both generations. A running process may
  already be using the new source. If manual recovery times out waiting for a
  publishing job to stop, confirm that job has exited before starting its
  replacement.

For an authorized rollback, check whether the retained generation needs the
older authorship layout before selecting it. [Authorship migration](../../../docs/administration.md#migrate-authorship-storage)

Acquire `deployment.lock/` and run the retained generation's validator with
its exact staging path as the tool account.

```shell
python3 /data/project/aranami/app-staging-<id>/scripts/toolforge/validate-source.py select /data/project/aranami/app-staging-<id>
```

Use the retained job definitions if recovery also requires a configuration
change. Inspect the current web jobs and compare their replica counts with
the saved counts when available. Keep missing jobs absent and zero-replica
jobs paused. Restart web jobs with a positive replica count, private backend
first and public frontend second. Wait for each rollout before advancing.
Verify the selected version and revision, the hub's health, and the public
site if the frontend is active before releasing the lock.
[Operation checks](../../../docs/administration.md#inspect-operation)
