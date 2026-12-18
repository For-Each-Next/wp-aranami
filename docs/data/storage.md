# Runtime storage

Use the runtime home as the root for these paths. Workers normally use their
working directory. Resolve a dataset through its owner and selection metadata
before inspecting files. An interrupted write can leave files that no reader
has selected.

| Location | Owner and lifetime |
| --- | --- |
| `data/project-base/<wiki>/` | [Replica captures](../../src/data/project_base.py) for the latest quarter, first valid observation of the UTC day and an optional previous quarter. |
| `data/archive/`, `data/raw/` | [Daily project membership](../../src/data/project_data.py) and retained inputs. [Pageviews](../../src/data/pageviews.py) stores separate `members`, `daily` and `coverage` tables under `data/raw/`. |
| `data/parsed/` | Calculated reports, [article histories and milestones](../../src/data/articles/storage.py), dashboard inputs and [prepared values](../../src/data/prepared.py). Owners control retention. Store prepared objects as bounded JSON at their canonical flat paths. Validate complete object equality before retiring a superseded representation. |
| `data/jobs/`, `data/shared/` | Immutable child tables belonging to Parquet parents. Preserve both sides when moving or restoring data. |
| `data/revisions/`, `data/attribution-checkpoints/`, `data/project-revision-bodies/` | Exact revision evidence, coverage and pending invalidations, attribution replay state and private [mirror frames](project-revision-mirror.md). |
| `data/webservice/`, `cache/` | [Article List presets](../../src/data/articles/quality_pages.py) and [rebuildable caches](caching.md), including report staging and inter-worker inputs. |
| `state/`, `logs/` | Writer locks, [workload receipts](../../src/shared/toolforge/state.py), [completion records](../../src/data/runtime/completion.py), checkpoints, status and bounded logs. |

Preview writers use `dry-run/` for isolated outputs. Some readers can reuse
production observations. For example, a preview daily lookup checks production
first. Keep [runtime outputs and private configuration](../../.gitignore)
outside version control.

## Find the right project observation

For a current query, read `data/project-base/<wiki>/latest.json`. Its
checksummed schema 1 selection links `latest`, `daily` and optional `previous`
to a UTC quarter-hour `cycle`, actual SQL completion `observed_at`, extra
category coverage and a table-to-digest map. The
[eleven table schemas](../../src/shared/project_base.py) cover members,
categories, pages, templates, intersections, relationships, discovery, aliases,
redirects, activity and requested titles. Each file is
`<name>-<sha256>.parquet`.

Capture serializes writers with `.capture.lock`, reuses equal tables and
rejects backward cycles. The selector changes after the complete set is ready.
The writer then prunes unreferenced tables. A pinned quarter must match a
retained cycle. Daily selection matches the first retained observation for that
UTC date. Retained membership can lose editor names and IDs after new
visibility evidence.

For a completed day, pass the **following UTC boundary date** to
[`read_snapshot`](../../src/data/project_data.py). For example, the 2026-11-03
boundary selects the following files for 2026-11-02.

| Project | Physical file | Retention |
| --- | --- | --- |
| `zhwiki` 电子游戏 | `data/archive/20261102.parquet` | The full project archive has no rolling prune. |
| `enwiki` Video games | `data/raw/enwiki-20261102.parquet` | The writer keeps the two newest dated raw lists per project stem. |

New capture begins at the 2026-11-03 boundary and requires the actual current
UTC date. A valid existing snapshot is reused. Explicit repair can replace
invalid current-day production data. Current membership cannot fill a
historical gap. The [assessment adapter](../../src/data/project_assessments.py)
preserves older assessment-only observations. See
[assessment semantics](assessments.md).

The embedded `aranami` manifest binds the project, completed day, scheduled
boundary, actual times, task forces, assessment profile, generation, row count,
column declarations and digest of ordered source rows. Schema 2 stores
`page_id`, `page_namespace`, `page_title`, `page_rev_latest`,
`page_rev_timestamp`, `talk_page_id`, `talk_page_latest`, `pa_class`,
`pa_importance`, task-force membership, Boolean `page_is_redirect` and
`page_length`. The reader exposes revision aliases `rev_id` and
`talk_page_rev`, list columns `taskforces` and `pa_taskforces`, and an integer
redirect flag. [Report provenance](../../src/data/observations.py) records the
selected snapshot and consumed page and revision keys.

