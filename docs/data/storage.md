# Saved data

Collection always precedes analysis and publication. Collectors query page
identities, fetch missing exact revisions in batches, parse metadata, and save
complete calculated results. Wiki projections and HTTP views get their source
observations from saved Parquet tables and prepared JSON. Wiki publication
verifies and saves its destination through MediaWiki.

## Scalar Parquet tables

Saved Parquet columns are scalar. Repeated values occupy separate tables
with an explicit parent key and position. A parent without a domain-specific
key uses `__row_id` within that generation. Its footer binds child files by
name and hash. Production child tables are grouped by job under `data/jobs/`
or by shared use under `data/shared/`. The length
column distinguishes unknown lists from observed empty lists. Fixed records
are keyed by their parent and retain whether the record was present.

Reader APIs reconstruct the original typed observations when a calculation
uses lists or records. Under `data/shared/article-authorship/`, the contributors
table uses the listing key directly. One selector publishes both tables.

### Storage envelope

`aranami.storage` is the common Parquet envelope. Schema 1 retains the semantic
contract, generation identity, UTC `written_at`, row count and stored column
declarations alongside owner metadata. `written_at` records the start of
serialization. Source observations and capture times have their own fields.
Readers validate the envelope when present. Earlier compatible files retain
unknown write times.

## Runtime tree and retention

This service serves Chinese Wikipedia's Video games project. There are five
owners: permanent project archives, primary source observations, parsed facts,
exact revisions and prepared website pages. The flat `raw` and `parsed`
directories hold observations from both cadences. Metadata records wiki and
project identities.

Assuming **2026-11-14 01:05:03 UTC**, midnight records the completed November 13
and the most recent hourly capture records 00:00–01:00:

```text
data/
├── archive/                                  permanent Chinese wpvg lists
│   ├── …
│   ├── 20261107.parquet
│   ├── 20261108.parquet
│   ├── 20261109.parquet
│   ├── 20261110.parquet
│   ├── 20261111.parquet
│   ├── 20261112.parquet
│   └── 20261113.parquet                       assessment changes, traffic scope
├── raw/                                      primary observations; no reports
│   ├── enwiki-20261112.parquet
│   ├── enwiki-20261113.parquet                English comparison input
│   ├── acg-20261112.parquet                   only if independently configured
│   ├── acg-20261113.parquet
│   ├── 2026111323.parquet                     previous wpvg hourly page list
│   ├── 2026111400.parquet                     current wpvg hourly page list
│   ├── categories-2026111323.parquet
│   ├── categories-2026111400.parquet          assessment/review source categories
│   ├── enwiki-talks.parquet                   exact English talk text by revision
│   ├── pageviews-<id>--latest.json            selects two complete generations
│   ├── pageviews-<id>--<generation>--daily.parquet
│   ├── pageviews-<id>--<generation>--members.parquet
│   ├── pageviews-<id>--<generation>--coverage.parquet
│   └── pageviews-<id>--<generation>--manifest.json
├── parsed/                                   parsed facts and calculated reports
│   ├── enwiki-quality-dates.parquet           promotion history, including GAR
│   ├── enwiki-reviews.parquet                 current review kinds and start dates
│   ├── english-comparisons-<id>--latest.json
│   ├── english-comparisons-<id>--<generation>--members.parquet
│   ├── english-comparisons-<id>--<generation>--<table>.parquet
│   ├── article-history.parquet               retained Chinese talk history
│   ├── article-authorship.parquet            contributor evidence
│   ├── article-milestones.parquet            canonical recognition events
│   ├── current-assessments.parquet           current class and revision keys
│   ├── scope.parquet                         retained current/previous membership
│   ├── pageviews.json                        prepared website traffic report
│   ├── newsletter.json                       prepared collection envelope
│   ├── newsletter-traffic.json                totals prepared after 19:00 UTC
│   ├── newsletter--observations--current.json
│   ├── newsletter--observations--<day>--observation-<time>.json
│   ├── newsletter-drafts--<issue>--catalog.json
│   ├── newsletter-drafts--<issue>--<day>--observation.json
│   ├── newsletter-drafts--<issue>--annual-feature--<day>--metadata.json
│   ├── dashboard.json                        prepared frontend pages
│   ├── reviews.json                          Chinese review/discussion report
│   ├── recognized.json                       recognition report
│   ├── dyk.json                              DYK report
│   ├── news_history.json                     news and anniversary report
│   ├── consistency.parquet                   checked consistency findings
│   ├── consistency-repairs.parquet           prepared repair proposals
│   ├── game-title-conversions.parquet        regional title labels
│   ├── <family>-<id>--latest.json             selects current/previous results
│   └── <family>-<id>--<generation>--<artifact> complete report/analysis tables
├── revisions/                                Chinese exact source revisions
│   ├── 01/01/
│   │   ├── 257.wikitext.gz
│   │   └── 257.json
│   ├── article-heads.parquet                  current subject revision coverage
│   ├── talk-page-revids.parquet                Chinese talk revision index
│   └── enwiki/                               English revisions and index
└── webservice/                               prepared frontend JSON documents
    ├── quality-page-zh-hans-0-current.json  high-quality article list preset
    ├── quality-page-zh-hans-all-current.json all article grades
    └── quality-page-<locale>-<mode>-current.json
```

