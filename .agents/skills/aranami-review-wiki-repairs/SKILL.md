---
name: aranami-review-wiki-repairs
description: Review one Chinese Wikipedia talk-page banner repair from Aranami's /checks/ worklist. Use to verify the finding's sources, read the complete proposal, or prepare a section 0 diff for the editor.
---

# Review an Aranami wiki repair

Find the article under **Talk-page banner fixes** on `/checks/`. Use the
issue filters and pager to locate it. Open **Sources used in this check**
and **Homepage appearances** when present. Identify the checked talk
revision (`oldid`), the affected template or fields, and the source page
or revision that supports each change. Distinguish the event date from
the check time. Compare the evidence and checked revision with the current
talk page before preparing an edit. [Checks worklist](https://aranami.toolforge.org/checks/)

## Read the finding

- **Prepared edit.** Review the `Article history` changes on the card.
  A missing parameter and an empty value have different meanings. Use the
  current card's `aranami-action-id`, the SHA-256 digest identifying its
  saved plan. **View complete Article history comparison** on shortened
  previews shows both complete templates at `/checks/?repair=<digest>`.
  Review the full section's changes in Wikipedia's native diff.
- **Suggested manual edit** or **Manual review.** Choose **Edit manually**
  to inspect the current section 0. Verify suggested changes against the live
  source. Leave unknown values such as unverified DYK hooks alone. Resolve
  multiple active `Article history` templates in context before editing.
- **Fresh check needed** or an expired detail. A 410 detail response means
  the checked revision changed or became unavailable. A 404 means the plan
  is unavailable in the current results. Return to `/checks/` and reselect
  the latest matching finding. Set aside the old digest and wait for a fresh
  check if there is no current prepared plan. The remaining source links can
  support a manual review of the current talk page.

## Prepare the native diff

Use **Edit with this proposal** to open the Chinese Wikipedia source
editor at section 0. For prefill, install or update the Aranami Tampermonkey
script through **First-time setup**. Evidence, the full proposal and the
manual source editor are available without the script. The helper checks
the talk page, base revision and timestamp, the original section, and that
the editor text and summary remain untouched.
On a match it fills the complete section and summary, then opens the native
diff. The prepared summary ends with ` [[toolforge:aranami|🌊]]`.

Check the native diff against the evidence and original section. Confirm
that the intended fields, dates and template changes are correct and that
unrelated text, comments and metadata are preserved. If the editor shows a
stale notice, reselect from the latest checks. Preserve existing drafts if
the helper reports that the text or summary changed.

For a review or preparation request, report the talk page, checked revision,
source links and specific change or blocker. Leave any prepared diff for the
editor's decision. Save the reviewed edit through MediaWiki only with the
user's explicit authorization for that edit. Verify the resulting revision
after saving.

[Maintenance checks](../../../docs/webservice/maintenance.md#review-a-prepared-talk-header-repair) ·
[Repair workflow](../../../docs/workflows.md#review-a-proposed-wiki-edit)
