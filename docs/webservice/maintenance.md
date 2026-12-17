# Review maintenance findings

Choose **Tools → Maintenance tag checks** at `/checks/`. Each row groups
findings for one page within a check. Open **Repair summary** for the talk
page, evidence, appearance dates and any checked revision links. Compare
the observation time with the source before deciding whether a change
is still needed. Obtain explicit maintainer authorization before making
any live change.

The coverage line distinguishes complete, unavailable and unsupported
checks. Only completed checks can confirm that there are no discrepancies.
An empty search result applies only to the selected filters.

**In the news** checks cover headlines and ongoing news. Exclude
`Template:Itn/Recentdeaths` from the dates, links, evidence and proposed
`Article history` changes. Keep existing editorial entries and standalone
`ITNtalk` notices for dates supported only by recent deaths. Other
appearances of the same article, including independently verified ordinary
news on the same day, remain eligible for their own repairs.

## Find a worklist

The overview shows up to ten rows per group with a link to longer lists.
**Talk-page banner fixes** has its own filters and pager. The full lists
use `/checks/?task=` followed by one of these values.

| Task | What to compare |
| --- | --- |
| `consistency_nomination` | Recorded nominations and their talk-page banners. Reassessments on shared nomination boards are excluded. |
| `consistency_award` | Recognized featured articles, featured lists and good articles and their article markers. |
| `consistency_history` | Main Page appearances in `Article history`, old notices and project banner names or parameters. |
| `consistency_quality_history` | Current project grades and successful review actions recorded in the history template. |
| `consistency_project_list_missing`, `consistency_project_list_extra` | Graded articles and the project lists that should contain them. |
| `consistency_quarterly` | Completed UTC quarters and challenge table rows. Each result represents a project page. |

[Quarterly suggestions](../../src/tasks/zhwiki/consistency_quarters.py)
use quarter-end snapshots. Leave unknown values unresolved. The quality
index is the weighted mean of six grade groups, from FA/FL/A/AL at 10
through GA/B+ at 8, B/BL at 7, C/CL at 5, Start/List at 3 and
Stub/SL/Unassessed at 1.

### Filter talk-page fixes

For example, `/checks/?issue=dyk&issue=news&size=20#consistency_history`
shows articles with either kind of issue. Matching articles retain **all**
their evidence. The newest affected appearance comes first, with undated
results last. Select **Apply filters** after changing the checkboxes.

- Repeat `issue` with distinct values from `featured`, `good`, `dyk`,
  `news`, `anniversary`, `banner` and `other`. Omit the field for all
  issues. A single blank `issue=` represents no checked options.
- Use a positive `page` and `size=10`, `20` or `50`. The first page
  and ten results are the defaults. Oversized page numbers select the last
  page. These controls affect only this section.

The [browser pager](../../src/webservice/public_html/consistency_history.js)
requests the same route with `Accept: application/vnd.aranami.checks-history+html`.
It checks the language, generation and ETag before replacing the section
and language links. A matching validator returns 304. A changed source
during rendering or unavailable history can return 503. Reload the whole
page to get a consistent set of results. The forms also work as ordinary
GET requests.

### Search a full list

For example, `/checks/?task=consistency_award&q=Mario&limit=20` searches
titles without case sensitivity. The [selection parser](../../src/webservice/presentation.py)
also supports the following scalar URL parameters. Use `limit` on a task
and `size` on the overview.

| Parameters | Values and behavior |
| --- | --- |
| `q`, `regex` | Up to 200 characters, literal by default. `regex=1` enables case-insensitive Rust regular expressions. |
| `page`, `limit` | Positive page number and 10, 20 or 50 rows. Defaults are 1 and 10. |
| `sort`, `order`, `seed` | `oldest`, `title`, `class`, `importance`, `size` or `random`. Order is `asc` or `desc`, defaulting to descending for class and importance. Keep the generated 16-digit lowercase hexadecimal seed for stable random pages. History keeps its date order. |
| `quality`, `importance`, `genre` | Use [project grade codes](../../src/shared/profiles/assessments/zhwiki.json) and `all`, `article` or `list`. List grades are grouped with the corresponding article grade for comparison. |
| `quality_op`, `importance_op` | `eq` by default, or `gte`, `lte`, `range`. Supply the other inclusive endpoint in `quality_to` or `importance_to`. |

Malformed controls return 400. An unknown `consistency_` task returns 404.
A task with unavailable saved observations returns 503.

## Review a proposed change

Use the contents menu or the `#` next to a heading to jump to a check.
Open **Repair summary** and use the `#` next to the article title to
copy a Toolforge link to its details on the selected results page.
Opening that link displays the same finding if it is still on that
page. Close the dialog to return to its row. A refreshed list can move
or resolve a finding. An absent target leaves the results visible.
The white **Edit manually** button opens the wiki editor in a new tab.

1. Expand **Homepage appearances** or **Sources used in this check**.
   Check the relevant dates, hooks, links and revision IDs. A finding
   can include several appearances of the same article.
2. Inspect **Source changes** when available. It compares fields or
   literal lines of `Article history`. The preview distinguishes a missing
   parameter from a blank one. For shortened excerpts follow **View complete
   Article history comparison**. Banner-only edits can have no template
   comparison. The Wikipedia diff covers the entire proposed lead.