The tree illustrates filenames for daily, hourly and optional filesets.
The full identity digest and generation distinguish flat report artifacts;
`manifest.json` lists each table's exact schema, rows and digest. Immutable files
are installed and verified before the selector advances. The current and prior
complete generations remain readable after failures or restarts.

Only Chinese wpvg daily page lists are permanent `archive` evidence. Other
project page lists retain their latest two completed observations in `raw`.
Hourly page/category lists also retain two observations. Parsed unique historical
facts remain durable; report bundles retain two complete generations. Fixed
`pageviews.json`, `newsletter.json` and `newsletter-traffic.json` names
identify the latest prepared report, without date-suffixed duplicate copies.

Pageviews uses the parent archive's page identities, titles, assessments and
membership flags for Pokemon, Minecraft, Nintendo, Sega, Square Enix and miHoYo.
Configured independent projects such as ACG have their own page lists.

Revision bodies use gzip and two hexadecimal directories derived from the low
16 bits of each revision ID. The JSON sidecar records SHA-1 of the original
wikitext. The reader accepts existing single-directory Chinese files and
checks current source visibility before returning retained text to a parser.
Data maintenance indexes all Chinese talk revisions and the current revision
of each English talk page using the Wiki Replicas. Each wiki's
`talk-page-revids.parquet` records the talk page ID and revision ID. Existing
index rows are retained. Source reads by title or page ID check the current
revision and visibility in the replicas, then reuse verified local text.
MediaWiki supplies the missing readable bodies in batches. The reader
retains each returned revision under its own identity.
The recurring source pass also fills exact public subject revisions for all
nonredirect mainspace pages in each configured WikiProject. Each wiki's
`article-heads.parquet` checkpoints the selected page and revision IDs and
whether a verified body has been archived. The pass prioritizes recent heads
and resumes older missing heads in batches of up to fifty. It moves verified
copies from the former current-article cache into the revision shards after
checking their ownership and visibility, so those bodies need no download.
Newly acquired heads use the same immutable archive. Superseding a head leaves
its archived public body available to readers that confirm its current source
visibility. Confirmed restrictions still remove the text from both locations.
The separate English cache in `raw/enwiki-talks.parquet` is pruned daily.
Preview writes remain under `dry-run/data/` and can reuse production baselines.
The [project revision mirror design](project-revision-mirror.md) describes
complete history for the configured Video Games WikiProjects.

## Page-list schema

Both daily and hourly page lists store the physical columns below. The reader
can expose legacy aliases when projecting rows for existing calculations.

| Column | Stored dtype | Meaning |
|---|---|---|
| `page_id` | Int64 | Positive subject identity, unique within a file |
| `page_namespace` | Int64 | Numeric namespace |
| `page_title` | String | Database title without namespace prefix |
| `page_rev_latest` | nullable Int64 | Exact observed subject revision |
| `page_rev_timestamp` | nullable Datetime(us, UTC) | Timestamp of that revision |
| `talk_page_id` | nullable Int64 | Associated talk-page identity |
| `talk_page_latest` | nullable Int64 | Exact observed talk revision |
| `pa_class` | nullable Enum | Original project class, preserving extra labels |
| `pa_importance` | nullable Enum | Original project importance |
| `pa_taskforce_pokemon` | nullable Boolean | Pokémon task-force membership |
| `pa_taskforce_minecraft` | nullable Boolean | Minecraft task-force membership |
| `pa_taskforce_square_enix` | nullable Boolean | Square Enix task-force membership |
| `pa_taskforce_sega` | nullable Boolean | Sega task-force membership |
| `pa_taskforce_nintendo` | nullable Boolean | Nintendo task-force membership |
| `pa_taskforce_mihoyo` | nullable Boolean | miHoYo task-force membership |
| `page_is_redirect` | nullable Boolean | `true`/`false`; historical unknown is null |
| `page_length` | nullable Int64 | Source byte length, independent of prose metrics |

Each flag is true for a member, false for a confirmed nonmember, and null when
membership is unavailable. Readers reconstruct the saved membership lists for
calculations and preserve their declared types. Task-force vocabulary stays in
`metadata.taskforce_projects` (daily) or `aranami.taskforce_projects` (hourly).
Class and importance Enum declarations are retained. Unknown historical revision
IDs remain null.

The parent and its configured child projects are captured with **one SQL
statement**, joining subject pages, current revision timestamps, corresponding
talk pages and project assessments. The parent file retains all task-force
flags. Task-force membership joins by stable page ID, so subject renames retain
it. Collection commits a snapshot only after a nonempty parent query succeeds.

