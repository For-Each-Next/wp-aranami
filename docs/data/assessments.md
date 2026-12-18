# Project assessments and attribution

Choose the evidence that answers the question. A page can have a current grade,
a dated review and a different date for the matching banner edit. Use the
subject page ID within its wiki to follow the page through a rename. Keep the
talk page ID, talk revision and article revision separate.

| Question | Evidence |
| --- | --- |
| Which pages belong to the project now? | The latest complete [Replica observation](../../src/runtime/fetch/project_data.py) for that wiki and project |
| What changed between completed UTC days? | Adjacent [project snapshots](../../src/data/project_data.py) and the [assessment log](../../src/tasks/zhwiki/assessment_log.py) |
| When did the project banner enter this grade? | A continuous sequence of exact talk revisions |
| When did a review succeed or a grade get withdrawn? | Recorded outcomes in [Article history](../../src/data/articles/history_store.py) |
| Who contributed text that survives today? | Public revisions through the exact article revision selected for the [project directory](../webservice/quality-analysis.md) |

## Preserve the source vocabulary

[Project configuration](../../src/shared/config.py) selects `zhwiki` / `电子游戏`
and `enwiki` / `Video games`.
[Profile lookup](../../src/shared/assessment_profiles.py) tries the exact wiki
and project, then the wiki default, then a vocabulary built from observed
values. The
[Chinese profile](../../src/shared/profiles/assessments/zhwiki.json) includes a
project override. The
[English profile](../../src/shared/profiles/assessments/enwiki.json) uses the
site standard.

Keep `pa_class` and `pa_importance` as observed. Class describes quality or
page type. Importance describes project priority. Empty English class maps to
`Unassessed`, a null means the value is absent and an unfamiliar spelling
remains available for inspection. Exact label lookup can return unknown for
article status. For display or grouping, resolve aliases into separate columns.
For example, Chinese `甲级列表` has code `AL` and article group `A`. Compatibility
labels, rank, display order and colors have separate purposes.

[Parquet encoding](../../src/shared/support/assessment_encoding.py) declares
raw labels in profile order followed by sorted extra values. Readers restore
the saved Enum declarations before validating and decoding to strings. This
preserves earlier vocabularies across configuration changes. The six configured
Chinese task forces are membership flags on the parent observation. The reader
restores their names, preserving the difference between unknown membership and
an empty list.

## Compare observations

The first complete capture on each UTC boundary date supplies the preceding
day's snapshot. For the first boundary, 3 November 2026, the paths are
`data/archive/20261102.parquet` for Chinese and
`data/raw/enwiki-20261102.parquet` for English. Use the actual source timestamp
for freshness. The [assessment adapter](../../src/data/project_assessments.py)
accepts the completed day and advances it by one day for the project store.
Earlier compact files may lack titles, namespaces or redirect flags. Leave
missing historical facts unknown.

The log compares page IDs for additions, removals, renames and changes in class
or importance. The first boundary and a missing adjacent snapshot start a new
baseline. A gap cannot establish that nothing changed. The saved proposal and
published baseline remain separate through failed saves.
[Assessment lists](../../src/tasks/zhwiki/assessment_lists.py) take membership
from talk categories and join grades by subject ID from the current Chinese
observation, independently of the daily log.

For Chinese daily totals, count actual redirects separately first. Among
remaining pages, mainspace pages count as articles unless the profile
identifies a nonarticle class. Custom grades can therefore enter totals even
when the directory has no matching grade. Reclassifying nonarticles in a legacy
summary can leave article importance unknown when only marginal totals survive.

## Establish dates

[Banner facts](../../src/data/articles/assessment_facts.py) bind a literal
reading to the wiki, talk page, revision, text digest and parser context.
Chinese [banner rules](../../src/tasks/zhwiki/assessment_banner.py) prefer an
explicit project class, allow a blank class to inherit a header shell class and
select the highest recognized project grade. In Video games history,
legacy `D` or `丁` maps to Start and `Substub` or `小小作品` maps to Stub.
An unrecognized literal class is explicit Unassessed. A dynamic or
ambiguous parameter and an inaccessible revision still leave the class
unknown. These rules preserve the original values in source snapshots.

After the [WPBS inheritance reform][wpbs-reform], a verified blank effective
class can be auto-assessed. The project observation can confirm a current
automatic grade, including List when the title ends in `列表`. The
[automatic rules][pjbs-class] can also derive a grade from article
content or recognition. A grade observed in PageAssessments comes with
its actual observation time. Recover changes from retained observations
and keep periods without supporting evidence unknown. Use dated
historical evidence to establish a past transition.
The [English parser](../../src/tasks/enwiki/assessment_dates.py) checks
the active lead and leaves conflicting direct and inherited grades unknown.

[wpbs-reform]: https://zh.wikipedia.org/wiki/Wikipedia:公告欄/存檔/2024年
[pjbs-class]: https://zh.wikipedia.org/wiki/Module:PJBSClass/main