3. For **Suggested manual edit**, compare the suggested wikitext with
   section 0, the text before the first heading. **Copy wikicode** is
   available for complete suggestions. Check numbered replacements before
   removing obsolete fields or standalone `DYKtalk` and `ITNtalk` notices.
   Multiple active history templates need manual review.
4. For **Prepared edit**, use **Get aranami-helper** to install or
   update the Tampermonkey script from `/aranami-helper.user.js`, then
   reload checks. **Repair** opens one Chinese Wikipedia source editor.
   **Repair this page** in the history table header opens background tabs
   for eligible rows on the displayed page. Review each diff separately.
5. Check the article, talk page, complete diff and attributed summary.
   The script presses MediaWiki's **Show changes** button. Publication
   requires a separate decision in Wikipedia. Close the tab to discard
   a proposal. If the source changed or the proposal expired, return to
   the latest checks and compare the evidence again.

When updating a checked `Article history` template, the proposal omits
unnamed parameters containing only whitespace or no text, including a
line with a lone `|`. The comparison shows these as empty values being
removed. Later positional values keep their original numbers. Explicit
numeric and named fields still follow the checked plan. Comments count
as content. A nonempty positional value with surrounding whitespace
still requires manual review because naming it would trim that text.

[The userscript](../../frontend/aranami-helper.js) reads a compressed
packet embedded in the selected button. It stores the packet under a
single-use ticket for under ten minutes and passes the ticket in the URL
fragment. The talk-page target is the Chinese Wikipedia section 0 source editor
with MonoBook and safe mode. The script checks the talk namespace, title,
revision, timestamp, available page IDs, original text and empty summary
before filling fields. A stale base, existing draft, missing editor or
invalid ticket stops the handoff. Preserve any draft and use the manual
review link if needed.

The prepared summary for a userscript handoff ends with the
`[[toolforge:aranami|🌀]]` attribution. The proposal and the native
editor use the same summary within MediaWiki's 255-byte UTF-8 limit.
Aranami applies the current attribution when serving retained proposals.

### Verify a project list diff

Choose **Add entry**, **Remove entry** or **Fix redirect** in the action
column to preview a single list change. When an addition needs a date
or subsection, the details open first. Fill in the missing information
and choose **Add entry**. If a row covers several lists, use **Choose
list** to review them separately. Compare the checked revision and
proposed edit summary before continuing. **Edit manually** opens the
entire checked list, including when a safe proposal is unavailable.

For the four [reviewed quality lists](../../src/shared/review_sources.py)
the same ticket carries one `edit_project_list` action. It opens the
full Chinese Wikipedia source editor for the checked list in namespace
102. The script verifies the list title, page and revision IDs, edit
timestamp and SHA-256 of the UTF-8 source with LF line endings. If the
editor supplies one extra final newline, the script accepts it only
when the text still equals the textarea's initial value and removing
that newline recovers the exact checked source. It checks the form,
text and summary again after computing the digest. A changed draft,
unsupported row or ambiguous destination stops the operation.

An addition requires a valid listing date and, on a categorized list,
one of the saved subsections. The script follows the row's grade icon
and places the new entry in descending date order. Removing the last
entry of a current grade restores its `（無）` marker. A redirect fix
changes only the target of the checked link and preserves any explicit
label. Check the one-row change and attributed operation summary in
**Show changes**. The script leaves nomination and former-content
sections untouched and never saves the edit.

The default summary starts with `+[[Article]]` for an addition,
`-[[Article]]` for a removal, or the old and new links for a redirect.
Include an anchored review link when the dashboard retains one
compatible signed decision for the same subject and grade. The decision
must precede the finding. For a removal it must follow the recorded list
entry date. For an addition with a known entry date it must match that
date. When the review is unavailable or ambiguous, the summary uses
the article change and attribution.

## Trace a missing action

[Collection](../../src/tasks/zhwiki/consistency.py) records evidence.
[The updater](../../src/updater/services/zhwiki/consistency_repairs.py)
constructs the proposed text from checked template spans.
[Snapshot preparation](../../src/runtime/fetch/consistency_repairs.py)
retains complete input and output pairs in
`data/parsed/consistency-repairs.parquet` before saving the bounded
`data/parsed/dashboard.json`. Checks use the fuller result only if
`checked_at` matches. A compact dashboard can carry only a summary.
[Revision metadata](../../src/data/caching/repair_metadata.py) lets the
web service withhold actions for changed heads, hidden revisions and
ownership mismatches while retaining the findings.

- `/checks/?repair=<id>` returns the native comparison. The ID is a
  64-character lowercase hexadecimal digest from a prepared proposal.
- `/api/consistency-repair?aranami-action-id=<id>` accepts exactly that
  selector. It returns schema 2 with an `action` containing `type=edit_section`,
  `section=0`, `id`, `title`, `talk_page_id`, `revision_id`, `timestamp`,
  `original_text`, `text` and `edit_summary`. The endpoint reads a saved
  proposal and accepts no replacement text.
- Both routes return 400 for invalid selectors, 404 for absent proposals
  and 410 for proposals whose source is no longer eligible.

See the [saved-result tests](../../tests/toolforge/test_consistency_repair_sidecar.py),
[preview tests](../../tests/toolforge/test_consistency_preview.py) and
[browser handoff tests](../../tests/toolforge/test_consistency_userscript.cjs)
for offline examples.