At midnight, a separate replica heartbeat readiness check must reach the UTC
boundary before source capture. A failed/lagged collection retries promptly;
dependent reports wait and the website retains its last complete data. Captures
record the replica state available at query time, with actual query start and
finish separate from scheduled midnight. Hourly scans accept replica lag. At
01:00, the hourly label is `00`. At 00:00, the daily label is yesterday, and
the hourly observation can reuse the facts from the daily capture.

The embedded `aranami` manifest records schema, family, application version,
logical identity, generation, rows, encoded columns and a sorted-content digest.
The storage envelope adds the actual write time. A same-day retry reuses the
first complete file. Readers reject corrupt durable files and preserve gaps.

## Revision and report keys

Source metadata decides whether content needs fetching. Reuse the stored body
for an unchanged revision; batch only missing IDs. Revision metadata JSON
contains `schema`, `wiki`, `revision_id`, `page_id`, `title`, `timestamp`,
`parent_id`, `sha1`, `source_bytes`, `status`, and versioned `analyses`.
Unavailable/suppressed revisions retain an explicit unavailable outcome and no
old body. Available bodies are checked against their saved digest.

Optional retained text-statistics analysis records `raw_characters`,
`raw_han_characters` and `source_bytes`. Domain parsers then save article history,
prose, listing and attribution evidence in their owned Parquet tables. Parser
contract changes can reparse retained bodies without downloading them again.
Routine newsletter updates reuse already accepted history, including oldid
87963056, until SQL reports a changed talk identity/revision or evidence is absent.

The article assessment timeline is stored in
`data/parsed/assessment-history--<page_id>.json`. Its metadata records the
subject and talk IDs, the exact checked talk head and timestamp, the observation
boundary, the parser contract, and consecutive assessment transitions. An
explicit unassessed banner, an absent banner, inaccessible content, an
unparseable grade, and a gap in the parent chain remain distinct. Maintenance
stores checkpoints separately and atomically selects each completed history.

The Article List chart reads annual edit counts and exact revision sample IDs
from `data/parsed/article-revision-timeline--<shard>.parquet`, with a separate
`enwiki-` prefix for the English project. The sample IDs identify the first
saved public sample and the last sample in each UTC year. Edit counts include
all replica revisions through the observed head. A verified saved head
anchors incremental collection.

The same worker measures a bounded batch of selected samples from verified
public revision text and checkpoints each wiki's counts in
`data/parsed/[enwiki-]article-revision-prose--<shard>.parquet`. The measurement
key binds the page, revision, timestamp, and list template-value policy.
Measurements use the directory's Chinese character units or English word
counts. An observed zero is a count. Unavailable measurements remain absent
from the chart and are eligible for later attempts. A bounded replica check
also revisits older observations and removes confirmed restricted counts.
The backfill includes unchanged saved timelines. Older edit shards remain
readable. The chart uses the earliest measured point and the latest measured
point in each UTC year.

Every newly calculated report records contributing page inputs with columns
`wiki`, `project`, `page_id`, `page_latest`, `talk_page_id`, `talk_page_latest`.
The composite key includes `page_id` and whichever subject/talk revisions the
calculation uses; talk identity is retained as well. Aggregate reports retain
these input rows alongside their summary tables. Config/parser versions and
report periods supplement revision keys. Removed pages leave current cohorts;
unique historical events remain retained.

## Fileset consumers and table schemas

Frontend presentation snapshots use JSON directly. Background facts retain
native Parquet columns, including the current consistency findings table.
Readers also accept older presentation Parquet envelopes during deployment.

| Fileset | Main schema/identity | Used by |
|---|---|---|
| `archive/<day>.parquet` | Page-list schema above | Daily comparisons, assessment logs, Pageviews populations, historical scope and raw revision retention |
| `raw/enwiki-<day>.parquet` | Same page-list schema | English quality/importance comparisons; supplemental SQL provides item IDs and current review categories |
| `raw/<project>-<day>.parquet` | Same page-list schema | Independent cross-project membership, when configured |
| `raw/<hour>.parquet`, `<project>-<hour>.parquet` | Same page-list schema | Incremental subject/talk collection and current project analyses |
| `raw/categories-<hour>.parquet` | `page_id`, `page_namespace`, `page_title`, `page_latest`, `article_page_id`, `name`, `categories_complete` | Current review and assessment consistency collection |
| `revisions/<shard>/<shard>/<rev>.*` | Exact text and metadata | Source collectors and parsers |
| `revisions/[enwiki/]article-heads.parquet` | `page_id`, `revision_id`, `body_retained` | Durable article head coverage |
| `revisions/[enwiki/]talk-page-revids.parquet` | `page_id`, `talk_page_rev` | Local talk-revision inventory |
| `parsed/article-history.parquet` | Talk identity/revision, parser contract and nested parsed history | Newsletter recognition/history and listing dates |
| `parsed/article-authorship.parquet` | Page/listing date, grade, action, revision ranges, contributors and contract | Retained listing evidence and recovery |
| `parsed/article-milestones.parquet` | Canonical event ID, page, date, event kind and source aliases | Recognition, reviews and newsletter event lists |
| `parsed/current-assessments.parquet`, `scope.parquet` | Page identity, observations, prior state/tombstones | Incremental collection and cohort selection |
| `raw/pageviews-<identity>--<generation>--daily.parquet` | `page_id`, `title`, `date`, `pageview`, `observed` | Traffic ranking and newsletter period totals |
| `…--members.parquet` | `page_id`, `title`, `pa_class`, `pa_importance`, `taskforces` | Frozen traffic population and group calculations |
| `…--coverage.parquet` | `title`, `start`, `stop`, `request_succeeded`, `observed_days`, `complete` | Incremental missing-tail detection and traffic completeness |
| `parsed/newsletter-traffic.json` | Prepared annual rankings, nullable totals and complete monthly winners | Newsletter collection reads values calculated by the after-19:00 Pageviews pass |
| Prepared web and newsletter `.json` | Bounded UTF-8 objects containing validated nested values | Dashboard, quarterly and annual newsletter pages, wikitext projection |
| Prepared report/analysis bundles | Named typed tables with exact schemas in `manifest.json`; `source-pages` preserves revision keys | Wiki publication, saved web analyses and retry/recovery |