-  Chinese [assessment spans](../../src/tasks/articles/assessment_history.py)
  cover half-open UTC intervals. Adjacent equal states merge. The newest edit
  in a second determines that second's state. `not-listed` confirms banner
  absence. `hidden`, `unparseable` and `gap` leave coverage unknown. Only a
  finished scan replaces the published history.
-  For Chinese `FA`, `FL`, `A`, `AL`, `GA` and `Bplus`, the
  [current report](../../src/data/articles/current_quality.py) requires a
  matching talk head and a known different grade or confirmed banner absence
  immediately before the latest continuous grade.
-  Other Chinese directory grades and supported English grades use a
  [backward scan](../../src/tasks/articles/b_entry.py) from the selected head.
  A known predecessor proves entry. A run reaching parent zero can supply the
  earliest visible date. A missing parent, hidden text or a mismatched head
  prevents inference across that boundary.

[Chinese review dates](../../src/tasks/articles/quality_analysis.py) follow
numbered actions within each history template. Independent histories require
consistent dated endings. A withdrawal, conflicting latest outcomes or a future
date can leave the date unknown. A-class articles and lists share `WAR`
evidence. [English promotions](../../src/tasks/enwiki/quality_dates.py) use
successful review actions with a GA template fallback.

If a Chinese review supplies a date without a unique `oldid`, the collector can
select the last visible article revision through the end of that UTC day. For
an unreviewed grade the cutoff is the banner edit timestamp. Treat these
reconstructed versions as estimates. Current credit always targets the selected
article head.

## Count historical grades

The [history projection](../../src/data/articles/quality_history.py) takes the
latest saved talk observation per subject page, breaking ties by revision ID.
The event table retains undated actions, actions before 2001 and actions after
that page's UTC observation date. Exclude them from both charts.

Each quarter carries forward one active grade per page. The latest recognition
wins, with the highest grade first on a shared date. Withdrawing that grade on
or after the recognition date clears it until a later recognition. A withdrawal
of a different grade leaves the active grade in place. At each year end, count
new recognitions only for pages still holding a grade gained that year.
The latest UTC observation in the archive closes the final quarter and year,
even if the calendar period is incomplete.

## Measure surviving contributions

[Local replay](../../src/tasks/articles/local_authorship.py) follows ordered
public history through the selected article revision.
[Tokenization](../../src/tasks/articles/token_attribution.py) keeps each Han
character, groups other letters, numbers and combining marks into runs, and
keeps remaining nonspace characters individually. It preserves case and markup.
The matcher keeps unchanged edges, then seeks contiguous runs in the changed
region. A moved run can retain its origin once. Exact text reverts recover the
earlier sequence. Partial restorations can reuse deleted runs or a single token
of at least four characters.

Repeated text can have several plausible origins. Skip a historical edit
when the public Replica confirms its text is hidden. Use the preceding
public body across this gap only when the recorded parent IDs connect
them through the omitted edits. When the omitted chain reaches creation,
the first public body starts the replay. An absent or unverified public
body still defers replay. New material with no verified predecessor can
lack an owner. When a public edit has a confirmed hidden actor, give its
surviving contribution to one virtual owner. A missing or blank actor
without that confirmation leaves material uncredited. This estimates
survival within one page's recorded history. It cannot establish who
wrote imported text, performed research or proposed a review.

[Byte scoring](../../src/tasks/articles/authorship_text.py) aligns surviving
tokens to exact UTF-8 source positions. Raw attributed bytes include
references. Eligible bytes exclude recognized reference tags, citations,
reference lists and reference sections through their next peer or higher
heading. Comments and other markup can still count. Whitespace has no token
owner. Chinese stored shares use all eligible source bytes including unassigned
bytes. Public directory shares divide by the sum assigned to editors and the
virtual owner. Its bytes and prose stay in the article totals. Exclude it
from editor counts, named contributions and account activity.
[English attribution](../../src/tasks/enwiki/directory.py) requires aligned
prose and an owner for every eligible nonspace byte.

[Prose extraction](../../src/tasks/prose.py) applies the same rules to
article and list wikitext. Paragraphs contribute visible text regardless
of grade. Headings, table headers and captions, definition terms, image
captions, references, navigation and trailing source sections contribute
no prose. A list item, definition description or table cell can contribute
its full sentences. Require sentence punctuation, words outside link labels
and at least eight weighted units in an ordinary structured fragment. Ignore
common names' abbreviation periods. Explicit paragraphs and recognized summary
fields can provide short prose.

Estimate shorter informative fragments in known template notes, in simple
table columns headed Notes or Description (including translated labels), and
in structured items that express a relationship such as a remake or a port.
Known game release fields can contribute year–platform combinations. Alternate
titles and named roles can contribute inside recognized notes. Drop their field
labels before counting. Give qualifying supplemental fragments half their
ordinary units, rounded down and capped at twelve units per fragment. A
standalone date, pure linked title, identifier, placeholder or unrecognized
catalogue field contributes no estimate. A table with spanning cells keeps its
ordinary sentence and relationship rules if its column roles are ambiguous.

