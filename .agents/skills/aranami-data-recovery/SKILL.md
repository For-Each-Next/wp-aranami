---
name: aranami-data-recovery
description: Trace missing, stale or restricted Aranami observations and plan a bounded recovery for snapshots, revision records, article statistics or prepared pages.
---

# Recover data without losing evidence

Use [storage](../../../docs/data/storage.md),
[cache lifetimes](../../../docs/data/caching.md) and
[the refresh schedule](../../../docs/refresh.md) to identify the owner.
Use fixtures locally. Require explicit maintainer authorization for live
inspection or recovery. Keep credentials, restricted revisions and private
payloads in the runtime.

1. Identify the affected wiki, project, UTC day and cycle, page IDs,
   revision IDs, last successful observation and expected projection.
   Distinguish a missing measurement from an observed zero.
2. Read the selected generation, checksums, audit and relevant workload
   receipts. Compare observed time with cycle, both wiki bases and any
   daily boundary. Inspect owner logs and cursors. Record the latest
   verified state before changing anything.
3. Trace a changed or withdrawn revision through queued invalidations,
   restriction marker, evidence and prepared views. Preserve restrictions
   during recovery. Never reinstate hidden content, identifiers or stale
   credits from an older copy.
4. Choose the smallest supported repair. Allow the hub to process current
   snapshot or dashboard requests. A dated talk backfill requires that
   day's saved membership. For private archive progress check the
   [database and sweep contract](../../../docs/data/project-revision-mirror.md).
   Recover older observations only from verifiable retained evidence.
5. Observe the next eligible run. Verify the selected data, downstream
   reader and pending counts. Report the dates recovered and any gaps
   or deferrals.

Follow the [operator runbook](../../../docs/administration.md) for
one-off commands. Preserve leases and writer ownership. Protect 23:59
through 00:01:59 UTC from deployments and job changes. Never clear the
runtime or forge a completion receipt to bypass a failed check.
