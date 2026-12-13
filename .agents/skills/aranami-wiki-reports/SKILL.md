---
name: aranami-wiki-reports
description: Maintain or investigate Aranami scheduled Chinese Wikipedia reports, destination guards, saved publication evidence and PexBot delegation.
---

# Trace a wiki report

Start with [project activity and destinations](../../../docs/tasks/project-activity.md)
and [refresh timing](../../../docs/refresh.md). Obtain explicit maintainer
authorization for live access, previews, publication or delegation.
`runtime.run` and `runtime.run_once` default to live publication.
A dry report can still contact sources. A PexBot refresh GET can edit.

1. Identify the configured routine, destination, managed regions,
   eligible UTC date and membership boundary. Confirm the cycle and
   source references against [configuration](../../../src/shared/config.py).
2. Trace fetch, typed inputs and observation metadata through
   [report coordination](../../../src/runtime/reporting/) into the
   [renderer](../../../src/updater/services/zhwiki/). Reproduce changes
   with audited or synthetic local fixtures. Check unchanged output and
   text outside managed regions.
3. For an approved preview, select only the intended routine and pass
   `dry=True`. Review each proposed destination and summary under
   `dry-run/`. Treat an explicit date as a reporting anchor. Source
   reads can still reflect current wiki state.
4. Keep the original text and target revision, summary byte budget
   and single Aranami attribution. Route approved publication through
   [the publisher](../../../src/updater/publisher.py). On conflict,
   recheck the destination and collect a fresh baseline. Never force
   a stale proposal through.
5. Verify each saved or unchanged result and any missing coverage.
   For PexBot verify subscription scope, recent editor and prior
   delegation evidence. Report delegation separately from a confirmed
   wiki edit.

For changes update the relevant [workflow](../../../docs/workflows.md)
first. Cover conflict, failed confirmation, deferred inputs and partial
success before running [product verification](../../../docs/development.md).
