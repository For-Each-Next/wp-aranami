# Consistency checks

Use `/checks/` to review disagreements between saved wiki sources. The header's
Tools menu links to this page. Opening and filtering worklists reads saved
results from background collection. Review the evidence and make any edits in
Wikipedia.

The checks page groups findings by issue type in numbered tables, with update
times and independently known coverage. Select a linked article to visit
Wikipedia or its summary to open the evidence and proposed changes. Large
worklists show the first ten articles with a link to browse the full worklist.

| Worklist | What the evidence establishes |
|---|---|
| Nomination banners | A current FA, FL, GA, DYK or peer-review discussion names a project article whose talk page lacks the corresponding verified banner |
| Recognition templates | A project FA, FL or GA assessment disagrees with the article's award-template presence |
| Project review history | A current A, AL or Bplus article lacks a matching successful action in its literal Article history template |
| Homepage history | A proven FA/GA, DYK, ITN or today-in-history appearance lacks the corresponding recorded talk-page date |
| Missing project-list entries | A certified article is absent from its manual project list |
| Extra project-list entries | A listed article has a different or unknown observed certified class |
| Quarterly statistics | The basic article expansion challenge lacks a completed quarter's static statistics row |

Project lists are checked in quality order: FA/FL, A/AL, GA, then Bplus.
The sources are the pages reached through `PJ:VG/FA`, `PJ:VG/ACC`,
`WP:VG/GA` and `PJ:VG/BPCA`. BPCA is the certified Bplus list.
Use nomination pages as evidence for the nomination checks.

Project review history checks current mainspace, nonredirect members using
their stable page IDs and normalized assessments. A and AL require a
successful WAR action, and Bplus requires BPAR. The Article history extractor
supplies the local success vocabulary. A successful action qualifies even
when its date or author is unknown. The check relies on the applicable history
action in the literal template. Missing source pages, failed reads, malformed
calls and multiple active history templates leave coverage unavailable.

Each finding retains the target, relevant article/talk links, expected metadata,
source and checked revisions when known, observation time and proven event date.
Pywikibot normalizes source titles and builds page links using the collector's
existing site instance. A missing page, failed request or unsupported source
layout produces an unavailable check.

A homepage-history check requires a confirmed past appearance. A GA display
report row qualifies with a positive display count and one exact date no later
than the scan cutoff. Repeated DYK/ITN/anniversary dates must cover the proven
event. The live FA/GA template
accepts one active date. Use the latest appearance as that value, and retain
earlier dates in a date-only comment. Legacy comma-separated dates remain
readable. Verified legacy dated notices can satisfy the equivalent history
evidence. ITN notices use the same six date slots and named-parameter
precedence as retained talk history. A recorded date with only an optional
link or revision missing stays off the worklist. A repair for another issue
can include that metadata when its source is verified. Use the reported
coverage and configured scan window to interpret recent DYK, ITN and
anniversary results.

Use the issue checkboxes to narrow Talk-page banner fixes. Findings describe
the issue and retain the article's evidence and repair. Homepage appearances
use a numbered list, with the date, expected field and linked source together
on each row. Findings without appearance records link the pages or revisions
used in their check. The footer shows the current result range and lets you
jump to another page.

The filters and pager use ordinary GETs. The browser can request just the
Talk-page banner fixes section from the same URL with
`Accept: application/vnd.aranami.checks-history+html`. The server validates
the same controls and renders the same section as a full document. The
returned range, links and language choices describe the selected page.
The browser warms fragments covering up to 200 findings on either side of
the displayed page and reuses fresh fragments on a jump. A recently visited
selection can be revalidated with a conditional GET. The saved validator
includes the selected findings, talk heads, exact revision metadata for
visible proposals and localized title inputs. An unchanged selection can
return a bodyless 304 without preparing any proposals or evidence.
An invalid or unavailable fragment leaves the current findings visible for retry.

