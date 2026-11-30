# Runtime instructions

`runtime` schedules and coordinates Aranami on Toolforge. It calls acquisition
and calculation tasks, retains their data, then delegates presentation and
publication. Keep wiki extraction rules and schemas in their owning packages.

- Target Python 3.15 and run from the immutable source generation selected by
  `/data/project/aranami/app`. Pin its `src` on PYTHONPATH at startup. Keep
  credentials and all runtime files outside the source generation.
- `run-job.sh NAME` pins the selected generation and dispatches a grouped
  service. `run-job.sh --manifest` generates Toolforge job definitions.
  `run-frontend.sh` serves browser assets and `run-web.sh --webservice` starts
  the private read-only backend.
- `runtime.run_once(date=None, dry=False, tasks=None)` runs selected reports
  without changing schedules. `runtime.run(dry=False)` starts the recovery
  monitor and reuses an active monitor in the same mode.
- Toolforge schedules the daily snapshot and the hourly data fetch and report
  update. Fetch owns source reads and commits structured inputs. Analysis
  reads these inputs, computes and retains reports, and delegates saves.
- Use the current UTC cycle receipt before advancing a phase. Checkpoint
  successful workloads independently and retry incomplete daily work.
  Article backfill yields to foreground acquisition and resumes saved progress.
- The hub refreshes article inputs in an idle slot on five-minute checks.
  Reconcile historical talk revisions at the twice-daily UTC boundaries.
  Continuous maintenance audits saved data, and the hub owns snapshot and
  website repairs under the normal workload leases.
- Capture required daily inputs before dependent work. Midnight uses immutable
  daily membership; later hours may use temporary observations. Keep actual
  observation times separate from report anchors.
- A website failure does not undo a wiki result or vice versa. Preserve
  per-output success, retries and confirmation evidence independently.
- Imports, help, heartbeat and app construction must not query sources.
  Shutdown pauses dispatch and drains active workers before closing resources.
- Use existing Toolforge authentication, PYWIKIBOT_DIR and replica credentials.
  Provisioning does not belong in the application.
- Runtime files live under `/data/project/aranami`: `logs`, `state`, `cache`,
  `dry-run` and `reports`. Retain current UTC daily logs plus 29 previous dates.
- Preview runs never save wiki pages, request PexBot refreshes or advance
  production datasets, completion evidence or live status.

[Architecture](../../docs/architecture.md) defines the complete dependency and
storage contracts. [Reporting](reporting/AGENTS.md) covers a report pass.
