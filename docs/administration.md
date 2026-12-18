# Toolforge operations

Use this runbook only with explicit maintainer authorization for the
specific live actions. Confirm the tool account, intended source revision,
UTC time, disk space, current workloads, rollback targets and access to
the required private configuration. Keep credentials and production
records in the tool home. Treat deployment, job changes, publishing,
backfill and deletion as separate operations.

**Reserve 23:59 through 00:01:59 UTC for midnight collection.** Allow
enough time for setup, shutdown and rollout before the window begins.
Resume changes at 00:02 or later. The promotion script relies on the
operator to observe this rule.

## Service map

The [manifest generator](../src/shared/toolforge/jobs.py) assigns each
continuous job 3 CPU cores, all mounts and no platform file logging.
Verify the installed resource limits separately.

| Job | Image | Memory | Role |
| --- | --- | --- | --- |
| `aranami-web` | node22 | 256 MiB | Public port 8000, static assets, Vue frames and reverse proxy |
| `aranami-webservice` | python3.13 | 2,048 MiB | Private port 8080, FastAPI pages, saved data and status |
| `aranami-hub` | python3.13 | 4,096 MiB | UTC collection, website preparation, report updates and Pageviews |
| `aranami-data-maintenance` | python3.13 | 1,280 MiB | Audit and idle backfill with `--continuous` |

Python jobs start the selected managed **Python 3.15.0** environment.
The image provides bootstrap tools. [Runtime setup](../scripts/toolforge/runtime-env.sh)
sets the source path, the external bytecode cache, and a
default of two Polars threads. Web Python disables Pywikibot user
configuration. Background workers use the tool's private settings.

## Directory ownership

Use the portable path `/data/project/aranami`. A generation token is
32 lowercase hexadecimal characters.

| Relative entry | Owner and lifetime |
| --- | --- |
| `app` | Atomic, relative symlink to one `app-staging-<token>` |
| `app-staging-<token>/` | Immutable uploaded files and `deployment.json` with version, source metadata and SHA-256 hashes |
| `deployment-envs/source-<token>/` | Dedicated virtual environment for the generation |
| `deployment-backups/source-<token>/` | Setup receipt, previous selection in `app.before` when present, job dump and recorded web replica counts |
| `deployment-backups/jobs-*/` | Generated definitions, previous job definitions and affected suspension states for a service transition |
| `deployment.lock/` | Mutual exclusion for deployment, job activation and retirement |
| `data/`, `state/`, `cache/`, `logs/`, `dry-run/` | Runtime observations, control state, derived caches, logs and isolated previews |
| `python/`, `uv-bootstrap/` | Managed interpreters and setup tooling |

The [payload contract](../scripts/toolforge/payload-contract.json)
excludes credentials and operational state. Protect `.my.cnf`,
Pywikibot configuration, passwords, OAuth data and private revision
storage. Keep tool-owned files out of the checkout, browser assets,
public logs and support requests.

## Promote a reviewed commit

1. In a clean product checkout complete [distribution verification](development.md).
   Confirm the approved Git revision, version and archive digest. Compare
   them with the intended release. A directory named `dist/` can contain
   an earlier build.
2. Preview the upload locally. The default uploader uses working files.
   The committed form packages HEAD and records its revision and UTC
   commit timestamp.

   ```sh
   uv run --locked --no-sync python scripts/upload_toolforge.py --committed --dry-run
   ```

3. For an authorized upload, use the reviewed SSH target and a verified
   host key. The uploader accepts `TOOLFORGE_SSH_TARGET` and
   `TOOLFORGE_KNOWN_HOSTS`. Run the same committed command without
   `--dry-run`. Record its manifest SHA-256 and exact staging path.
   The SSH step creates a fresh directory and extracts the payload.
