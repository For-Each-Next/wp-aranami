---
name: aranami-review-wiki-repairs
description: Review Aranami maintenance findings and proposed Chinese Wikipedia talk-page section 0 edits, including the userscript handoff to a native diff.
---

# Review one proposed correction

Read [maintenance checks](../../../docs/webservice/maintenance.md).
Use supplied evidence or offline fixtures. Obtain explicit maintainer
authorization before any live review or edit.

1. Identify the rule, subject, talk page, revision, timestamp and
   evidence. Check each appearance, hook, date and source revision.
   Report incomplete or contradictory evidence separately.
2. Inspect the entire original and proposed section 0. Verify template
   names and parameters, numbered fields, retained notices, ordering,
   comments and unrelated text. Preserve human edits. Withhold changes
   where the target or history template is ambiguous.
3. A prepared action must match its ID, page, public revision, timestamp
   and original text. Preserve the ten-minute single-use ticket,
   approved origins, MonoBook safe-mode source editor and section guard.
   Keep a user's existing draft or summary untouched.
4. Compare the native MediaWiki diff and attributed edit summary.
   The script opens **Show changes**. Leave publication to a separate
   explicitly authorized decision. Refresh stale evidence before retrying.
5. Record the checked IDs, proposed differences, remaining uncertainties
   and disposition without including private browser storage or tokens.

For implementation work trace [collection](../../../src/tasks/zhwiki/consistency.py),
[rendering](../../../src/updater/services/zhwiki/consistency_repairs.py)
and the [browser script](../../../frontend/consistency-repair.js).
Test expired, stale, ambiguous and edited cases with
[offline browser fixtures](../../../tests/toolforge/test_consistency_userscript.cjs).
Run [verification](../../../docs/development.md) after rebuilding.
