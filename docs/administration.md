# Operating Aranami on Toolforge

Use this guide to deploy a verified source generation, replace services safely
and recover without losing data. Aranami runs on Toolforge. Local machines
prepare source and run offline tests. [Usage](usage.md) covers
report commands, and [Development](development.md) covers verification.

## Maintain on Toolforge

Use existing maintainer access and the tool account:

```shell
ssh <maintainer>@login.toolforge.org
become aranami
cd /data/project/aranami
```

Job launchers use `TOOL_DATA_DIR` when Toolforge provides it. The usual
path is `/data/project/aranami`, which can resolve to the tool's physical
NFS home. Keep credentials, `.my.cnf`, Pywikibot configuration and OAuth
secrets outside source. When sharing diagnostics, select operational fields
from job logs and saved status. Preserve platform-managed credential permissions.
The launchers pin the selected source and its Python 3.15 environment for each
process lifetime, including manual jobs.

Reserve 23:59:00 through 00:01:59 UTC for the midnight collection. Schedule
uploads, deployments, drains, restarts and disruptive maintenance outside
that window. Local development and offline verification can continue.

## Runtime folder architecture

The jobs mount the tool's shared NFS directory with `mount: all`. Use it
for committed Parquet and JSON files, job receipts and source generations
that multiple pods need. Writers stage replacements on the same filesystem
as their destinations. Use the container's `/tmp` for disposable work that
stays within one pod. [Toolforge shared storage][storage] [Managing files][files]

| Path relative to tool home | Purpose |
|---|---|
| `app` | Atomic symlink selecting an immutable uploaded generation |
| `app-staging-<id>/` | Source payload; its path remains immutable after activation |
| `deployment-envs/source-<id>/` | Locked Python environment for that generation |
| `deployment-backups/source-<id>/` | Validation receipt, former selection and saved job settings |
| `deployment.lock/` | Serializes setup and promotion. Retain it through both operations. |
| `python/`, `uv-bootstrap/` | Managed interpreter and setup tooling |
| `data/archive/<day>.parquet`, `data/raw/<project>-<day>.parquet` | Immutable full daily project observations |
| `data/raw/pageviews-*--*` | Latest/previous detailed traffic generations and coverage |
| `data/parsed/` | Durable history, authorship, milestones, scope evidence, prepared report bundles and dated newsletter archives |
| `data/parsed/newsletter--*` | Current and original prepared newsletter facts |
| `data/parsed/assessments--*`, `backups/report-layout/` | Retained legacy observations and recovery originals |
| `data/revisions/` | Compressed revision bodies, checksums and talk revision indexes |
| `data/project-revision-bodies/` | Packed public source frames for project article and talk histories |
| `data/webservice/` | Prepared Article List view data and linked resources |
| `state/observability/status.json` | Versioned service, execution, dataset and publication observations |
| `state/observability/web-status.json` | Independent Web lifecycle heartbeat and start time |
| `state/` | Completion checkpoints, publication membership and active execution locks |
| `state/toolforge-jobs/` | Service admission, UTC handoff and completeness results |
| `cache/` | Disposable source and presentation optimizations |
| `logs/activity/` | Versioned UTC activity segments correlated by service/run/attempt |
| `logs/diagnostics/` | Readable UTC diagnostic segments with bounded tracebacks |
| `dry-run/` | Isolated preview source data, results and proposed edits |