Presentation formats the retained facts. Readers select the JSON document when
present and accept the earlier one-cell Parquet format for existing observations
and archives.
Detailed article contracts are declared by their `data.articles` owners; a
manifest lists every table, dtype, row count and digest for its generation.
The read-only data viewer previews Parquet under `data/archive`, `data/raw`,
`data/parsed` and disposable `cache`, excluding raw revisions, private state,
symlinks and previews.

Pageviews acquisition **and calculation wait until 19:00 UTC**, including
historical catch-up. Daily data is retained independently of wiki publication;
continuous history fetches only a missing tail, while gaps require a full
window. Readiness checks site-hour coverage and leading article probes.
Publish only after the historical population for the report date is available.

## Storage layout and recovery

Source promotion checks the flat storage layout before replacing source.
Convert any older backup layout and verify its conversion receipts before
promoting current source.

Retain `state/data-layout-v2.json`, `state/data-layout-v3.json` and archived
originals as conversion evidence. The saved-data viewer resolves historical
activity links through these receipts. Missing historical observations and null
fields remain unknown.
Redundant taskforce files and old cadence owners remain in recovery backups.
Follow the [Toolforge maintenance window](../administration.md#maintain-on-toolforge)
during recovery.

### Convert one-level Chinese revision shards

The durable Chinese revision archive stores the exact revision ID at
`data/revisions/<high>/<low>/<id>.json` and its verified public text at
`<id>.wikitext.gz`. The two hexadecimal directories use the low two bytes
of the revision ID. Earlier `data/revisions/<low>/<id>.*` files may hold
plain or gzip text. Their JSON sidecar identifies the wiki, revision,
source SHA-1, visibility and any retained source metadata. Missing owner
fields remain unknown, and an empty public body keeps its verified digest.

From the Toolforge runtime directory, use the selected generation's
interpreter with its `src` directory on `PYTHONPATH`. The conversion uses
only saved files. Plan mode validates the one-level inventory and reports
counts without writing files. Apply uses the same locks as routine revision
writes and verifies each converted pair before recording completion. Pause
any manual restores or imports to the one-level paths for both passes.

~~~shell
tool_dir="$PWD"
. "$tool_dir/app/scripts/toolforge/runtime-env.sh"
"$runtime_python" -m data.revision_layout --runtime "$PWD" --plan-only
"$runtime_python" -m data.revision_layout --runtime "$PWD"
~~~

Existing verified two-level records stay selected. If two available
records disagree on revision ownership or digest, or if an unrepresented
source cannot be verified, apply stops before selecting the conversion
receipt. Recover the affected revision from verified originals and repeat
the command. An interrupted apply leaves fully written pairs readable and
can resume from the same source files. A selected unavailable record keeps
its original restriction and clears stale text in both durable layouts.
Other one-level originals stay under the revision owner's normal visibility
cleanup for recovery.

`data/revisions/.revision-layout-v2.json` records the accepted conversion.
Its counts identify newly converted, already current and restricted records.
Replaying a completed conversion returns this receipt. New archive readers
check it once per store instance and use only two-level paths for normal
reads. Restart long-lived readers or let them advance to a new store to
pick up the receipt. Before deliberately restoring one-level evidence,
take the receipt out of selection, reopen readers and repeat the verified
conversion. The English archive, revision indexes and disposable current
article cache have independent storage.

`data/parsed/authorship-corrections.parquet` retains independently
proved reference-cleanup corrections alongside unchanged raw observations.
A correction binds the exact page/revision, raw contract, original fetch time
and eligible-byte denominator. Proofs retain the actual origin and parent
revisions, exact source/token hashes and the versioned
`wikiwho-zh:reference-cleanup-single-insertion-v1` rule.

The rule requires every old non-reference character to survive in order within
unique exact prefix/suffix blocks, allowing at most one inserted span while
reference bytes decrease. Conversions, deletions, reordered paragraphs,
ambiguous repeated matches and incomplete token snapshots establish no repair.
Stable token IDs project only proved unchanged characters into the scored
revision. New text, unverified origins and unowned whitespace keep their raw
meaning. Anonymous contributors retain their own identities and bytes.

The derived reader transfers only the currently eligible bytes between proved
contributors and recomputes shares, greatest contributors and the existing
literal 33% threshold. The original file retains the raw token counts under
its authorship contract. An editor identified through proof alone has zero
raw tokens.
The ledger distinguishes partial, complete and unavailable audit coverage.
Readers label absent audits pending. Accepted partial proofs correct the
covered characters. Other origins remain raw and unverified.

The earlier audits verified that fresh source reproduced the retained raw
byte and token totals before accepting each proof. The saved ledger remains
available to HTTP readers and recovery tools. Each proof applies only to its
original raw evidence binding.

Original token counts remain provenance; attributable non-reference bytes
determine contributor scores. `eligible_bytes` retains the complete eligible
source size, including comments and whitespace, and supplies each share's
denominator. Separator whitespace and tokens with blank WikiWho editor IDs
remain unattributed. The highest known scores identify leading authors.
Stable-token correction proofs require editor IDs. The directory counts
primary authors and any additional contributor reaching one third, using one
whole article for each qualified registered editor.

Older token-count and API-byte observations retain their original contracts
and statistics. The reader recognizes each saved contributor schema and
matches fields by name. Missing byte scores, prose measures and creation
revision IDs remain unknown. Existing v3 observations keep their byte-based
validation and zero byte shares, with unknown `eligible_bytes`. Historical
listing-time collection has retired. If rolling back to an older source
reader, restore a data backup with a schema supported by that reader.

These tables retain durable facts beyond project snapshots. Use their owner
schemas and merge writers. Existing scope tombstones protect against stale
writers. [Newsletter collection](../tasks/newsletter.md) defines report cutoffs.

`article-history.parquet` also retains source-backed homepage appearances.
Physical rows distinguish talk snapshots and their revisions from homepage
evidence and its source revisions. Public talk readers return the talk schema.
Both writers share the same lock and preserve the other row kind. Readers
accept older talk-only files, which the next write upgrades atomically.
Page IDs preserve identity through title changes. The store retains earlier
dates, hooks, revisions and departed members.
For recovery, keep a reader that supports mixed rows or restore a verified
compatible data copy while preserving newer facts.

`articles/homepage-archives.parquet` retains the initial wiki-wide inventory
of dated FA/GA archive sources and their stable article IDs. A locked daily
refresh appends completed display dates and atomically commits its coverage
date with the typed source revisions and actual observations. Source failures
preserve the previous complete file. Damaged files fail validation. Join
project-specific appearances on page ID into the canonical article-history
ledger.

History refreshes retain the revision IDs from their fresh replica query and
fetch those exact bodies in API batches. Parse bodies whose returned page and
revision identities match the request. Missing or hidden bodies preserve prior
snapshots. The current talk revision comes from the fresh query.

Background collection rebuilds `data/parsed/consistency.parquet` with typed
findings, check outcomes, source links, optional suggestion facts and the
canonical history fingerprint. The dashboard reads the last accepted projection,
including after a failed refresh. Its expiry and checked talk revisions remain
independent of the immutable midnight project files.

### Retained historical evidence

The first formal snapshot covers November 2, 2026. Validate replacement
coverage, values, dtypes and provenance before removing any reader or input.
Render dependent issues with the old source disabled, including delayed drafts,
annual reviews and frozen archives. Retain original observation times and hashes.
For gaps in saved data, follow the
[data recovery skill](../../.agents/skills/aranami-data-recovery/SKILL.md#choose-the-recovery).

Historical figure rows identify `kind`, `date`, `grade`, `count`, source title,
nullable exact revision/URL, license, coverage, audit date and source notes.
Page-level membership requires its own observations. Import receipts retain
the source digest, row count and coverage. To recover canonical figures,
milestone evidence and popularity periods from retained source, run the
idempotent importer from the tool directory with the selected interpreter.

~~~shell
"$runtime_python" -m tasks.zhwiki.legacy.migrate --runtime /data/project/aranami
~~~

Verify canonical readback and the import receipts before retiring staging inputs.

`NewsletterFigureSource.read(metric, through)` is the common provider contract.
An issue can select temporary audited metadata or a formal structured source;
prepared facts retain provider identity and provenance. The normal renderer
consumes saved series. Existing archives without those fields use an explicit
read-only compatibility provider.

Historical popularity records identify exact monthly/yearly start and end dates,
ranked items, nullable population/view totals, original source title/revision/URL,
actual observation time and provisional status. A formal period can supersede
a verified historical record once its daily coverage is complete.
`tasks.zhwiki.newsletter.popularity` coordinates acquisition.
`data.newsletter.popularity` validates and retains the periods.

## Contributor and assessment evidence

The Article List joins attribution by page ID and exact current revision ID.
Missing evidence remains unknown. `data/parsed/quality-author-activity.parquet`
retains the last public edit, account name and observation time for registered
contributors.

The `rating-history` bundle stores verified assessment ranges and resumable
scan cursors. Exact article cutoffs can still establish assessment dates.
Older `b-listings` and listing-time attribution bundles retain their original
evidence for saved histories and recovery.

## Legacy observations and safe writes

Old `data/parsed/assessments--<wiki>--<project>--assessments-YYYYMMDD.parquet`
files retain their original completed-day meaning and hashes. The compatibility
reader maps its completed-day argument to the next capture boundary for new
files. Leave identities from old three-column rows unknown. Preserved
`backups/report-layout/` remains recovery evidence.

All writers validate schemas, unique identities and semantic constraints before
selection. Write on the same filesystem, flush, verify and atomically select
under the owner lock. Daily snapshots are immutable; current datasets select
new generations. Storage failure blocks publication when data is required.
Keep damaged durable files recoverable and visible; only disposable cache
corruption may become a cache miss. Retire legacy data after validating its
replacement and historical rendering, once all consumers use the replacement.

Writers that use a shared exclusive file lock prepare the owner directory and
open its established lock path. A symlink or special file raises `OSError`.
Writers hold the regular file lock from loading prior state through selecting
the replacement. Closing the descriptor releases it on success or failure.

For a single-file replacement, `shared.support.files.atomic_writer` opens a
staged binary stream for an already validated destination. The caller supplies
the file contents and any required permissions. The helper syncs the file,
replaces the destination and syncs its directory. A write or replacement error
leaves the previous file selected. If the final directory sync fails, the new
complete file is visible and the writer reports the error.

## Observability

Use `data.runtime.status.read_status(runtime, as_of=...)` to read current
observations. The reader returns schema 1 with `availability`, `store_id`,
`revision`, `written_at`, `as_of` and four keyed domains. Missing, corrupt and
unreadable files return distinct availability values, null identity and revision,
and empty domains. Use `availability` to distinguish these outcomes from
accepted observations. The reader uses only existing local files.

| Domain | Identity and measured facts |
|---|---|
| `services` | Process boot identity, lifecycle, actual start, heartbeat and saved schedules for the scheduler or Web service |
| `executions` | Unique run; task, trigger, report/collection kind, actual start/end, measured duration, progress, bounded stages and outcome |
| `datasets` | Family/wiki/project identity; accepted generation, optional digest, source observation time, commit time, measured date coverage and freshness policy |
| `publications` | Destination identity; unique attempt and parent run, actual attempt timing, outcome, confirmed save count/revision and retained last confirmed save |

Service lifecycle is running until shutdown is requested, draining while active
workers finish, and stopped after scheduler shutdown completes. Optional
`stopping_at` and `stopped_at` retain the request and completion times across
heartbeats. Older records remain readable; a stopped record's final observation
provides its completion time when the explicit field is absent.

Service heartbeats write null for the schema 1 `resources` field.
Readers accept previously saved resource measurements. The status API joins
validated execution ownership from `execution-jobs.json` and dataset update
progress. Toolforge launcher samples have been retired from the status API
and the live monitor.

Execution outcomes are running, succeeded, failed, deferred and interrupted.
Publication outcomes are queued, running, saved, unchanged, failed, deferred and
unconfirmed. An actual comparison confirms unchanged. An unattempted registered
target is deferred with zero saves and null start and duration. A save exception
preserves an unknown edit count. Interrupted runs retain the time the lost
process was detected and a null completion time. Failures retain safe identifiers
and bounded observed counts.

Execution progress may include a bounded stable `work` identifier describing
its current dataset or maintenance step. It is optional for older records.
Collection owners bind actual source activity, retain at most 64 stages and
rate-limit source updates to one per second within each named work step.
Nested work clears obsolete counters/source facts when returning to its parent.
For Pageviews downloads and aggregation, both collection and report runs
record cumulative counts at thousand-article boundaries and on phase exit.
Individual article reads during those phases do not write shared status.
Readiness probes and other source observations retain their ordinary sampling.

Execution progress and stages may retain a bounded `source` description with
provider, dataset kind, public wiki/target and observed date. Older records
without this description remain readable. Source adapters emit actual read
boundaries. Status samples repeated reads of the same kind. Destination checks
precede comparisons. Submission stages occur immediately before an actual
wiki save. An unchanged comparison finishes without a submission stage.
Optional structured references preserve individual titles and page IDs
without splitting commas inside titles.
Validated local-file reads retain a safe relative filename and recorded source
observation/capture times; missing creation metadata remains unknown.

Writers call `save_status` for non-controlling observations; the stricter
`update_status` validates and merges a transaction. `record_dataset` is called
only after the owning store accepts a generation. Reusing the same generation
advances neither dataset status nor its activity event. A collection may fail
while one of its independent datasets remains accepted. None of these records
permits publication or replaces durable report completion evidence.

Saved dashboard snapshots also include per-pass `collection.attempted` and
`collection.failed` counts. These count only reports attempted in that pass;
retained errors from earlier passes remain in section metadata. A cached check
therefore succeeds with zero attempts even while an older section is unavailable.
Older snapshots without these optional counts remain readable.

The operational status snapshot lives at `state/observability/status.json`,
bounded to 64 MiB.
Concurrent processes merge under a file lock. Replacement fsyncs the file and
parent directory. Owner sequences reject stale writes and completed executions
remain terminal. The reader normalizes equivalent UTC timestamp
spellings before ordering. All active executions survive pruning. Completed
executions retain at most 64 stages each for 168 hours after completion or
interruption detection, relative to the newest accepted envelope write. The
oldest completed records expire sooner if the 8,192-record or 64 MiB safety
bound is reached; other current domains are preserved. At most 1,000 destination
records retain their latest attempt and last confirmed save. Dataset and service
bounds reject growth at their limits and preserve current identities.

Web-only updates are saved in `state/observability/web-status.json`.
The common page footer can use a validated independent heartbeat after
reading the bounded service section at the end of a compact shared snapshot.
If the shared Web observation could take precedence, the footer validates the
complete snapshot before using it. Missing independent observations and
unrecognized shared layouts also take the full validation path. Both footer
and operational readers apply the same service owner ordering and derive
freshness at read time.

Freshness is derived for each read. Midnight data requires coverage through the
preceding completed UTC day. Pageviews requires that day at or after 19:00 UTC;
before then the previous available day remains current. Interval policies use
the actual observation timestamp and an explicit maximum age. Missing coverage
or an unspecified policy yields unknown. Service heartbeats older than 90
seconds are stale. A saved stopped lifecycle remains an explicit observation of
shutdown. Evaluate freshness using the saved source clock for the related
dataset or service.

Preview writers select `dry-run/state/observability/status.json` and isolated
execution leases. A clean observability reset creates a new `store_id` and may
remove diagnostics/activity logs after their writers stop. It must preserve
`reports/`, publication checkpoints, completion markers and historical facts.
There is no parser or migration path for former status or log formats.

## Activity and diagnostics

`data.runtime.events` defines typed activity and the correlation context;
`data.runtime.logs` attaches shared logging handlers; `data.runtime.log_store`
owns safe append, rotation, retention and read-only queries. Activity records
describe explicit service, execution, dataset and publication transitions.
Diagnostics retain readable UTC messages and bounded tracebacks. Neither stream
is a substitute for the current status snapshot or a publication receipt.

| Stream | Runtime filename | Record bound | Segment bound |
|---|---|---|---|
| Activity | `logs/activity/YYYYMMDD.NNN.jsonl` | 4 KiB | 8 MiB |
| Diagnostics | `logs/diagnostics/YYYYMMDD.NNN.log` | 64 KiB | 16 MiB |

Dates are UTC and segment numbers start at `000`. Both streams share the current
date plus 29 preceding dates and a 512 MiB total budget. A process lock covers
each complete append, rotation and retention pass. Writers reject unsafe paths;
an append either retains its complete record or records a dropped write.
Oversized diagnostics include a truncation marker. When a segment fills,
writers rotate to the next segment.

Every activity record has a schema version, event identity, UTC time, process
`boot_id`, and applicable `run_id`, `parent_run_id` and `attempt_id`. Context is
isolated between concurrent jobs. Publication events retain actual confirmation,
including unknown edit counts, and dataset events follow durable acceptance.
The same IDs appear in diagnostic lines and saved status.

Collection and publication continue after logging failures. A bounded
fallback reports the failure when stderr is available. The next successful
append records how many writes were dropped. Check those notices and saved
status when activity is missing.

Readers enumerate the two streams independently and open existing regular files
only. Activity filtering uses UTC date, run identity and literal case-insensitive
text before the display limit. A response scans at most 8 MiB and displays at
most 100 events or 256 KiB, reporting truncation explicitly. Readers skip an
incomplete final line and report a malformed complete line as unreadable.
Downloads select one bounded segment. All reads use existing saved files.

### Article statistics selection metadata

`data/parsed/current-quality.json` is a bounded prepared frontend document.
It retains the universal article catalog, listing
and current-revision contributor projections, two default views and additive
`(grade, importance, year)` cells. Each cell retains counts, a counted length
histogram and Gaussian density sums on a shared 129-point grid. Null years remain
unknown. Article rows retain their source revision identities and one contributor
list with shares of at least 10%, ordered by bytes descending. Main-contributor
membership is derived from shares greater than 33%.

The `current-authorship` report retains a `targets` table with
`page_id: Int64`, `revision_id: Int64`, `title: String`, `grade: String` and
`observed_at: Datetime(us, UTC)`. The collector reuses immutable
`(page_id, revision_id)` evidence for unchanged revisions and persists retry
order. Older reports receive an empty targets table until the hourly
collector prepares them.

The report also retains public editor names by exact target page and revision.
The collector reads these from Wiki Replicas independently of token
attribution. The prepared directory uses them for all-article contributor
search, including editors whose text is no longer present. A verified history
can have an empty list of public editors. Missing history coverage stays
unknown until a collector pass supplies it. A separate `article-editor-attempts`
report records retry times and whether an exact head was unavailable. The
collector checks unattempted heads first, then retries previously attempted
heads after an hour. A changed revision has its own history and retry state.
The report starts with an empty queue and leaves the current-authorship bundle
compatible with earlier readers. A transitional bundle with an embedded retry
table is readable. Its next checkpoint moves that evidence to the separate
report before selecting a bundle without the embedded table.

The `article-creators` report retains one observation per article with its
target revision, creator name, and UTC observation time. A bounded Wiki
Replica read selects the first surviving revision in chronological order
through the exact target. The name is available when that revision has no
parent and its author is public. The collector saves a null name for a checked
history without a verified creator. The prepared directory uses the result
only for the matching article revision. New and changed heads enter the
collection first, and older observations are periodically verified again.
The live worker saves the available observations immediately after reading the
Chinese project membership. The checkpoint remains available if later revision
visibility, prose or history collection fails or runs out of time.

Both Project articles collectors attribute new or missing current revisions
locally. Replica metadata supplies the public revision history through the
exact target. The collectors reuse verified public bodies from the revision
archive and download missing bodies in bounded batches. The locked
[WikiWho library](https://pypi.org/project/WikiWho/1.0.3/) replays the saved
history, and the existing byte and prose scorer consumes its tokens.
Incomplete acquisition preserves the bodies already saved for the next pass.
A rejected or unscorable target stays pending, and a changed article revision
has its own retry position. Previously accepted hosted attribution remains
readable for the same exact revision. Saved stable-token corrections remain
bound to their original evidence.

### Background-prepared website presets

`data/webservice/quality-page-<locale>-<mode>-<basis>.json` stores schema,
source-generation identity, Vue bootstrap data, a native HTML view and
independently requested resources.
The normal (`0`) and all-class (`all`) presets cover three languages and two
contribution bases, for twelve pages. First requests serve these prepared
documents. Filtered chart requests select the saved catalog and render
Matplotlib SVGs in memory. Failed replacement preserves the last complete file.
Service health remains in `state`, separately from frontend documents and facts.

### English comparison and review metadata

`raw/enwiki-<day>.parquet` supplies subject/talk identities and latest revisions.
Additional replica metadata supplies Wikidata links and current candidate
categories: GAN, FAC, FLC, GAR, FAR and FLRC. These categories are refreshed even
when a talk revision is unchanged because transcluded templates may change them.

`parsed/enwiki-quality-dates.parquet` contains `page_id`, `en_class`,
`talk_page_id`, `oldid`, `aliases` and nullable `quality_date`. Its parser contract
and alias identity invalidate derived dates when rules change. Article history
includes relevant successful GAN/GAR/FAC/FLC events. Unknown dates are retained.

`parsed/enwiki-reviews.parquet` contains `page_id`, `talk_page_id`, `oldid`,
`en_reviews`, `aliases`, nullable `review_date` and nullable nomination `source`.
GAN dates come from its talk notice; FAC/FLC dates use the named nomination's
creation metadata. Other review kinds retain their current status without
inventing a date. The comparison bundles save the complete enriched rows and
publication membership, alongside their contributing revision keys.

Unchanged `(page_id, talk_page_id, oldid, kind/class, parser/aliases)` keys reuse
parsed results, including known unknowns. Changed parser rules reuse exact raw
English talk text. Batch API requests for missing revisions and use the talk
revision IDs in the page list. Wiki rendering and HTTP handlers use the saved
results.

### Newsletter subject-project classifications

The music, fictional-character, company and biography projects supply
newsletter topic classifications. One PageAssessments query retains their
intersections with current Video games articles. Collection uses the exact
database names `音乐`/`音樂`, `虚构角色`/`虛構角色`, `传记`/`傳記` and
`公司` and maps them to report labels.

These memberships are retained in the newsletter observation's annual DYK
rows (`year_review.dyk[].projects`) and prepared daily newsletter payloads.
They are consumed by both the wiki newsletter and the newsletter webpage:

| Source project | Saved consumer/category |
|---|---|
| Music | Newsletter topic “音樂” |
| Fictional characters | Newsletter topic “角色與元素” |
| Companies | Newsletter topic “公司與人物” |
| Biography | Newsletter topic “公司與人物” |

An annual DYK row can also carry an editorial `category` and an optional
`subcategory` from its issue's wiki feature. The annual review retains the
character subgroup order in `dyk_character_subgroups` and the revision in
`dyk_category_source`. The daily archive preserves these observations with
the rest of the review.

Primary project collection retains membership, revision IDs and categories.
Consumers read exact required bodies on demand. Article-statistics workers
fill measurements and attribution during idle time and reuse saved revision
bodies and analysis evidence.
