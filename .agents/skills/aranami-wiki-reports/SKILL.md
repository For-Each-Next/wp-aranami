---
name: aranami-wiki-reports
description: Add, change, preview, or diagnose an Aranami report that runs on the hub and updates a wiki page. Use for report source handoffs, publication conflicts, missing dates, and selected reruns.
---

# Maintain Aranami's scheduled wiki reports

Identify the routine, configured destination and expected dates. Check
`shared.config.TASK_DEFINITIONS` for destination titles. Track the report date,
selected source cycle and actual UTC observation time independently. A manual
`date` sets the report anchor. Readiness still uses the actual UTC clock.
[Routine triggers](../../../docs/usage.md#routine-names-and-utc-triggers) ·
[Report contracts](../../../docs/architecture.md#report-contracts)

## Change and verify a report offline

1. Update the affected contract before implementation. Trace the scheduled path
   from `runtime.services.hourly` through the report module's `fetch()` and
   `data.runtime.report_inputs` to `run(inputs=...)`. Register an ordinary new
   hub report in `shared.config.TASK_DEFINITIONS` and
   `shared.toolforge.jobs.REPORT_WORKLOADS`. Verify that new input records
   round-trip through the input store. Pageviews uses a dedicated service cycle
   with its own readiness and checkpoint. The same report module handles the
   manual `runtime.run_once` path. Exercise both entry points when changing
   their shared behavior.
   [Scheduling and source selection](../../../docs/architecture.md#scheduling-and-source-selection)
2. Route source parsing and reusable calculations to `tasks`, validation and
   persistence to `data`, and wikitext projection to `updater.services`. Pass
   the original destination text through the report pass. Check that the
   proposal preserves marker attributes, functional tags and text outside the
   managed ranges.
   [Report coordination](../../../src/runtime/reporting/AGENTS.md) ·
   [Managed report settings](../../../docs/usage.md#managed-report-settings)
3. Retain the complete result and baseline before `updater.publisher` checks
   the wiki. For changed text, verify the edit uses the freshly checked base
   revision or create-only precondition. Treat a save as confirmed only when
   the wiki returns a new revision. For unchanged text, follow the revision
   and digest check or full text comparison for that report.
   [Retention and publication](../../../docs/architecture.md#retention-and-publication)

Use prepared frames, fake wiki pages and a temporary runtime. For example, run the New pages source, completion and preview fixtures from the Aranami Git root after locked setup.

```shell
PYTHONPATH=src:tests/unit:tests/integration PYWIKIBOT_NO_USER_CONFIG=2 POLARS_MAX_THREADS=2 \
  uv run --locked --no-sync python -m unittest -v \
  test_new_pages test_completion test_report_lifecycle \
  services.test_report_inputs test_runner_logging
```

Choose cases for the boundary you change. Cover missing and adjacent dates,
the persisted input round-trip, or storage failure and lost save confirmation
as applicable. Check that a preview leaves production completion untouched
and that a retry can recover after a failed attempt. Run `npm run verify` for
changes to the report implementation.
[Build and verify](../../../docs/workflows.md#build-and-verify-the-distributions)

## Preview, diagnose and rerun a deployed report

1. For a late or incomplete report, identify the routine and UTC cycle from
   Operational status and the hub logs. Correlate the execution with its
   dataset generation and individual destination attempts. Check the
   `fetch-<routine>` and report workload receipts in `state/toolforge-jobs/`
   and read the corresponding `cache/.toolforge-inputs/` generation through
   `data.runtime.report_inputs`. Trace missing prerequisites before retrying
   publication.
   [Inspect results and logs](../../../docs/usage.md#inspect-results-and-logs) ·
   [Observability](../../../docs/data/storage.md#observability)
2. When a Toolforge preview is in scope, pass the selected identifier to the
   pinned one-off launcher, for example `run_once(dry=True, tasks=["new_pages"])`.
   Review date coverage, the edit summary and exact `.wikitext` companions
   linked from the Markdown under `dry-run/`. The preview can reuse saved
   production inputs. Its results and status stay isolated, with no wiki save,
   PexBot refresh or production checkpoint.
   [Preview command](../../../docs/usage.md#preview-selected-routines)
3. If publication failed or its confirmation is missing, compare the retained
   proposal from `data.reports.ReportStore` with the current wiki head. Use
   the original destination text from the scheduled inputs when available to
   explain a conflict. Check each destination's last confirmed save, including
   when one of the six assessment lists fails. When live publication is
   requested, run the selected routine while idle with `dry=False` through
   the same launcher. If a writer holds the lease or an input is still due,
   leave it for the next eligible pass.
   [Immediate update](../../../docs/usage.md#run-an-immediate-update)
4. Verify the destination's saved revision or confirmed unchanged result.
   Check the execution, dataset coverage and durable completion evidence
   independently. For `new_pages`, use
   `data.runtime.completion.new_pages_completed_until` to check the record for
   the current configuration and required date. A save or verified unchanged
   result that covers every required day puts the next check at the following
   UTC midnight. Gaps or an unconfirmed result leave hourly retries eligible.
   [Schedule and completion](../../../docs/architecture.md#scheduling-and-source-selection)
