---
name: aranami-toolforge-deployment
description: Prepare and verify Aranami Toolforge source promotion, continuous services, rollback or reviewed retirement of superseded generations.
---

# Operate a source generation

Follow [Toolforge operations](../../../docs/administration.md).
Require explicit maintainer authorization for the intended live actions.
Keep credentials in the tool account. Reserve 23:59 through 00:01:59
UTC for midnight collection. Leave enough time to finish before the
window. Keep live deployment and job changes outside it.

1. Confirm the tool, approved revision and version. Verify a clean product
   checkout with [locked dependencies](../../../docs/development.md),
   `npm run verify:distribution` and the committed uploader dry run.
   Record the manifest digest. Keep mutable state out of the payload.
2. Inventory the selected generation, other running or draining sources,
   two predecessors per active generation, current service definitions,
   suspension states, leases, recent samples and free capacity.
3. For an authorized upload, stage the verified commit with checked SSH
   host identity. Compare the staged manifest with the reviewed digest.
   Promote only that exact path with the uploader's printed command.
   Verify setup receipt, dedicated Python 3.15.0 environment, backup
   evidence and atomic selector change.
4. Confirm the private backend and public frontend use the selected
   source in every running pod. The guard checks the actual Python
   environment or Node script through `kubectl exec`. A confirmed stale
   process permits one additional restart. Unknown results block rollout.
   Inspect hub and maintenance replacement, worker samples, installed
   limits, dynamic responses and
   [refresh receipts](../../../docs/refresh.md). Use the activation
   script only for the authorized job transition.
5. On failure identify whether selection changed. Preserve both
   generations, backup proofs and suspensions until writer ownership
   and exit are confirmed. Use only a validated compatible generation
   for rollback. Recheck all service pins after recovery.
6. For retirement, generate the read-only plan with every additional
   active basename supplied via `--active`. Verify protected sources
   and both predecessors, skipped entries, proposed paths and SHA-256.
   Apply only with explicit deletion authorization, the same active
   set, the reviewed selector and matching digest. Preserve runtime
   data and backup evidence.

Report what was verified, the active revision, any deferred work and
remaining risk. Keep private data and credentials out of the report.