Each web worker reuses one validated, grouped projection and the current
compact talk heads. Atomic replacements invalidate the affected inputs.
Only visible articles resolve their proposals or format evidence. Each
representation checks saved talk-head and exact revision metadata before
including a prepared proposal. A new restriction removes the proposal
from all representations while keeping the finding and its evidence links.

Repeated FA/GA dates use a date-only comment with a trailing comma before the
active date, as in `maindateGA = <!-- 2015-04-08, --> 2026-06-26`.
Older comments without a trailing comma are accepted. DYK, ITN and anniversary
entries use numbered slots. A history repair can move legacy DYK fields
together into a free slot. The collector reports missing appearance data and
supported notice conversions. Copying existing DYK values to numbered alias
fields is optional cleanup within a history repair. The worklist also
suppresses older saved findings that only propose copying these aliases.
Archive hooks can fill missing entries when the subject and dated round
match. Ambiguous matches stay empty.

Standalone DYK notices can produce a complete Article history suggestion when
no active history call exists. A removal count appears only when the known
legacy dates, hooks and populated metadata can be preserved safely. Select the
source text manually when Clipboard API access is unavailable.
The prepared repair removes a standalone ITN notice once its dates and any
revision links are represented in Article history.

Multiple active history templates require manual review for that article.
The collector retains its evidence and marks affected checks incomplete while
withholding suggested code; other articles continue refreshing normally.

Appearance evidence is retained in the shared durable article-history
Parquet alongside talk-page snapshots, with distinct source identities. The
timestamped `consistency/` projection holds the page's current findings. The
initial scan inventories every dated FA/GA archive page through the previous
UTC day and retains a separate wiki-wide archive with stable subject IDs and
exact source revisions. Daily passes append newly completed dates. The durable
ledgers record confirmed past appearances. The homepage showcase uses recorded
displays. The newsletter preview uses separately saved schedules for the next
two UTC dates. Other homepage source scans retain their documented bounds.

ITN uses the first revision of each continuous display of a bold subject.
After reading the complete configured window, the check replaces superseded
ITN homepage evidence for the current project members in that window. A failed
read leaves retained evidence available for the next pass.

The dated archive reader accepts verified introduction transclusions,
historical simplified/traditional roots and project-namespace aliases,
the old `/s` and `/摘要` positional subject wrappers, direct introductions,
and redirects to introduction pages. In direct prose, read the explicitly
bold subject after introductory text, image captions and conversion metadata.
Later links belong to the body. The corrected Cleopatra display source retains
its unlinked bold title even though a later editor disputed its GA selection.
Award status and a recorded homepage display remain separate observations.

Daily sources can reuse another dated source. The reader follows at most
eight references, rejects cycles and retains the outer source's display
date and revision. Existing text from the same inventory is reused before
another read. Unsupported or ambiguous sources fail the inventory without
advancing its coverage or replacing its previous complete generation.