4. Before promotion, compare the staged `deployment.json` digest with
   the trusted local digest. Use the exact `become aranami sh` command
   printed by the uploader for that path. The staged
   [deploy-source.sh](../scripts/toolforge/deploy-source.sh) validates
   the file inventory and previous selection, checks runtime ownership
   and takes the deployment lock. Investigate any conflicting data path
   with its owner before proceeding.
5. The setup job uses [setup-env.sh](../scripts/toolforge/setup-env.sh)
   to install uv 0.13.3, managed Python 3.15.0 and locked production
   dependencies into a fresh environment. It exercises imports and
   application construction before recording `setup-success.json`.
   Require the [validator](../scripts/toolforge/validate-source.py) to
   match the source, environment, version, Python and manifest digest.
   Job termination alone gives insufficient evidence.
6. Promotion saves the installed definitions and web replica counts,
   changes `app` atomically and restarts existing, enabled web deployments
   in backend then frontend order. It checks replica counts, waits for
   old pods to disappear and verifies each rollout. Check the running
   command in every web pod against the exact selected generation.
   A stale deployment gets one additional restart. An unresolved mismatch
   stops the rollout and preserves both generations. The hub and
   maintenance clocks poll the selector every five seconds and drain on
   a generation change. Confirm their replacements and fresh receipts.

The promotion guard requires the expected number of running pods and
access to `kubectl exec` in each `job` container. It allows up to 64
seconds for the pod to see the selected `app` link and process. For
Python it checks the environment's interpreter running
`-m webservice.server`. For Node it checks the generation's
`scripts/toolforge/frontend.mjs` path. Only a confirmed stale process
triggers the extra restart. An unknown result or replica mismatch stops
promotion. Preserve the fixed probe result and avoid sharing raw process
arguments or environment variables.

## Install or inspect jobs

From the tool home under the tool account, inspect the desired manifest
and compare it with installed Deployments, pods and CronJobs.

```sh
sh app/scripts/toolforge/run-job.sh --manifest
kubectl get deployments,cronjobs,pods
```

Use `sh app/scripts/toolforge/services/activate.sh` for an authorized
[service transition](../scripts/toolforge/services/activate.sh). It saves
prior definitions when a transition is needed, suspends named conflicting
schedules, waits for in-flight work, establishes
`state/toolforge-jobs/active` and `grouped`, and checks rollouts and
fresh background samples. It retires superseded schedules and records
the observed installation. With the expected groups present it can
simply refresh the record. Inspect existing deployment commands and
limits separately when changing the manifest.

To record an authorized snapshot of installed schedules, pipe Kubernetes
JSON through the launcher. This writes `state/toolforge-jobs/schedules.json`.

```sh
kubectl get cronjobs,deployments -o json | sh app/scripts/toolforge/run-job.sh --record-schedules
```

A suspended deployment has zero replicas. The two flag files enable
admission by both clocks. Check all three conditions when diagnosing
missing work. Keep a single active owner for every writer.

## Verify the result

Check version and revision through `/api/config`, both web rollouts and
both worker samples. Test `/api/status` and `/api/dashboard`, a default
page, a filtered article result, language switching and versioned
assets. Public `/healthz` answers from Node. The private service has its
own readiness route. Each proves local availability only.

Observe a [refresh cycle](refresh.md) through project capture,
`data-fetch`, `report-update` and prepared pages. Check the latest audit
and any due wiki outcomes. Record any deferred work with its reason,
source time and next eligible attempt. Separate partial history coverage
from a stalled collector.

## Troubleshooting