## Dashboard traffic

The schema 2 `pageviews.json` candidate and `dashboard.json` selection
keep the daily top list's date and counts. `previous_month` is the last
complete UTC month (`YYYY-MM`) before the successful observation.
Each matching daily item can include `monthly` and `yearly` objects with
the period `date` (`YYYY-MM` or `YYYY`), nonnegative integer `views` and
positive article-only `site_rank` up to 1,000. Each period has its own
[source](../development.md#pageviews-reference-cases). Preserve earlier
daily-only snapshots. The next successful download replaces them.

On publication a yearly item can gain `creation_month` (`YYYY-MM`) from
the earliest UTC edit in the retained Chinese article timeline for its
exact, visible page and revision. Omit the month if the history is
missing, unverified or later than the ranked year. Recheck the evidence
when reusing a ranking.

## Scheduled Main Page appearances

The dashboard retains `homepage_forecasts.featured_schedule` for the UTC
observation date and the next 28 dates. Each day allows one featured
assignment (`fa` or `fl`) and one good article (`ga`), up to 58 rows.
Keep the resolved project title, article URL, display date, class,
`scheduled` date kind and the dated source URL with its exact revision.
The existing FA-only records remain valid.

## News appearance evidence

The [homepage ledger](../../src/data/articles/homepage_data.py) uses
`source_title` and `source_revision` to identify the bulletin behind an
`itndate`. The [dashboard](../../src/data/website.py) also stores these
fields on news rows. Accept only `Template:Itn`, `Template:Itn/Ongoing`
and `Template:Itn/Recentdeaths`. A positive integer revision belongs to
the selected appearance start. A display already in progress at the
window boundary cannot establish its first revision. Older dashboard
rows without source information remain readable as ordinary news.

Quarterly newsletter rows keep the chosen `source_revision`. The
`homepage_sources.news.sources` list pairs each source title with its
exact `https://zh.wikipedia.org/w/index.php?oldid=…` URL. Read the
subsection from that revision's unique label. Missing or conflicting
labels leave a plain news date. Existing captures use the same format.
Today's supplemental preview rows are never written to the archive.

Newsletter homepage facts may also have a `trending` list. Each row
keeps the current project title, article URL, UTC homepage date and
positive `source_revision`. Its source list contains the exact public
`Template:Uptrends` revisions for the retained rows. An optional positive
`report_revision` identifies the public `Wikipedia:动态热门` revision
for the same traffic day and article. Its revision supplies the date
link. Older captures can omit the ranking revision or the entire list.
`complete` records coverage of the elapsed display window and ranking links.

The announcement layout keeps a single `chart_values` slot in
`chart_template`. [Layout completion](../../src/data/newsletter/subpages.py)
adapts the legacy `Pie chart new` template to the newsletter module on
a copy. New layouts retain the module's display options and replace
only its `data` argument. Counts come from the selected observation.
Main-page layouts accept matching `small` or `span` pairs for the
overview changes. Existing archives are read in place. The renderer
uses a styled `span` for both forms.

Active newsletter captures derive `new_pages_data` and January's
`new_pages_quarters` from first revision times of current project
members. The membership observation supplies both the source and grade
timestamps. Retain only the monthly and quarterly aggregates. Older
captures keep their original register counts and coverage gaps.

An annual review may contain `dyk_years` and `creation_years`. Each
is a chronological list of distinct `year` and nonnegative integer
`count` pairs through the reviewed year. The former counts dated
page appearances at the annual cutoff. The latter groups the daily Chinese
Article List population by first edit year, with the same source time
in `creation_observed_at` as the quarterly counts. Select the exact
article heads even when a later directory has become available.
Old snapshots and their cumulative first-time DYK counts stay readable.
Never derive repeat appearances from that cumulative series.

## Project list proposals

The [consistency report](../../src/data/consistency.py) can retain
`list_repair` on a `project_list_missing` or `project_list_extra` finding.
The Parquet finding's `extensions` field stores this optional object.
Its `page_id`, UTC `timestamp` and lowercase `sha256` identify the list
at the finding's `checked_title` and `checked_revision`. Hash the entire
original UTF-8 text with LF line endings, retaining trailing newlines.
In the browser handoff, require positive page and revision IDs within
JavaScript's safe integer range. Record the list timestamp with seconds
and an explicit UTC offset matching `checked_timestamp`.
Keep the source text out of the proposal. The finding's own `page_id`
and `title` identify the current article.

Accept only the audited FA, FL, A, AL, GA and Bplus `grade` values for
their respective lists. An `add` operation has a null `listed_title`,
an ISO calendar `date` when known and the ordered `sections` containing
current entries for that grade. A flat section needs no choices. Keep
at most 64 distinct labels of up to 120 characters each. A `remove` or
`redirect` operation requires the original link target without the
initial colon and surrounding spaces, its listed date and no choices.
Older findings without the extension remain readable for manual review.

## Quality history projections

The [history writer](../../src/data/articles/quality_history.py) prepares
`data/parsed/quality-history.json` and `data/parsed/enwiki-quality-history.json`
from the corresponding retained Article history archives. Each file contains
at most 4 MiB and 200 calendar years. Schema 4 keeps the event rows and annual
totals from schema 3 and adds `quarterly` rows. Each row pairs an ISO `date`
with an `active` count for every supported grade of that wiki.

Start in the first quarter of the first usable event year. Include every
31 March, 30 June, 30 September and 31 December through the latest observation
date, then append that date if it falls between quarter ends. Every December
and final sample must match the corresponding annual active totals. Both
series are empty when no events have [usable dates](assessments.md#count-historical-grades).

## Physical Parquet tables

The [storage envelope](../../src/shared/support/parquet.py) in
`aranami.storage` records schema 1, contract, generation, UTC `written_at`, row
count and physical columns. This timestamp records serialization. Source
observation and calculation times belong to the dataset owner. Compatible older
files can have an unknown write time.

[Assessment encoding](../../src/shared/support/assessment_encoding.py)
preserves raw labels with Enum declarations. Where round-tripping is lossless,
`aranami.taskforce_flags` maps lists to six nullable Booleans prefixed
`pa_taskforce_` with suffixes
[`pokemon`, `minecraft`, `square_enix`, `sega`, `nintendo` and `mihoyo`](../../src/shared/config.py).
All null means unknown. All false means an observed empty list.

For other nested columns,
[the table reader and writer](../../src/shared/support/parquet_tables.py) use
scalar parents with `__row_id` and `__length` or `__present` markers. Children
carry `__parent_row_id` and, for sequences, `__position`. The
`aranami.relations` descriptor binds filenames, SHA-256 digests, column order
and nested layouts. Reads validate keys and positions to preserve duplicates,
null elements and empty collections.

-  For parents directly under `data/archive`, `data/raw` or `data/parsed`,
  children use `data/shared/<root>-children/` or
  `data/jobs/<job>/<root>-children/`. The writer maps prefixes
  `assessment-comparison-`, `assessment-log-`, `dyk-`, `newsletter--` and
  `pageviews-` to their job directories. Other parent locations use a sibling
  `parquet-children/` directory.
-  The child directory combines the first 24 hex characters of the parent
  filename's SHA-256 with the 32-character generation ID. Writers install
  children before switching the parent under an exclusive lease. Shared readers
  pin the selected files. Use `open_table` and `read_table` for logical data.
  The [bounded dataset preview](../../src/data/parquet_preview.py) shows
  physical columns.

### Public previews and update links

The preview and [dataset activity](../../src/data/runtime/dataset_updates.py)
share one public path check. Keep revision bodies, per-page revision histories,
`cache/current-article-revisions/`, `cache/revision-contents/`, legacy
`newsletter-revisions` files and `cache/report-staging/` private. The
[consistency projections](../../src/data/caching/consistency.py) in
`consistency.parquet` and `consistency-repairs.parquet` can include original
talk text and proposed edits in the header. Use the
[repair review](../../src/webservice/consistency_review.py) to check current
ownership and visibility before showing these excerpts.

The same exclusion covers retained `today-in-history` text and redirects,
report input payloads, project alert histories and the
[parser checkpoints](caching.md#dashboard-and-parser-checkpoints) for
introductions, review and discussion excerpts and comment links. This
includes their physical child tables and Chinese variant columns.
Check for private contracts or column
sets on copies before reading rows, linking a preview or preserving a
baseline. Link checks can reuse a bounded eligibility decision for the same
open file identity. They recheck generation selection independently.
For `data/parsed/article-query/`, only the selected generation and its valid
predecessor are eligible. A staging directory or an abandoned generation
cannot supply a preview.

Current reviews in `reviews.json` (`data.items`) and `dashboard.json`
(`reviews.items`) can carry `extract_pending: true` while the article's original
introduction awaits verification. A successful read, including a confirmed
empty lead, clears the flag. Older rows without this flag remain readable.
The flag only controls inclusion in the dashboard's review cards.

Saved discussion rows in `reviews.json` and `dashboard.json` can include
paired `title_variants` and `extract_variants` maps of plain display text.
Their keys match and include `zh` plus any completed regional conversions.
An unidentified opening has null excerpts. The original heading identifies
the topic and `extract` holds the default excerpt. Older rows without
either map remain readable. HTML and intermediate opening text stay out
of both reports.

Legacy review and discussion rows may contain a section byte count.
Readers discard the field on load. New parser caches and reports retain
comment and participant counts and the recorded reply times.

The private discussion parser cache can also hold dated review decisions
alongside topics from the same verified talk revision. Rebuild older
review, discussion and alert parser caches on the next collection.
Readers keep accepting existing dashboard snapshots. Publish recent
archived decisions in `reviews.closed_items` with the original
`review_type`, an `activity_kind` for reassessments when applicable,
`closed_at` and a section permalink. Deletion alerts in
`project_alerts.items` and `project_alerts.closed_items` can carry
`relisted: true` when a verified log section has a relist notice.

An `itnc` row in `project_alerts.items` carries the current article and
page ID, the nomination day in `started_on`, a boolean `recent_death`,
and `candidate_status` set to `open`, `posted` or `declined`. Record
the board's `source_revision_id` and link to the same section on the
current board and its permanent revision. These rows have no inferred
signature or closure time and do not enter `closed_items`. Set
`project_alerts.itnc_unavailable` to true and omit the candidates when
the source cannot be verified. Older snapshots remain readable.

When reading older dashboard and project alert snapshots, omit retired
topic nominations and removals from both open and closed rows in memory.
Keep the original size limits, validate the remaining rows and reject
unknown kinds. New reports accept only tracked alert kinds.

Mutable public tables can have a baseline under
`cache/dataset-updates/<run>/<restriction-digest>/<filename-digest>.parquet`.
The digests use SHA-256 over the current restriction identity and original
relative path respectively. A changed restriction marker withdraws these
links, including direct requests. Unscoped legacy copies stay private.
Readers omit observations under private paths and withdrawn baselines
without modifying files. Status reads check paths and file identities only.
An old record can still name a public path containing a private table.
The viewer checks its footer and withholds links and previews. The next
collector write persists the filtered history. Existing run-based retention
still retires expired copies.

## Follow a report generation

[ReportStore](../../src/data/reports.py) keeps the escaped logical key in the
manifest. At the top level of `data/parsed/` or `data/raw/`, the usual
namespace is a family plus the full SHA-256 of the logical key. Some owners use
short names such as
[`authorship`](../../src/data/articles/current_authorship.py).
[Path helpers](../../src/data/paths.py) join flat artifact components with `--`
and replace names over 255 bytes with `artifact-<sha256>` plus the suffix. For
component-based storage, non-ASCII, oversized or reserved `target-` components
use `target-<sha256>`. Readers reject ambiguous legacy pairs. Writers require
migration before replacing legacy data.

1.  Read `<namespace>--latest.json` to select `latest` or `previous`. A
   generation uses a family and UTC second with an optional collision suffix.
   Compact owners use `g-` plus the timestamp. Immutable daily bundles use a
   direct manifest.
2.  Validate the generation's `manifest.json`, named Parquet tables and
   `report.wikitext` through the store. The manifest records run, target,
   timestamps, provenance, table schemas, counts, hashes and publication
   outcome. A complete calculation can still have a failed or unconfirmed
   publication.
3.  Writers use `state/report-locks/`, stage in `cache/report-staging/`,
   validate the complete bundle and atomically switch the selector. Start time
   and run ID order competing writes. Equal tables can share hard links. By
   default the writer retains one predecessor, preserving an earlier baseline
   through failed or unconfirmed retries. Latest-only stores disable that
   retention.

Ordinary reads reject damaged generations. A repair-enabled checkpoint read can
use a verified predecessor or, where supported, find a validated `saved` or
`unchanged` generation. Avoid editing selected files in place.

### Article edit metadata

The Chinese [article details](../../src/data/articles/quality_details.py)
reuse the selected project membership at the cohort's observation time.
Match the article page ID and revision ID before retaining the public
head's UTC `latest_at` and optional `last_editor` in the existing report
metadata. Unavailable membership leaves history-based times intact.
The English directory selects the same fields directly from membership.
The daily fallback lacks actor evidence. Both directories use the
separate creator observation for the exact article head. Never infer
an editor from the order of the public contributor list. Missing or
restricted actors remain unknown. Existing reports without the optional
editor field stay readable until refreshed.

The same Chinese projection saves annual counts and prose samples through
the selected article head. It reads each timeline and prose shard once per
refresh. Grade spans use the selected talk page and head, a matching
visibility version and an observation no newer than the article cohort.
Store the grade codes and UTC span boundaries only. Unavailable series
leave the other detail fields usable. Replacing or withdrawing the report
also replaces or withdraws the embedded chart evidence.

The Chinese current-authorship `editors` table binds each public
editor list to an exact article page and revision ID. Keep its
names-only Parquet schema readable by prior source generations.
The separate `state/article-editor-counts/` checkpoint holds
`edit_counts` as a list of positive integers in the same order as
`public_editors`. Count only revisions with public text and a public
actor, including publicly named anonymous edits. This private state
path stays outside the public dataset preview and activity namespaces,
including after code rollback. The paired empty lists confirm zero
publicly named edits.

Publish the primary editor names and count checkpoint under the same
primary writer lock. Bind counts to the selected primary report
generation and a settled revision restriction epoch. Accept only
counts for matching exact heads and editor names. An unavailable or
superseded checkpoint leaves counts null while the collector retries.
Keep only the latest count checkpoint. An older source can continue
writing the primary report, and selecting a new primary generation
expires counts retained before the rollback.

The [current quality projection](../../src/data/articles/current_quality.py)
matches the article head before publishing `public_editors` and the
`edit_counts` map in the article's metadata. An empty map confirms
zero publicly named edits. An absent map leaves counts unknown. A
changed head or a visibility withdrawal retires the matching facts.

### Daily contributions in the Chinese directory

Each [authorship](../../src/data/articles/current_authorship.py) evidence
row can include a `contribution_days` list within the existing table bounds.
For each registered, publicly named significant editor store one entry per
UTC origin day with the original `editor` key, `day`, nullable
`prose_characters` and positive `raw_bytes`. Check dates against the
recorded revision range and reconcile each editor's sums to the saved
totals. Unknown prose remains unknown on every day. An empty list means
there were no qualifying accounts.

Read the previous evidence schema with a null list. Keep its full-period
scores available while the bounded attribution worker fills missing days
alongside [new measurements](../refresh.md#idle-collection). A deferred
replay stays due. A failed attempt keeps any matching scores and waits
one hour for a retry. Once a checkpoint writes the new column, use
a compatible reader for rollback. A replacement, policy change or visibility
withdrawal affects the entire evidence row. The
[current quality projection](../../src/data/articles/current_quality.py)
matches the exact page, revision and scoring contract before adding
`contribution_days` to that article's metadata. Each public name maps to
an ordered list of `[YYYY-MM-DD, prose or null, raw bytes]` entries.
Omit the key while the breakdown is unknown. The details share the
report's size limit and restriction epoch.

Schema 3 of `current-quality.json` stores the full `articles` and `authors`
tables once in `selection`. The all-grade preset in `defaults[1]` stores
its summaries and uses those tables by reference on read. The narrower
preset retains its own tables. The complete file, including both presets
and all daily metadata, remains limited to 64 MiB. Reject duplicate
all-grade tables in schema 3 and conflicting copies in schema 2.
Read a complete schema 2 report during deployment until a successful
refresh atomically selects schema 3. A visibility change invalidates
the entire report in either format.

The Chinese current-quality document can also retain coverage counts
from its current and immediately preceding UTC quarter. Each sample
records the quarter and four counts for each of the two grade presets.
The samples share the document's visibility epoch and identify the
prose and contributor measurement contracts. They are written with the
catalog by the same atomic replacement. Older documents remain readable
without this field. Invalid or incomparable samples leave the change
unavailable while the article selection remains usable.

### Daily contributions in the English directory

The [English attribution table](../../src/data/articles/enwiki_directory.py)
keeps one row per page under the current scoring contract. Version 2 of
its Parquet cache adds `contribution_days` to each exact revision and
list extraction policy. Each entry records the registered significant
editor's ID, UTC origin day, English word count and positive raw byte
count. Days cannot exceed the source observation. Check unique editor
and day pairs and reconcile both totals with their contributor records.
Use an empty list for a measured revision with no eligible accounts.
Only visible, matching article heads supply dates to the directory.
Use the same public name and day lookup as the Chinese directory,
with English words as the prose measure. Withdrawing attribution also
withdraws its daily measurements.

Read version 1 with a null daily list and preserve the undated totals.
The next successful checkpoint upgrades the same file atomically under
the existing lock and 128 MiB limit. Use a compatible reader for rollback.
The [collector](../../src/tasks/enwiki/directory.py) shares each eight-page
batch between undated scores and other due revisions. Reuse the same
25-second deadline and six-hour retry interval. Deferred replays leave
existing scores and retry times intact. A failed replay updates the
retry time while retaining undated totals only for the same page,
revision and list policy still present under the writer lock. Preserve
their source observation time. A withdrawal removes these totals too.

## Revision files and coverage

[RevisionStore](../../src/data/revisions.py) uses `data/revisions/` for Chinese
and `data/revisions/enwiki/` for English. Within each root, split the low 16
bits of the revision ID into two uppercase hexadecimal bytes, high byte first.
Revision 4660 uses `12/34/4660.wikitext.gz` and `12/34/4660.json`. Under the
shard lock the writer installs a gzip body before its schema 1 sidecar, then
checks the saved UTF-8 text against SHA-1. The body limit is 16 MiB. An empty
public body is valid.

A known [mirror record](project-revision-mirror.md) governs ownership and
visibility. An absent file sidecar can permit lookup in
`cache/current-article-revisions/<wiki>/`. Damaged or restricted metadata
blocks that fallback. An `unavailable` tombstone records `restricted_at_ns`,
clears analyses and removes managed text copies. Keep the tombstone so an
earlier read cannot restore the bytes. Superseded public revisions can remain
available.

| Per-wiki file | Evidence |
| --- | --- |
| `article-heads.parquet` | Selected `page_id`, `revision_id` and `body_retained`. Changing the head or losing public visibility clears prior coverage. |
| `talk-page-revids.parquet` | Discovered `page_id` and `talk_page_rev` pairs. Dated backfill scans Chinese histories and English current heads. |
| `talk-revision-inventory.parquet` | Completed scans use positive IDs for edits with parent, visibility and body coverage. A zero revision marks each checked page, including empty histories, with its head and visibility version. |
| `observed-talk-heads.parquet`, `talk-visibility-versions.parquet` | Compact head and visibility projections. Ordinary appends preserve the version. Historical changes can rotate it and force recomputation. |

The [talk collector](../../src/runtime/fetch/talk_revisions.py) saves
incomplete ranges in `pending-talk-revision-scan.parquet` and
`pending-historical-talk-scan.parquet`. Its body queue takes up to 50 recent
IDs, then up to 31 batches of 50 older IDs using `revision-text-progress.json`.
Verify coverage from the tables. A cursor alone only records progress.

[Article revision metadata](../../src/data/articles/revision_history.py) uses
`data/revisions/history/<wiki>/<shard>/<page_id>.parquet`.
For both projects, a hidden, missing or blank actor has null `user` and
`user_id`. Readers verify the saved digest before normalizing blank names.
The revision remains in the history with its original timestamp, parent
and text visibility. Schema 2 records `user_hidden` from the public
Replica's suppression flag. Schema 1 remains readable. Preserve its
public actor observations and recheck ambiguous histories in the bounded
reconciliation sweep or when replay needs them. Creator and editor lookups
apply the same public-name rule when reading the Replica directly. A known
history without public actors has an empty editor list. Missing history
leaves the editor list unknown. During rollback an earlier source rebuilds
a schema 2 page cache on demand through the existing recovery path.

[Attribution checkpoints](../../src/data/articles/attribution_checkpoints.py)
use `data/attribution-checkpoints/<wiki>/<shard>/<page_id>.zst`. Both shard by
the low byte of the page ID in lowercase hex. Replay reuses the unchanged
public token prefix and drops omitted revisions from new checkpoints. Its
virtual owner has a reserved key with a null public name. Keep the existing
scoring contract and retained reports while new and retried targets use the
updated replay. Ordinary reconciliation retires affected history proofs a
page at a time.

### Daily edit counts

The [article timeline](../../src/data/articles/revision_timeline.py)
stores one row per page and year in 32 Parquet shards per wiki. Under
`data/parsed/`, `article-revision-timeline--NN.parquet` holds Chinese
pages and `enwiki-` prefixes the English files. Each shard holds at most
50,000 annual rows and 8 MiB on disk. Schema 3 adds a sparse `days` list
of UTC dates and positive edit counts in increasing order. Each day occurs
once. The sum and the first and last days must agree with the yearly row.
The year and day counts include all revision IDs through the exact head,
including same-second edits. Only public text can supply size and prose
samples. Charts retain their first and year-end samples.

Use `edit_days` with a wiki, page ID, revision head and an inclusive
`period=(start, end)`. A completed history returns only days with edits.
An empty result means no edits in range. An absent or changed head or
an annual-only history returns unknown. Existing charts remain available
while the [collector](../../src/tasks/articles/revision_timeline.py)
rebuilds each older page from verified revision history. When both queues
are busy, reserve a quarter of each batch for these rebuilds. Rotate the
first pending rebuild by one page per UTC quarter hour on each wiki.
With the same pending pages, a retry within the quarter keeps its order
and later quarters reach other pages even if earlier heads stay unavailable.
Keep the priority of changed heads and the existing eight-batch and
30-second limits. For histories over 50,000 revisions, aggregate by UTC
day on the owning Replica through the same exact head. Limit each result
to 50,000 page-days and defer any truncated page. Never divide an annual
total across dates.

An incremental append requires an indexed baseline at the prior head.
Merge overlapping dates before recomputing the annual totals. A changed
history or visibility withdrawal invalidates both time scales together.
The existing shard lock, atomic replacement and restriction epoch checks
apply to both. Schema 3 checksums the annual columns separately so chart
and prose scans skip the daily lists. Validate the day index in blocks
of 2,048 annual rows, hashing page ID, year and days together.

### Historical prose checkpoints

`state/toolforge-jobs/prose-history.json` binds a pass to the selected
archive and both current prose contracts. Each wiki records its
inclusive revision ID ceiling, exclusive resume cursor and counts of
measured, unavailable, unmeasurable and out-of-scope catalog rows.
Revision IDs are sparse. Compare the cursor to the ceiling for scan
completion and use the counts to assess coverage. Store the counts in
the existing [revision measurement shards](assessments.md#retain-and-withdraw-evidence)
before advancing the cursor. Writer serialization and the restriction
epoch prevent another pass or withdrawn evidence from being published
through the checkpoint. Restarting a committed batch can reuse the
same measured keys. The record contains neither source text nor
individual editor information.

## Revision invalidation

The [invalidation queue](../../src/data/revision_queue.py) journals affected
identities before publishing changed source records. Each locked
`data/revisions/invalidations/<wiki>/<uuid>.json` receipt carries schema 1,
wiki, SHA-256, page IDs to reset and revision-owner pairs for bodies and talks.
Direct withdrawals use the same journal. An optional `direct` list records
the exact article page IDs so that a retry retires the same dependent
results without discarding an already reconciled history. Talk withdrawals
use their existing revision-owner pairs. Large direct withdrawals split
into receipts with up to 4,096 revision-owner pairs and 4,096 other
affected pages each, keeping the 512 KiB limit per receipt. Receipts
contain no source text. An interruption can cause conservative replay.

[Reconciliation](../../src/runtime/fetch/history_reconciliation.py) and
[mirror collection](../../src/runtime/fetch/project_revisions.py) drain up to
32 receipts per call under a per-wiki
[collection lease](../../src/data/collection_leases.py).
[Invalidation](../../src/data/revision_invalidations.py) retires affected
histories, attribution, prose, milestones, assessment facts and projections.
Body restrictions can preserve an intact attribution prefix. Author or
ownership changes can require a full reset. Replacing
`data/revisions/restricted-epoch` invalidates dependent inputs and prepared
pages across workers. A new transaction puts its receipt on disk before
making a restriction visible. A successful direct withdrawal removes its
receipt. Otherwise a later worker retries it with the original scope.
Replay skips active writers and never journals the same withdrawal twice.
Receipts are removed only after successful processing.

Before rebuilding the public projections, the worker also drains up to
32 receipts per wiki. A busy, damaged or nonempty queue or a change to
the restriction marker during the final check defers publication. A later
pass resumes from the remaining receipts.

## Recovery checks

Compare the selected generation, its actual observation time and the
[refresh receipt](../refresh.md). [Status](../../src/data/runtime/status.py) in
`state/observability/status.json` retains up to 168 hours and 8,192 terminal
executions within 64 MiB. Status identifiers exclude U+0000 through
U+001F and U+007F. Publication targets require a site ID of 1–80 UTF-8
bytes and a title of 1–800 UTF-8 bytes. Each
[source activity label](../../src/shared/support/activity.py) allows up
to 512 characters and excludes U+0000 through U+001F.

[Dataset updates](../../src/data/runtime/dataset_updates.py) in
`state/observability/dataset-updates.json` track each file's latest
outcome over a two-hour window. The keys in `tasks` and the `task_id`
field in each `recent` record use the collector's task ID, such as
`fetch-assessment_log`. An ID starts with a lowercase ASCII letter
followed by up to 79 lowercase ASCII letters, digits, underscores or
hyphens. [Log rotation](../../src/data/runtime/log_store.py)
bounds `logs/activity/YYYYMMDD.NNN.jsonl` and
`logs/diagnostics/YYYYMMDD.NNN.log` together to 30 days and 512 MiB.

Preserve selectors, child generations, locks, receipts and restrictions when
investigating failures. Obtain explicit maintainer authorization before live
recovery or migration. For old one-level Chinese shards, the
[offline converter](../../src/data/revision_layout.py) supports `--plan-only`.
A verified `.revision-layout-v2.json` receipt disables legacy lookup for newly
opened stores. Never fabricate a receipt to bypass validation.

Offline checks cover [project capture](../../tests/unit/test_project_base.py),
[daily files](../../tests/unit/test_project_data.py),
[scalar Parquet](../../tests/unit/test_scalar_parquet.py),
[report storage](../../tests/unit/test_report_storage.py) and
[revision coverage](../../tests/unit/test_revision_store.py).

## Revision migration checkpoint

The [revision migration](../administration.md#migrate-the-revision-archive)
owns `state/toolforge-jobs/project-revision-migration.json`. This private
schema 1 record is limited to 2 KiB and bound to the SHA-256 of the
selected database name. It holds one window per project wiki with
the fixed inclusive frame ID ceiling `through`, last examined ID `after`,
and counts of confirmed `inputs` and `outputs` for replaced frames.
Counters begin at zero. An empty archive starts complete.

When both wikis need work, `next_wiki` names the first one for the
next slice. The worker atomically changes that turn before starting
the first transaction. A slow, busy or failing wiki therefore cannot
keep the other from starting. A turn change leaves both cursors intact.

The migration lease serializes activation and checkpoint updates. A
worker publishes the next cursor atomically after the archive commits.
On interruption after a commit, a retry skips retired inputs and leaves
new frames above the ceiling alone. In that case confirmed counts can
omit the interrupted batch. Keep the completion record to prevent a
later command from starting the same migration again. A missing record
disables compaction. An invalid or mismatched record requires review.

## English newsletter translations

The maintainer prepares the Chinese translations outside Toolforge.
Keep them outside Git and the deployment payload. The web reader selects
one regular UTF-8 file at `data/newsletter-enwiki.json` (8 MiB maximum).
Schema 1 stores the English index revision, translation model and an
ordered list of issues. Each has its eight-digit date, English revision,
publication status and sections. Each section supplies a unique local
anchor, English subpage or text fragment, source revision, translated
title and blocks of text. Blocks identify paragraphs, questions, lists,
headings, quotations, code or table rows. Each line is a sequence of
plain strings and pairs of label and absolute HTTP(S) URL. HTML in a
string stays literal text.

Validate the complete file locally with the archive reader and check the
original links and attribution before uploading. Under the tool account,
stage a regular file beside the destination. Verify its SHA-256 against
the reviewed copy, retain the previous file if present and rename the
validated file into place atomically. Keep the published archive across
code changes. Restore a verified copy the same way if needed. No job
collects, modifies or retires these translations.