Recognized templates supply displayed fields and inline wrappers supply their
displayed text. Arbitrary transclusions, template metadata and references stay
out of the measurement. Ignore wiki emphasis when parsing structural
boundaries so unpaired apostrophes cannot merge cells. Apply the same estimated
units at their actual source positions for contribution scoring. Store the
byte size of the selected visible text separately from the weighted count.
Chinese
[counting](../../src/shared/support/words.py) gives one unit per supported CJK
letter and two per other letter run or decimal block. English counts each once
after masking references. Thus `游戏 Game 42` contributes six Chinese units or
four English words. A run belongs to the token containing its first counted
character. Failed alignment leaves attribution uncertain. A measured zero is
valid.

For a contribution period in either directory, use the UTC date of
the public revision that first supplied each surviving token. A move or
restoration keeps its original date wherever replay preserves its origin.
Removed text and tokens without a public owner contribute nothing. Count
prose and raw bytes on the same source positions as the full measurement.
A reference can contribute raw bytes and zero prose.

Apply the usual main and significant thresholds to the whole current
revision. Within the selected articles, count a registered main author's
article once if any attributed raw bytes originated in the inclusive
period. Sum only the period's prose and raw bytes on that account's
significant articles. An absent endpoint leaves that end open. A missing
daily breakdown cannot establish a period match. Unfiltered credit and
account activity remain independent of these dates.

The Chinese directory calculates **Weighted contribution** from those
same measured prose counts. For each selected page, divide the editor's
prose by 1,000 and multiply by the current grade's weight. Add the
products. For example, 10,000 characters of B-class prose score 60. Use
the saved grade even when a contribution period is set. Lists share their
article group's weight.

| Grade | Weight |
| --- | ---: |
| Unassessed, Stub, SL, Start, List | 1 |
| C, CL | 3 |
| B, BL | 6 |
| Bplus | 9 |
| GA | 11 |
| A, AL | 16 |
| FA, FL | 20 |

Skip missing measurements. A total with no measured prose is unknown.
Keep a measured zero. Recalculate from saved evidence for each selection
without changing the underlying credit or storing a new source fact.

The [public editor history](../../src/shared/sources/quarry/revisions.py)
also counts public revisions per editor through each selected Chinese
article head. This includes minor edits and reverted changes. Sum these
counts across the selected articles. The contribution period limits
surviving prose and source bytes. The edit count covers the full public
history of those articles through their saved heads.

## Retain and withdraw evidence

[History acquisition](../../src/tasks/articles/source_history.py)
reuses the selected revision prefix or appends a verified chain from
the saved anchor. A changed anchor or broken parent chain can require
another full history read. Replay keeps the original revision and parent
IDs for body verification. A target with confirmed hidden text remains
unavailable. Replay works through groups of 50 revisions and can fetch
at most two batches of missing bodies per replay. Exhausting the budget
defers credit. A later pass can resume from a verified checkpoint.
Tests cover
[moves, reverts and copies](../../tests/unit/test_token_attribution.py)
and [current evidence](../../tests/unit/test_current_authorship.py).

The
[current Chinese evidence store](../../src/data/articles/current_authorship.py)
keeps targets, membership, contributor evidence, attempts and public
editors as separate tables. Look up credit by page, revision and scoring
contract. The contract identifies the shared prose extraction. A retry timestamp
records an attempt, even when no valid attribution could be stored.
Creator records and editor attempt status have separate selections.

Successful prose counts are shared by current directories and historical
timelines. Under `data/parsed/`, each
`article-prose-measurements--<shard>.parquet` covers a revision range
identified by integer division of revision ID by 100,000. English files
add the `enwiki-` prefix. Keys include page ID, revision ID and
measurement contract. The contract captures the algorithm, parser
version and extraction policy. A recorded zero survives a change in
membership, subject to visibility and ownership checks.

The Chinese [scope ledger](../../src/data/articles/scope.py) records absences
after complete, nonempty observations. Departures preserve historical evidence.
Existing deletion markers block delayed writes until a page returns. Historical
redirects keep their own IDs. The
[milestone inventory](../../src/data/articles/milestone_store.py) keeps source
credits, computed authors and field-level gaps separately. A grade observed
without a listing date stays undated.

[Replay checkpoints](../../src/data/articles/attribution_checkpoints.py) under
`data/attribution-checkpoints/` retain token text, reversible edits and digests
by wiki and page. Reuse requires matching revision IDs, timestamps, parents and
visibility. Changed inputs truncate the affected suffix.
[Prose measurements](../../src/data/articles/prose_measurements.py) also
require the same parsing policy.

[Invalidation](../../src/data/revision_invalidations.py) withdraws affected
evidence after verified restrictions, transfers or history changes. A
restriction can expire prepared pages and force a new scan at an unchanged
head. A withdrawn talk observation blocks fallback to an older public version.
Preserve durable evidence during [cache maintenance](caching.md). See the
[revision mirror](project-revision-mirror.md) and [storage guide](storage.md)
for the underlying records. Live changes require explicit maintainer
authorization.