Daily captures use the preceding completed UTC date in their filenames. Each new date
requires a fresh complete query. [Storage](data/storage.md#retained-historical-evidence)
covers recovery of earlier observations.
The scheduling boundary and actual query time remain separately recorded.

## Validate and upload source

An upload stages a committed source revision in an immutable generation.
Promotion changes the installed generation.
[Distribution workflow](workflows.md#build-and-verify-the-distributions) ·
[Verification and upload procedure](../.agents/skills/aranami-toolforge-deployment/SKILL.md#verify-and-upload-the-committed-revision)

## Promote the uploaded generation

Promotion verifies the payload and uses an `aranami-staging-<id>` job to create
and check an isolated locked environment. The job uses 512 MiB and half a CPU
core. A matching success receipt is mandatory. Setup failure leaves existing
services running.

Scheduled jobs select the new source at their next launch. In-flight jobs finish
with their pinned interpreter and code. The update hub and data maintenance
service notice the new selection, drain their active workers, and exit so
Toolforge can start them on the new generation. Promotion restarts the private
backend first, then the public frontend, and waits for each active job's
rollout. Job definitions, routes, credentials, reports, logs and state live
outside selected source.

After verifying the rollout, keep the selected generation, every generation
used by an active job, and the preceding validated generation identified by
`app.before` for rollback. When an unchanged asset still needs older bytes,
keep the preceding generation's receipt and the source it identifies for
[versioned asset delivery](workflows.md#browse-saved-observations).
[Promotion and rollout procedure](../.agents/skills/aranami-toolforge-deployment/SKILL.md#promote-and-verify-the-rollout)

After changing the annual figure renderer or its file generator, run
`webservice.newsletter_charts` as a bounded Toolforge job using the selected
runtime from the tool home. The backfill prepares missing figure downloads
for retained draft dates from saved observations. Verify the PNG, Python,
and file description links on a dated draft after the job exits.

## Migrate retained task-force membership

Pause job admission and save the CronJob suspension settings in
`deployment-backups/<pause-record>/cron-suspensions`. Wait for data jobs to
finish and promote a source generation that reads the six Boolean fields.
Run `scripts/toolforge/migrate-scalar-parquet.py <pause-record> --taskforce-flags
--plan-only` with the selected runtime interpreter from the tool directory.
The plan validates the exact rows and saved types before publication. Run the
same command without `--plan-only` to replace the original files and relink
the midnight aliases. Verify `taskforce-flags-verified.json` in the pause record
before restoring job admission. The pause record retains the original tables
for recovery.

## Enable project revision storage

Provision a private ToolsDB database named
`<credential-user>__aranami_project_revisions` as the tool account. Select
the deployed source first. The activation command initializes its tables and
then saves the database name to `state/project-revision-database.json`.
The existing `.my.cnf` supplies credentials. The maintenance service admits
history slices in its existing idle windows. Batches run serially for both
wiki scopes while the window permits. When Article Statistics needs time,
the archive uses its shorter slot before handing off to that worker.
[ToolsDB](https://wikitech.wikimedia.org/wiki/Help:Toolforge/ToolsDB)

```shell
database="s51234__aranami_project_revisions"
sh app/scripts/toolforge/run-job.sh --activate-project-revisions "$database"
```

Check `state/toolforge-jobs/project-revisions-zhwiki.json` and
`state/toolforge-jobs/project-revisions-enwiki.json` for persisted progress.
A complete sweep has finished the heads, history and visibility cursors and
has an empty pending queue. A verification scan resumes in the next slice.
See the [revision mirror contract](data/project-revision-mirror.md) for scope
and sizing.

## Register Toolforge services

Run activation as the tool account on a first install or when migrating
former schedules. It saves current definitions, drains retiring workloads,
and loads the frontend, backend, hub and maintenance definitions. When
the four services are installed and migration is complete, activation
refreshes the recorded schedules.
[Toolforge Jobs Framework][jobs]

```shell
toolforge jobs quota
sh app/scripts/toolforge/services/activate.sh
toolforge jobs list
```

| Job | Role | Memory | CPU cores |
|---|---|---:|---:|
| `aranami-web` | Public static assets and HTTP/WebSocket forwarding | 256 MiB | 3 |
| `aranami-webservice` | Private FastAPI website and Article List queries | 2,048 MiB | 3 |
| `aranami-hub` | Collection, calculation and publishing | 4 GiB | 3 |
| `aranami-data-maintenance` | Completeness audits and Article Statistics backfill | 1,280 MiB | 3 |
| `aranami-staging-<id>` | One-off source and environment validation | 512 MiB | 0.5 |

The four continuous jobs request 12 CPU cores and 7.5 GiB of memory.
The staging job brings the totals to 12.5 CPU cores and 8 GiB.
Maintenance runs one audit or backfill at a time with its two-thread
Polars pool.

At midnight the hub captures the daily project snapshot, then starts the
assessment log from the saved capture. Each hour it checks for a missing
snapshot and publishes ready wiki reports with a worker slot reserved while
they are due. Dashboard work and the overnight Pageviews download share
spare capacity during that time.
One retry within the hour reuses completed inputs and outputs. Unavailable
inputs leave their dependent reports due for a later pass.

The dashboard's reviews and active discussions also check at :02, :12, :22,
:32, :42 and :52 UTC from 01:00 through 23:59. A check needs the current
hour's project inputs and an idle hub worker. It has 90 seconds and shares the
website fetch and snapshot writer leases with the hourly pass. It compares
six fixed source pages and up to 10,000 recently touched project talk heads
using two bounded replica reads. An unchanged check keeps the saved results
and their observation times. A change refreshes the reviews and discussions
within the saved dashboard. A missed or failed check can retry
at the next slot. The hourly pass also checks categories, title resolution,
and aging activity, so those dependencies and the midnight cohort continue
to use the regular schedule. [Toolforge administration][toolforge-admin] · [Toolforge jobs][jobs] · [Shared storage][storage]

Every five minutes the hub checks fresh project membership and revision IDs
when a worker is available. It fills missing bodies and publishes the saved
Article Statistics web data in a separate step. Talk-history reconciliation
becomes due at 11:00 and 23:00 UTC and resumes from its persisted cursor on
later polls. Replica lag, worker availability, and the size of the backlog
determine when the changes are visible.

Maintenance audits saved data at :38 UTC and advances one Article Statistics
backfill stream in the gaps after foreground fetch. Backfill releases the
shared writer before the next article refresh, audit, or :58 cutoff. The live
refresh idles through the midnight collection window.

The Pageviews check starts at 19:00 UTC and retries incomplete work on the hour.
A slow batch can continue alongside the hourly updates and across midnight.
After confirmed publication the hub skips Pageviews requests until the next
daily boundary. When a source promotion or service stop begins, the hub gives
active children up to 15 seconds to finish after observing the stop signal.
The next hub resumes eligible work from committed data and completion receipts.

The web backend uses saved directory evidence for creation, last edit and
contributor conditions. Queries that also need wiki facts join selected
article IDs with replica data. The backend admits one directory request or
replica preview at a time. A live cache miss runs in a fresh process under
a 30-second deadline and logs the worker's peak memory. See the [Article List query
guide](webservice/quality-analysis.md#advanced-filter) for reuse and freshness.

### Change an installed job

Plan the replacement outside the midnight collection window and wait for the
target job's active work to finish. Maintenance admits no scheduled backfill
or audit from :02 through :08 UTC. Confirm the previous workload has exited
before replacing the job.

Save the current definitions in a retained backup and copy them for editing.
Change the target settings in the copy and review the difference before
loading it. The selected source's `run-job.sh --manifest` prints the intended
job settings.

```shell
toolforge jobs quota
backup=$(mktemp -d deployment-backups/jobs-XXXXXXXX)
toolforge jobs dump -f "$backup/jobs.yaml"
cp "$backup/jobs.yaml" "$backup/updated.yaml"
```

Load the revised definition by name. Toolforge replaces that job when its
definition changes. Confirm the previous pod has exited and the replacement
has the intended allocation. For a rollback, load the saved definition for
the same job and repeat the checks.
[Loading a job definition][job-loading]

```shell
toolforge jobs load --job aranami-data-maintenance "$backup/updated.yaml"
kubectl rollout status deployment/aranami-data-maintenance --timeout=180s
toolforge jobs show aranami-data-maintenance
```

Record the accepted schedule and resources after verification.

```shell
kubectl get cronjobs,deployments -o json |
  sh app/scripts/toolforge/run-job.sh --record-schedules
```

### Inspect completeness and Article Statistics coverage

Maintenance checks prose counts, rating dates, contributor information and the
assessment histories shown in article details. It resumes from saved article
and talk revisions across hours. Check
`state/toolforge-jobs/article-statistics-coverage.json` for successful
measurements and pending checks. For public editor histories, `editors_covered`
counts exact article heads with saved histories, `editors_unavailable` counts
checked heads whose histories could not be read, and `editors_unchecked` counts
the remaining heads. `done: true` means the eligible backlog has been checked,
including sources whose data could not be recovered. The hourly hub publishes
the latest saved results.

The completeness check validates seven days of project snapshots, the saved
dashboard and the inputs behind Article Statistics coverage. It writes its
findings and repair requests to `state/toolforge-jobs/completeness.json`.
The hub can recapture a missing or invalid snapshot on its hourly pass while
the capture boundary is still the current UTC date. It can also regenerate
the dashboard from saved inputs. Each repair is checked before the hub
acknowledges it. Recover older snapshots and damaged article evidence from
verified originals. [Data recovery skill](../.agents/skills/aranami-data-recovery/SKILL.md)

### Recover the talk revision indexes

Use the shared UTC capture boundary verified in the committed Chinese and
English project snapshots. This is the UTC date after the completed day in
the filenames. Substitute that boundary for the date in the example. Review
live quota and use the remaining 512 MiB outside staging windows. The backfill
and recurring archive share the writer lease.
[Job quotas][job-quotas] [Kubernetes quotas][quotas]

```shell
toolforge jobs run aranami-data-maintenance-talk-backfill \
  --image python3.13 --mem 512Mi --cpu 0.25 --mount all \
  --no-filelog --command 'sh /data/project/aranami/app/scripts/toolforge/run-job.sh data-maintenance --talk-backfill 2026-11-23'
```

The job indexes the complete Chinese history and the latest revision of each
English talk page. Check `talk-revisions-zhwiki-backfill-<date>.json` and
`talk-revisions-enwiki-latest-backfill-<date>.json` in `state/toolforge-jobs/`
for `complete: true`. Run the same command to resume an interrupted scan.

## Enable the shared page cache

Toolforge supplies `TOOL_REDIS_URI` to jobs. Create the tool-private signing
secret once as the tool account, then restart the web backend to load it.

```shell
openssl rand -hex 32 | toolforge envvars create ARANAMI_REDIS_SECRET
toolforge jobs restart aranami-webservice
```

The web backend shares prepared Article List pages for up to 45 seconds.
Entries are authenticated against their saved input generation and release,
with limits of 512 KiB compressed and 2 MiB restored. The local page cache and shared files serve requests
after expiry, an invalid entry or a Redis failure. Rotate the signing secret
through Toolforge Envvars to create a fresh namespace. [Toolforge Redis][redis]
[Toolforge Envvars][envvars]

## Inspect operation

```shell
toolforge jobs list
toolforge jobs show aranami-hub
toolforge jobs logs aranami-hub
toolforge jobs logs aranami-data-maintenance
toolforge jobs logs aranami-web
toolforge jobs logs aranami-webservice
```

The launch commands send process output to Toolforge's internal logs.
Use `toolforge jobs logs -f aranami-webservice` for backend startup and request errors.
The application also keeps its dated activity and diagnostic streams for the
public Logs view.

Confirm the public site, deployed version, next configured launches and
actual job completions. Verify complete adjacent project files and their
manifests before expecting daily comparisons.
[Post-rollout checks](../.agents/skills/aranami-toolforge-deployment/SKILL.md#promote-and-verify-the-rollout)

Detailed Pageviews is written only after an accepted traffic acquisition.
Diagnostic Python processes must set `PYTHONPYCACHEPREFIX` to the tool's
`cache/pycache` directory, or set `PYTHONDONTWRITEBYTECODE=1`, before importing
selected source. `kubectl exec` starts a fresh environment and does not inherit
variables exported by the running launcher. Generated bytecode inside a source
generation fails later deployment validation; keep all diagnostic caches outside
the immutable generation.

The public `/monitor/` page lists service and Toolforge job names alongside
their observed operating states. Its Wikipedia reports section shows the
latest saved results, next scheduled checks, and run history.

Check heartbeat age, task outcome, accepted dataset coverage and each
destination's publication result separately. A failed refresh can leave useful
older data available. Confirm wiki saves through the destination's publication
record.
The log streams retain 30 UTC dates within a combined 512 MiB ceiling. Segment
rotation prevents a busy day from silently stopping activity recording.

## Stop or restart a service

Restart the frontend with `toolforge jobs restart aranami-web`, or restart
saved-data serving with `toolforge jobs restart aranami-webservice`.
The hub checks the current UTC cycle after `toolforge jobs restart aranami-hub`
and reuses completed workload checkpoints.

Use source promotion for code changes. Change job definitions when their image,
command, resource allocation or route must change.

## Recovery and cleanup

Source selection changes the installed code. Runtime data and wiki edits have
their own recovery workflows. Preserve daily project files, detailed traffic,
newsletter archives and article evidence. Retire obsolete paths after verifying
their replacements and confirming that all consumers have moved.
[Source deployment recovery](../.agents/skills/aranami-toolforge-deployment/SKILL.md#recover-a-failed-deployment)

### Migrate authorship storage

The current authorship store uses `data/parsed/authorship--latest.json`
and artifacts such as `authorship--g-20261121045331--targets.parquet`.
When upgrading from the original hashed filenames, copy the selected and
previous bundles under the existing report lock. Verify both before archiving
the former paths. Run this from the tool directory with the selected source
on `PYTHONPATH`.

```shell
"$runtime_python" -c 'from pathlib import Path; from data.articles.current_authorship import compact_storage; compact_storage(Path.cwd())'
```

For a rollback to a release that reads the original paths, pause the authorship
job and use `compact_storage(Path.cwd(), restore=True)` before selecting the
older release. The command verifies and copies the latest two selected bundles.
It switches the selector after readback so later upgrades see any data saved
by the older release.

[jobs]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Running_jobs
[job-loading]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Running_jobs#Loading_jobs_from_a_YAML_file
[toolforge-admin]: https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Admin
[job-quotas]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Running_jobs#Job_quotas
[quotas]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Kubernetes#Quotas_and_Resources
[storage]: https://wikitech.wikimedia.org/wiki/Help:Shared_storage
[files]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Managing_and_sharing_files
[redis]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Redis
[envvars]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/Envvars