| Symptom | Evidence and response |
| --- | --- |
| Setup failed before selection | Check the staging job, receipt, manifest, dependency lock and disk space. The prior selector should remain. Verify pod exit before resolving a retained deployment lock. Use a fresh staging token for another attempt. |
| Web rollout failed after selection | Inspect `app`, saved replica counts, old pods and both web jobs. Both generations are retained. Complete the rollout or use the rollback procedure. |
| Activation failed | Inspect the jobs backup, actual suspension states and service samples. The script attempts restoration only after safe shutdown and outside the protected window. Keep competing schedules suspended when exit is uncertain. |
| Dashboard appears stale | Compare per-wiki SQL times, heartbeat readiness, section successes and the installed view cycle. A stale or missing source can defer dependent work. A visibility restriction can yield HTTP 503 with a retry delay until fresh pages are prepared. |
| One report repeatedly fails | Inspect the specific fetch and publication receipts, target revision, conflict and readiness evidence. Let the next eligible pass acquire a new baseline. Avoid replaying retained wikitext directly. |
| History stops advancing | Check the maintenance memory limit, available time windows, shared writer lease, archive configuration, current cohort and unchecked counters. Inspect per-wiki cursors and upstream deferrals. |
| Storage is tight | Account separately for immutable sources, environments, private revision data, caches and logs. Use the retirement plan below for verified superseded deployments. Preserve active state, queues, receipts and rollback evidence. |

[Logs](../src/data/runtime/log_store.py) retain up to 30 UTC dates
within 512 MiB across `logs/activity/` and `logs/diagnostics/`.
[Worker measurements](../src/runtime/observability/worker.py) include
cycle, phase, elapsed and CPU seconds, peak worker RSS in bytes and
source operation counts. Use run IDs to correlate failures. Lock files
can remain on disk after a nonblocking OS lease is released.

## Migrate the revision archive

After deploying a build with the [daily revision index](data/project-revision-mirror.md),
run the following once in the tool home under the tool account, with
explicit authorization for the migration. It requires the selected
private database and the validated generation's Python environment.
Start between 00:02 inclusive and 23:52 exclusive UTC. The index build
has its own database connection with a four-minute statement limit.

```sh
sh app/scripts/toolforge/run-job.sh --migrate-project-revisions
```

If the login host cannot run the installed Python environment, use
the selected maintenance deployment's job container with the same
tool home mounted. Run just one of these commands.

```sh
kubectl exec deployment/aranami-data-maintenance -c job --request-timeout=15m -- sh /data/project/aranami/app/scripts/toolforge/run-job.sh --migrate-project-revisions
```

