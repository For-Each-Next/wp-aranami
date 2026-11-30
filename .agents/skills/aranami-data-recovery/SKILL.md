---
name: aranami-data-recovery
description: Diagnose and recover missing, invalid, or incomplete saved Aranami project snapshots, dashboard data, talk revision indexes, and Article Statistics evidence. Use for completeness audits, historical gaps, and backfill coverage.
---

# Aranami saved data recovery

Start with supplied receipts and saved data in an isolated local runtime.
Use existing maintainer access for authorized Toolforge work. Reserve
23:59:00 through 00:01:59 UTC for collection and schedule disruptive
maintenance outside that window. Check live quota before adding a job.
[Toolforge operating constraints](../../../docs/administration.md#maintain-on-toolforge)

Set `PYTHONDONTWRITEBYTECODE=1` for live diagnostic imports from the selected
source generation. [Toolforge diagnostic commands](../../../docs/administration.md#inspect-operation)

## Inspect the gap

Read `state/toolforge-jobs/completeness.json` for the seven-day audit.
Use `observed_at`, `snapshot_gaps`, `invalid_datasets` and `repair_requests`
to identify the exact wiki, project, completed UTC day and failure mode.
Compare with accepted dataset generations and UTC run or attempt records
to distinguish a failed run, a stale observation and damaged saved data.
[Completeness and coverage](../../../docs/administration.md#inspect-completeness-and-article-statistics-coverage)
[Saved status fields](../../../docs/data/storage.md#observability)

For offline verification, `runtime.services.maintenance.audit(runtime, now)`
reads saved inputs using the supplied UTC time and returns findings without
writing a receipt. [Audit implementation](../../../src/runtime/services/maintenance.py)

## Choose the recovery

- For a missing or invalid current-boundary snapshot, use the normal hourly
  hub repair while that capture boundary is still current. A snapshot for
  completed day D has capture boundary D+1. Preserve the actual query times
  and any complete snapshot already accepted for that boundary. For a missing
  or invalid dashboard, let the hub rebuild its saved result from retained
  inputs. Match `cycle` in `repair-project-data.json` or `repair-website.json`
  under `state/toolforge-jobs/` to the audit's `observed_at`.
- For unreadable files, verify runtime access before replacing data. For
  older snapshot gaps and damaged durable article evidence, find a verified
  original for the exact wiki, identity and observation. Preserve the damaged
  files. Check the candidate with the owning reader and validate its coverage,
  values, types, observation timestamps and provenance against the retained
  manifest or receipt. Require page-level observations to restore membership
  or revision identities. Use the owner's lock and atomic write path for an
  authorized restore. Keep unavailable rows or dates unknown and preserve
  measured zeroes. [Historical evidence](../../../docs/data/storage.md#retained-historical-evidence)
  [Safe writes](../../../docs/data/storage.md#legacy-observations-and-safe-writes)
- For a missing talk revision index, use the documented
  `data-maintenance --talk-backfill` job with a shared capture boundary verified
  in both committed Chinese and English snapshots. The job indexes Chinese
  talk history and English latest talk revisions under the recurring archive's
  writer lease. Use the 512 MiB allocation outside staging windows. Resume with
  the same boundary and retain both cursors.
  Require `complete: true` in both corresponding backfill receipts and verify
  the affected index. A completed cursor skips its scan on a rerun. If the
  index fails readback with a completed cursor, recover from verified originals.
  [Talk backfill procedure and receipt paths](../../../docs/administration.md#recover-the-talk-revision-indexes)
- For pending Article Statistics checks, let the normal maintenance slices
  resume from saved evidence after foreground fetch. Read
  `state/toolforge-jobs/article-statistics-coverage.json` for its cohort,
  measured counts and pending counts. `done: true` records a nonempty cohort
  with all eligible checks attempted, including sources that were unavailable.
  Use measurement counts and exact article or talk revisions to confirm facts
  for the affected cohort. [Coverage receipt validation](../../../src/runtime/backfills/article_statistics.py)

Recheck the affected dataset with its owning reader after recovery. Record the
affected dates or revision IDs, the accepted generation or source digest, the
matching UTC checkpoint and any remaining gap.