Alternate dated roots redirect to the same canonical dates. Reference
revisions include the
[former featured root](https://zh.wikipedia.org/w/index.php?oldid=52642498),
[featured summary wrapper](https://zh.wikipedia.org/w/index.php?oldid=52777241),
[good summary wrapper](https://zh.wikipedia.org/w/index.php?oldid=31145059),
[bold formula lead](https://zh.wikipedia.org/w/index.php?oldid=19446787),
[line-boundary bold lead](https://zh.wikipedia.org/w/index.php?oldid=10868644),
[dated source reuse](https://zh.wikipedia.org/w/index.php?oldid=22181271),
and [the delinked title](https://zh.wikipedia.org/w/index.php?oldid=92425867),
corroborated by its
[display-day source](https://zh.wikipedia.org/w/index.php?oldid=15181986).
The format adapter in `tasks.zhwiki.legacy` returns the standard
archive schema used by HTML and report rendering.

## Review a prepared talk-header repair

Open the `/checks/` finding's **Homepage appearances** or **Sources used in
this check** to review its sources alongside the current talk page.
[Wiki repair review skill](../../.agents/skills/aranami-review-wiki-repairs/SKILL.md)

Each repair dialog describes which template to edit in the opening section
of the talk page and displays suggested wikitext when available. **Edit manually**
opens the source editor as a secondary action. Expand **Source changes** to
compare the checked and proposed `Article history` source. The comparison
shows individual changed parameter values when the fields are
unambiguous, or changed source lines within that template. Both comparisons
use the dialog width. The dialog labels missing parameters and empty values
separately. Long excerpts are bounded. **View complete Article history
comparison** opens the full checked and proposed template in Aranami.
Other template changes and ordering appear in Wikipedia's native diff.

Install or update the Aranami Tampermonkey script from the message at the top
of `/checks/`. **Repair** opens section 0 in a new tab and hands the complete
proposal to it through the script's local storage. **Open repairs on this page**
opens the prepared repairs on the current filtered page in background tabs.
The script verifies each talk revision and the editor's original text, fills
the complete source and edit summary, and opens Wikipedia's native diff. A missing or expired handoff
can be retried from the worklist.
Review the full diff before deciding whether to publish in Wikipedia. The
prepared summary ends with ` [[toolforge:aranami|🌊]]`.

A finding with a newer or restricted source revision waits for a fresh
check. Findings without a complete proposal can still show suggested
wikitext from saved evidence. Suggested fields omit unknown values such as
unverified Did You Know hooks. Compare those suggestions with the live talk
page before using them. The manual source editor, evidence and suggestions
are available without the script.

The collector resolves Chinese banner names and redirects, including simplified
and traditional forms, and orders recognized top-level source slots using
[Wikipedia:讨论页版面布局](https://zh.wikipedia.org/w/index.php?title=Wikipedia:讨论页版面布局&oldid=95581636).
The repair renames a lone literal `WikiProject Electronic games` banner to
`WikiProject Video games` and preserves every parameter.
Nominations and navigation precede talk headers, notices and content guidelines;
history and milestones precede project banners, requests, contributor notices,
tasks, attribution, metadata and archives. Biography banners lead other
standalone project banners, and manual categories follow the banners. Verified
`DC8/talk` through `DC24/talk` notices follow Article history, retaining every
literal parameter and their independent category behavior. Equal-rank
calls retain their source order. Unknown templates, comments and prose stay in
their source slots. The cleanup removes unsupported literal parameters
from verified standalone or nested Video games banners, and migrates
`Genshin` to `MiHoYo` using the effective taskforce value. It also checks
project talk pages without homepage appearances.
The corrected Article history follows this order even when an existing layout
has conflicting known groups. New ordering plans require a normal source
collection; older saved plans retain their checked insertion boundaries.

## Quarterly fill suggestions

The challenge checker recognizes static completed-quarter rows and ignores the
automatic today row. Missing rows show the fields to fill: six quality groups,
Top/High counts, total, Start-or-better percentage, quality index and English
comparison count.

Suggested Chinese counts require an exact quarter-end project observation.
FA/FL/A/AL share the top group; GA/Bplus share the next group; B/BL, C/CL,
Start/List and Stub/SL/Unassessed form the remaining groups. Their quality
weights are 10, 8, 7, 5, 3 and 1. Only Top/High importance contributes.

Suggestions identify their saved data date and actual observation time. They
are snapshot-derived figures; the wiki's live category-count module can differ.
Only counts from the quarter's own boundary can fill its row. The display marks
missing historical membership or an absent independent English count as unknown.

## Freshness and availability

Consistency checks run in the background on their own hourly freshness cycle.
Daily collection uses the committed project observation; later hourly checks
may use temporary current membership. Each check reports its own coverage.
Findings that fresh evidence resolves leave the worklist on collection.
The last complete dataset remains visible if a later refresh fails. Follow the
source links to check for changes since collection before editing.