The command checks or creates the shared index, reports dated and total
revision counts and timestamp coverage for both wikis, and pins the
existing frame ranges in a [migration checkpoint](data/storage.md#revision-migration-checkpoint).
Ordinary reads and collectors never start an index build. A failed index
check leaves migration disabled on first setup. Investigate the schema,
capacity and database availability before rerunning the same command.
Reruns verify the index and keep any committed progress.

Monitor `state/toolforge-jobs/project-revision-migration.json` during
[idle maintenance](refresh.md#idle-collection). Each wiki finishes at
`after == through`. Frame IDs can have gaps. Inspect the confirmed
input and replacement frame counts separately from the revision counts.
The day index covers dated revisions as soon as it is installed. The
background work changes only how the existing bodies are packed.
Keep the catalog, source frames and checkpoint together across restarts.
On interruption, keep the checkpoint for the next compatible worker.
Do not roll back to a build that cannot read the selected frame format.

## Remeasure archived prose

After deploying a prose rule change, start a historical pass from the
tool home with the validated generation. This is an explicitly
authorized collection and must start between 00:02 inclusive and
23:52 exclusive UTC.

```sh
sh app/scripts/toolforge/run-job.sh --remeasure-prose-history
sh app/scripts/toolforge/run-job.sh --prose-history-status
```

On a host without the generation's Python runtime, run the same
arguments in the selected maintenance pod. The start command pins each
wiki's current maximum revision ID and returns the checkpoint.
Repeating it with the same parser and archive resumes the pinned range.
If a new parser is selected, another explicit start pins new ranges.
The status command reports per-wiki progress without opening source
bodies. A cursor at its ceiling means the scan has finished for that
wiki. Counts distinguish measured revisions, withheld or missing
bodies, inputs the parser could not measure and edits outside the
article wikitext scope. Review these gaps separately from scan progress.

Let the [idle revision worker](refresh.md#idle-collection) run the pass.
There is no need to restart services or clear old measurements. Verify
the next checkpoint and the following article statistics projections.
The pass covers the retained mirror through its pinned bounds. Edits
still missing from the mirror or added behind the cursor during the
pass need normal collection before they can be measured.

## Data recovery

The command `sh app/scripts/toolforge/run-job.sh data-maintenance`
performs a one-off audit and writes its result. The hub handles eligible
repair requests. Investigate older missing days using verified retained
evidence. A new observation cannot establish an earlier day's membership.

For a specific committed UTC boundary use the approved
`data-maintenance --talk-backfill YYYY-MM-DD` launcher arguments.
[Talk recovery](../src/runtime/fetch/talk_revisions.py) takes the archive
lease and uses saved membership, central talk pages and public revision
sources. It checkpoints work under a shared 900-second budget. Review
per-wiki completion before repeating an incomplete pass. Provision and
activate the optional [project archive](data/project-revision-mirror.md)
separately. Preserve visibility changes across every recovery.

## Roll back a generation

1. Determine which services still use each generation. Find the prior
   bare source name in the selected generation's `app.before` symlink.
   Retain the current generation and two predecessors. Check compatibility
   with current schemas, private data and visibility restrictions.
2. Under exclusive deployment coordination, recheck the selector and
   validate the intended prior source and its own receipt with
   `python3 -B <prior>/scripts/toolforge/validate-source.py runtime <absolute-prior-path>`.
   Use the canonical Toolforge mount name. Resolve missing receipts or
   incompatible data before switching.
3. With rollback authorization and the deployment lock held, use the
   validator's `select` action on the validated absolute source path.
   The action only selects code. Reconcile the enabled web deployments,
   wait for worker replacement and restore any required saved job
   definitions and suspension states under the same safeguards. Verify
   the result before releasing the lock. A code rollback leaves saved
   data and existing wiki edits in place.

## Retire superseded generations

Inventory the sources used by running and draining processes and any
other pinned generations. [retire_generations.py](../scripts/toolforge/retire_generations.py)
reads the `app` link. Supply each additional source with a separate
`--active` option using its literal `app-staging-<token>` basename.
Omit `--active` when every process uses the selected generation and
there are no other pins.

From the tool home, preview the plan with Python 3.11 or later and
`-B`. This command only reads deployment state.

```sh
python3 -B app/scripts/toolforge/retire_generations.py --active "$other_active_source"
```

Check `selected` against the literal `app` target. Confirm that
`protected` covers every active source and its two predecessors for
rollback and versioned assets. The script follows up to two
`app.before` links from each source. Investigate gaps before cleanup.

Review the paths in `retire` and the reasons in `skipped`. Only
generations older than the selected setup qualify. An environment,
even one whose source is gone, requires a matching Python 3.15.0
`setup-success.json` receipt. Its `pyvenv.cfg` must identify CPython
with `version_info` of `3.15` or `3.15.0`.

While both source and environment remain, the source inventory must
be complete. A source without an environment can qualify with a partial
inventory if `deployment.json`, `.python-version`, `pyproject.toml` and
`src/shared/config.py` remain. The script validates all declared paths,
checks each surviving payload file against its SHA-256 and rejects extra
files. For a source without a setup receipt, it compares the directory's
change time with the selected receipt's modification time.

With explicit deletion authorization, repeat the same active set and
pass the reviewed `selected` and `sha256` values as
`--expected-app "$reviewed_selector" --apply "$reviewed_sha256"`.
The script recomputes the plan under `deployment.lock/` and requires
both values to match. Before removing each listed source, environment
or bytecode directory, it checks the selector, directory identity and
UTC time. A time check from 23:59 through 00:01:59 UTC stops the run.
Backups and runtime data remain. Review a fresh plan after a change or
interruption because earlier removals can already have taken effect.
