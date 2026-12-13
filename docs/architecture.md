# Architecture

Aranami turns observed Wikipedia project data into reproducible reports,
newsletter facts and read-only web pages. Scheduling, collection, storage and
publication have separate owners. This guide defines their contracts. Use
[Development](development.md) for local changes and [Administration](administration.md)
for Toolforge operations.

## Components and dependency direction

| Package | Owns |
|---|---|
| `runtime` | Scheduling, process lifecycle, source-cycle selection and report coordination |
| `tasks` | Source acquisition, audited wiki rules and reusable calculations |
| `data` | Schemas, validation, durable stores, disposable caches and publication records |
| `updater` | Wikitext projection, bounded edit summaries and intentional destination saves |
| `webservice` | Saved-data HTTP, HTML, localization and browser behavior |
| `shared` | Configuration, assessment profiles, read-only source adapters and generic text/file primitives |

`runtime` calls tasks, retains their results through data APIs, then coordinates
outputs. `tasks` may use `data` and read-only `shared.sources`. Within Aranami,
`data` depends only on its own modules and `shared`, and `shared` depends only
on its own modules. Both output packages consume saved, typed data. Publication
uses Pywikibot at its destination boundary.
Imports, help, configuration validation and HTTP app construction are inert.

```mermaid
flowchart LR
  R[Runtime: schedule and coordinate] --> T[Tasks: acquire and calculate]
  T --> S[Read-only sources]
  T --> D[Data: validate and retain]
  R --> D
  R --> U[Updater: project and publish]
  D --> W[Webservice: read and present]
  D --> U
```

Runtime jobs sequence a complete report pass. `tasks.zhwiki` and `tasks.enwiki`
own local template and page rules.
The Chinese newsletter belongs to `tasks.zhwiki.newsletter`; its reusable saved
schemas and archives belong to `data.newsletter`. Readers for historical wiki
formats in `tasks.zhwiki.legacy` supply those schemas.

`data.project_data` owns the immutable snapshot contract. `tasks.project_data`
provides the fresh source query; the store invokes the supplied builder only
after acquiring the capture lock and checking for an existing file.
`runtime.fetch.project_observations` selects daily versus hourly membership for a
source cycle. The generic cycle accepts this reader without importing runtime.
`data.website` validates the same saved envelope for collection and HTTP reads.

## Daily project observations

One immutable Parquet file represents each wiki, project and completed UTC day:

```text
data/archive/<YYYYMMDD>.parquet  # Chinese wpvg, permanent
data/raw/<project>-<YYYYMMDD>.parquet  # other projects
```

The filename names the day ending at the following midnight. Every new file
comes from a fresh full query; the previous file is only a comparison input.
Collection starts at midnight and finishes afterward. Two adjacent committed
files are required for a daily comparison. Initial captures and gaps leave
the comparison unknown.

Columns retain page identity, namespace and title, subject and talk revision
IDs, assessment labels, byte length, and Boolean redirect and task-force flags.
Independent projects have their own populations. Pageviews filters the parent
table’s saved task-force flags. [Storage](data/storage.md) defines the schemas
and historical formats.

The scheduled boundary, actual query start and finish are separate facts.
[Wiki Replicas](https://wikitech.wikimedia.org/wiki/Help:Wiki_Replicas) may lag;
the daily collector first waits for heartbeat replication through midnight,
then records the state available at query time. Delayed same-day queries
retain their actual times. Missed dates stay missing. A capture that crosses
into another UTC day fails.

Capture uses explicit schema and semantic validation, a wiki/project/date lock,
a content digest, same-filesystem staging, fsync and atomic replacement. The
first complete file wins. Readers reject damaged, unsafe, oversized or mismatched
durable files. The collector requires at least one captured project member to
prevent an empty source response from reporting mass departures.

## Assessments

`shared.assessment_profiles` resolves the exact wiki/project profile, then a
site-wide profile, then preserves unknown observations. Raw PageAssessments
values remain unchanged. Codes, long/short labels, aliases, ordering and article
classification are separate metadata. [Assessment profiles](data/assessments.md)
defines the audited Chinese Video games contract and site defaults.

Use the assessment profile to classify article content. Disambiguation and
set-index pages in namespace 0 belong to non-article classes. Null, empty
text, explicit unassessed labels and zero counts are distinct. Stored Enum
declarations preserve observed extra labels. Readers validate the saved
declaration and restore it when a Parquet reader returns String. Decode
independent encodings before joining tables.

## Toolforge services

The hub runs the midnight snapshot, hourly reports and Pageviews on its UTC
clock. It commits project membership before dependent collection. The hub
runs at most two child workloads at a time. While its hourly pass still has
wiki work due, at most one slot can be occupied by other work. If only one
slot is free, the next ready wiki workload takes it. Full dashboard and
newsletter collection can use spare capacity and can use either slot once
the wiki work finishes or exhausts its attempts. The web service reads
saved results.

The assessment log can read its destination and publish from committed daily
snapshots as soon as the capture completes. It gets first choice among ready
wiki workloads on the first attempt. Other reports run when their required
sources are ready. Within each group, first attempts precede retries. A
queued workload takes a slot only when a child can start. Pageviews download
can hold its slot across hourly boundaries and retains its selected cycle
through publication. During shutdown the hub stops admitting work and gives
active children a bounded grace period. Unfinished children leave their
work due for a later pass.

The updater checks a destination against the saved baseline before publishing.
Unconfirmed work stays due. Each daily success checkpoints its UTC day, and
each hourly success checkpoints its UTC hour. Leases prevent concurrent owners.
The disposable report inputs live under `cache/.toolforge-inputs`, with phase
and workload receipts in `state/toolforge-jobs`. The continuous maintenance
service checks saved data freshness and coverage. The hub consumes repair
requests from its latest audit.

The five-minute article pass shares one fresh membership observation per wiki.
Current and historical revision inventories use the observed page and revision
IDs directly. Chinese per-page metadata also resolves canonical subject and
talk titles from the same rows. Bounded passes archive the exact public head
of every observed nonredirect mainspace project page in the wiki's revision
shards. They reuse verified bodies, promote usable copies from the former
current-article cache, and download missing heads in batches. New heads
advance the coverage index while earlier archived revisions remain available
for validated reuse. The pass refreshes affected per-page facts.
Historical checks become due at 11:00 and 23:00 UTC and resume from saved
cursors. A due sweep has its own time within the source pass and can advance
after a current-source error. A separate worker publishes the web results
from saved evidence even when source acquisition fails. A verified historical
change advances that talk page's history version. Assessment proofs require
the current version and talk head. Hidden or deleted text is retired from
managed caches.

Between regular checks, maintenance advances a single bounded Article
Statistics stream after the hub records the hourly membership and a terminal
foreground fetch outcome. The next five-minute refresh, :38 audit or :58
deadline bounds each slice. Maintenance checkpoints before handing off the
shared writer lease. It defers backfill if the container reports a memory
limit below 1,280 MiB. The coverage receipt marks when the initial backlog
has been checked. Current contributor evidence has a separate hourly
checkpoint and continues in idle slices after that initial pass.
The operational status page shows the installed services and independently
retained workload outcomes.

The web backend uses shared NFS and can reuse authenticated Article List HTML
in Toolforge Redis. [Deployment and allocations](administration.md#register-toolforge-services)

## Scheduling and source selection

`shared.config` owns scopes, destinations, UTC triggers and website freshness;
`/api/config` exposes that configuration. The collector covers the configured
Chinese parent and Pageviews taskforces. Cross-wiki enrichment keeps its own
observation time. Required datasets commit before a consumer can prepare.

See [Toolforge jobs](administration.md#register-toolforge-services) for launch
schedules and resource allocations. Daily assessment and newsletter work use
committed midnight membership. The quality collectors use retained talk
history and measure changed articles and attribution in bounded workers.

A source cycle and its retries reuse the selected daily dataset. Midnight
consumers obtain it under the capture lock. Later hourly observations use
separate files. Retain evidence for future reports before its disposable source
cache expires.

The primary project collector starts each hourly due batch. At midnight
it commits daily observations before retaining the current-hour page list.
Later hours query current membership once per project. Those lists already
contain subject and talk `page_latest` values. One indexed category query per
wiki retains all project category links and complete configured assessment-list
categories, including matching pages outside project membership. Null category
placeholders distinguish known uncategorized pages from uncovered IDs.

Adapters supplement uncovered page IDs or categories with read-only replica
queries. Daily consumers retain immutable membership. Preview caches stay
isolated, and startup recovery preserves the hourly schedule.

`new_pages` and `pageviews` remain daily work with conditional hourly retries.
Their normal readiness boundaries stay midnight-idle and 19:00 UTC; both wait
until collection finishes before preparing publication.

The on-wiki report schedule shows the next eligible execution. New pages
checks hourly while any required retained date is missing. A saved or verified
unchanged report with complete coverage records a configuration-bound checkpoint.
The hub uses that checkpoint before admitting either New pages phase, and the
schedule advances to the next UTC midnight. The next hour remains eligible
when a due check is missed or its result leaves required dates unconfirmed.
A source pass may hand off a skip timestamp before the next readiness boundary.
When that boundary arrives, publication requires fresh source inputs.
Pageviews makes a new report date eligible at 19:00 UTC. Its Toolforge retries
can carry an incomplete cycle across midnight. The recovery monitor projects
its registered UTC checks with the same New pages completion evidence.
Hourly reports continue on their ordinary checks, and a disabled or missing
schedule retains its availability state. Live status also observes the report
checkpoints and UTC hour boundaries when the saved execution history is quiet.

DYK and website review/discussion acquisition batch-check source revision IDs
and parse changed revisions only. Each pass still checks current membership,
category/template aliases, date windows and destinations.

In the manual recovery monitor, APScheduler coalesces missed triggers and
permits one active invocation per routine. Startup recovers due work unless
`run_immediately=False`. Shutdown stops dispatch and drains active work before
closing resources. `runtime.run_once` performs selected work on demand and
preserves schedules. A historical anchor determines the report date. Source
observations retain their actual times, and Pageviews readiness uses the
current clock. Website and wiki results checkpoint independently.

## Retention and publication

`data.reports.ReportStore` retains complete reusable tables, manifests and
wikitext beneath `data/parsed/`. An atomic selector points to a complete
generation and its predecessor. Ordering and predecessor checks keep the latest
valid result selected. Renderers apply display limits after the store retains
all source rows.

A report pass validates destination settings, prepares facts, retains the full
proposal, rechecks the destination, saves, then records the outcome. Storage
failure blocks publication. Failed or unconfirmed saves retain the proposal and
its baseline digest. Retries use confirmed publication membership for removals
and restorations. Confirmed save, no change, deferral, failure and unknown edit
count remain distinct outcomes.

Scheduled DYK preparation reuses retained destination text selected by its
current revision. Once the proposal is retained, a byte-identical proposal can
be confirmed by the live wiki's matching revision ID and public text digest.
Scheduled assessment lists batch this check after retaining the candidate
proposals. Each list keeps its own result and publication receipt. A missing,
unavailable or different head requires a fresh text comparison. Changed
proposals use the revision from a fresh text comparison as the MediaWiki edit
base. Use create-only when the preflight confirms the destination is missing.
A saved receipt requires the new revision returned by the edit operation.

Preview writes stay under `dry-run/`. A live run is required to advance
production datasets, publication membership, completion evidence or live status,
save wiki edits, or request a PexBot refresh. The preview summary links flat
UTF-8 wikitext companions and retains complete data bundles separately.

## Report contracts

**Assessment changes.** Compare wiki/page IDs with Polars joins. Renames preserve
identity. Report a project departure using the last observed namespace and
title. Default retention is 30 completed days, configurable from 1 to 365.
Only adjacent unchanged files may produce `無變更`. Record assessment changes
when the assessment differs. Published history and unsaved proposal text survive
the new comparison baseline.

**DYK.** Candidates and completions are separate. A repeat nomination can appear
in both; only a new completion date proves another pass. Require paired `dyk`,
`dykn`, `dyk-chart-x` and `dyk-chart-y` managed ranges. Charts use comma-space
CSV. Preserve nomination/completion dates and source revisions rather than
assigning collection dates.

**New pages.** Discover creations and `mw-removed-redirect` revisions in each
half-open UTC day, including pages outside project assessments. Apply the same
namespace, redirect and relevance rules to both. Parse every eligible candidate's
source independently of project membership. Assessments enrich class icons only
after discovery. Text filtering uses parsed active prose and verified metadata,
with context for ambiguous keywords. Exclude comments, references, URLs, code
and navigation from matching. Deduplicate by page ID, retain timestamps
and conversion notes, and keep the existing output style. Verified game-cover
license and rationale templates establish relevance for file pages. Fill gaps
in the previous calendar month chronologically; explicit `days` can override
retention. Include even-numbered subject namespaces except user pages. Order
articles, drafts, then other pages, sorting each group by responsible registered
user ID and event time. Wait for ordinary scheduled work to finish. Retry failed
collection at each hourly boundary while idle and stop until tomorrow after
confirmed completion. Expire old records without refreshing icons alone.

**Pageviews.** The homepage ranks current project articles in Wikimedia's
daily top 1,000. A day becomes eligible at 19:00 UTC on the following date.
The hourly fetch retries older fallback results until it reaches the newest
eligible day, including across midnight. It searches at most seven completed
dates and retains the last accepted result on a failed read.

Detailed Pageviews uses all-access/user observations from the
[Wikimedia Pageviews API](https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/reference/page-views.html).
Detailed traffic acquisition and calculation waits until 19:00 UTC, including
historical catch-up. Yesterday additionally requires all 24 distinct site
hours, positive aggregate traffic, the daily top list and up to three leading
article probes. Apply readiness checks to anchored runs, previews and cached
history. Retry at :00 while behind and stop catch-up on failed or unconfirmed
publication. Select each report's parent and task-force membership from its
completed-day file. November 2 traffic consumes `20261102.parquet`, captured at
the November 3 boundary, even when processed later. Each catch-up date has an
independent source cycle and membership provenance. Publication of each date
requires its own historical observations.

Download fresh daily observations for the configured history window (800 days
by default), extending it for comparisons. Wikimedia can revise counts for
completed days, so a new report batch reads the whole required range for each
article. Catch-up dates in the same batch can reuse fresh coverage through the
accepted endpoint. The article adapter requests gzip for the larger responses.
Failed downloads preserve the prior selected dataset. Unknown responses remain
unknown. Verified full batches may use provisional zeroes after the first real
observation for ranking. Store only measured traffic as observed rows and
reject batches without target-day observations. Persist detailed `daily`,
frozen `members` and `coverage` Parquet before publication so newsletters and
webservices can reuse them locally.

Titles, assessments and taskforce flags come from midnight even when traffic
arrives much later. Compare ranks against the prior non-overlapping equal-length
period and preserve unknown prior ranks separately from “New” entries. Use
calendar-year boundaries for annual figures. Read the wiki checkpoint from
`<!-- report date YYYY-MM-DD -->` and save missing dates consecutively. HOT/v2
uses one `#invoke:PJ:VG/HOT/v2` JSON call per list, actual taskforce identities,
complete periods and explicit nulls. Official site ranks cover the top 1,000.
Project rankings cover the frozen cohort.

**English project directory.** The daily English Video games snapshot owns
membership and English assessments. During the article data pass, indexed
English page IDs resolve to Wikidata items and Chinese sitelinks. Mainspace
Chinese pages supply their own project grades. A completed lookup records
the absence of a counterpart. The same batch records public English
creation times and the visibility of the selected article revisions.
Prose and attribution observations are bound to the English page, revision
and list extraction policy. The reader joins only matching public revisions.
The collector counts readable words in the exact English revision. As on
the Chinese article list, attribution replays the article's public history
through that revision with the locked WikiWho library. Verified bodies come
from the project revision archive. Missing bodies are downloaded through
the Wikimedia revision source and saved for subsequent passes. The scorer
matches the surviving tokens to the target's exact text. The list grades FL
and List include readable template values. Existing exact-revision answers
and main-author observations remain readable. Public revision evidence
supplies creators, editor participation and edit history. Assessment entry
evidence matches the observed talk revision. Pending observations stay
unknown, and each acquisition can checkpoint independently. The webservice
reuses the Article List representation and selection with English facts. It
preserves the original Chinese grade and link in each counterpart cell. See the
[directory contract](webservice/quality-analysis.md).

The English membership comparison pairs the daily PageAssessments snapshot
with an independent capture of the current English
[WikiProject assessment categories][enwiki-assessment]. The comparison is
retained for that membership generation and uses the subject ID for talk
category members. Missing or failed acquisition leaves the comparison
unavailable for a new snapshot.

[enwiki-assessment]: https://en.wikipedia.org/w/index.php?oldid=1360114418

**English quality history.** The daily English Video games snapshot supplies
article and talk identities. Current FA, FL and GA members, project members
in the former-recognition categories, and members with retained history
are eligible for acquisition. The category lookup is disposable and only
discovers candidates. The exact saved talk revisions establish events.
[English Article history][enwiki-history] supplies completed promotions,
relistings and withdrawals. Standalone GA and DelistedGA talk templates
supply fallback evidence. An explicit outcome with an unresolved date
remains an undated event. Failed, hidden and mismatched revision reads
leave earlier accepted snapshots available for retry. English versions
live in `data/parsed/enwiki-article-history.parquet`, with their own wiki's
page identities and a parser contract. The history projection counts dated
events from the latest retained snapshots, including observed members that
left the project. It represents saved coverage and grows as the bounded
collector advances. The article list independently uses current project
membership and its exact-revision enrichment.

[enwiki-history]: https://en.wikipedia.org/wiki/Template:Article_history/doc#How_to_use_in_practice

**English comparisons and delegated reports.** English grades, Wikidata links
and promotion dates retain their own source times. Stable IDs survive renames.
Quality results order FA/FL/GA by promotion date with unknown years last.
Current FAC/FLC/GAN candidates outside the listed grades appear first under
`参评条目`, with their existing grade and nomination type, ordered by newest
nomination date first. Same-day candidates use English title order, and unknown
dates appear last. Proven nomination starts are separate from promotion dates.
Existing quality members retain their date and ordering while active review
types appear beside their grade, such as
`GA/GAR`. Summaries include the current candidate total on every update when it
is positive. Count candidates outside the existing quality membership.
Required count/body ranges preserve original baseline evidence. PexBot retains
unknown edit counts, configured roots, a 24-hour cooldown and 15-second spacing.

**Newsletters.** Chinese extraction and issue workflows live under
`tasks.zhwiki.newsletter`. Normal saved providers combine non-overlapping
historical records with new observations. January statistics use explicit
periods through the same interface as other issues. Frozen published/cancelled
issues retain facts; delayed drafts can improve. [Newsletter data](tasks/newsletter.md)
defines source coverage, archives and editorial contracts.

## Saved website and consistency checks

HTTP reads saved data only. Background collection owns source clients and
saves each dashboard report independently. The updater owns publication.
Failures retain the last complete result; confirmed empty differs from missing.
Newsletter requests render selected saved facts through updater formatters.

The hourly `project_alerts` report matches project subjects across namespaces
to Chinese Wikipedia's active discussion boards and maintenance categories.
The actual discussion takes precedence. Daily deletion logs, current
nomination subpages and signed requests on a central list can identify a
case without a tag. Subject and talk templates supply additional current
cases, destinations and links to local discussions. A category match can
predate the project banner. Resolve cases by subject identity and workflow.
Keep separate identified discussions distinct and coalesce repeated
observations of the same case. Several signed merge requests can share
one month heading. Their recorded filing time, account and directed
targets distinguish the requests even when their discussion links match.

Project activity retains confirmed closures for seven UTC calendar days,
including the closure day. Review rows may carry `closed_at` from the source
or `closed_observed_at` when the source records a result without its time.
The first observation keeps its date across later refreshes. The report's
optional `closed_items` keeps recent review results after they leave their
boards and keeps verified maintenance closures outside the active alert list.
Keep a link to the revision that records the decision. An ended or archived
case requires evidence from its own source. A missing tag, absent board entry
or failed collection supplies no result. The opening date remains the activity
date when the dashboard shows a result.

Page and local file deletion use separate `記錄/YYYY/MM/DD` logs. Read the
current UTC day and the seven preceding days, exact daily log members of
`進行中的存廢討論`, and the daily logs transcluded in the two `積壓討論`
backlogs. An explicit day on an active nomination tag can identify an
additional log. Match file nominations to assessed local file page IDs.
The `文件删除候选` category supplies a current file nomination marker.
[Page deletion backlog][alert-page-backlog] ·
[File deletion backlog][alert-file-backlog] · [File nomination tag][alert-ifd]

Use the matched signed opening for the discussion date and initiator. A later
reply can identify the discussion without identifying the original proposer.
Split, merge and move proposals can additionally carry `tag_placement` with
the UTC timestamp, public editor and revision ID of the edit introducing the
active local template. Project activity uses that edit for the date and byline
when available. The signed opening still identifies the discussion, including
separate merge requests that share a section. Where the introducing edit is
unavailable, use the supported discussion or template date at its recorded
precision. A category timestamp serves as a history search hint. Unresolved
openings on active rows retain the report's separately labelled check date.
Keep the actual section fragment, canonical subject and target links, and the
source revision for parsed evidence. The saved subject URL includes the
observed section when a split tag is on that subject. Merge direction is
relative to the displayed subject.
Deletion participation counts distinct signed respondents after the
nomination. The delete and keep counts describe explicit recorded positions.
Preserve an observed zero independently of missing or ambiguous evidence.
`project_alerts.json` uses the standard independent report envelope and its
public projection in `dashboard.json` is optional for older snapshots.
New evidence fields are optional for existing saved rows. A failed read
retains the preceding successful report and its observation time.

Deletion nominations, speedy deletion, and suspected copyright violations
use `条目删除候选`, `快速删除候选`, and `怀疑侵犯版权页面`. Split proposals
use `需要拆分的条目` and its direct dated subcategories. Merge proposals use
`全部需要合併的條目頁面` and `需要合併的非條目頁面`. Talk-page categories
include `維基百科徵求意見`, `維基百科編輯被保護頁面請求`, `討論中的移動請求`,
and `待处理的移动请求`.
The notability and substub alert kinds use their [maintenance categories](tasks/project-activity.md)
to discover marked articles. For notability, verify the introduction of the
active `Notability` template against its parent revision. Use that edit's UTC
timestamp and public editor. The template date can guide the history search.
When the placement cannot be verified, record the current flag at check-date
precision. Substub observations record the current flag and check time.
[Alertlivebot configuration][alertlivebot] · [Split][alert-split] ·
[Split category handling][alert-message-box] · [Merge][alert-merge] ·
[Move categories][alert-move] · [RfC][alert-rfc] · [Edit requests][alert-ep]

[alertlivebot]: https://github.com/shizhao/alertlive/blob/main/alert_config.py
[alert-page-backlog]: https://zh.wikipedia.org/wiki/Wikipedia:頁面存廢討論/積壓討論
[alert-file-backlog]: https://zh.wikipedia.org/wiki/Wikipedia:檔案存廢討論/積壓討論
[alert-ifd]: https://zh.wikipedia.org/w/index.php?oldid=77076969
[alert-split]: https://zh.wikipedia.org/w/index.php?oldid=77171957
[alert-message-box]: https://zh.wikipedia.org/w/index.php?oldid=95310630
[alert-merge]: https://zh.wikipedia.org/w/index.php?oldid=94465333
[alert-move]: https://zh.wikipedia.org/w/index.php?oldid=73021815
[alert-rfc]: https://zh.wikipedia.org/w/index.php?oldid=88694398
[alert-ep]: https://zh.wikipedia.org/w/index.php?oldid=95844741

Articles for Creation uses the [pending draft category][afc-queue] for
both waiting and in-review submissions. Confirm the current submission
from direct [AFC submission][afc-template] templates on the associated
draft or user page. The [resubmission form][afc-resubmission] can append
the active notice below the older ones, so use the newest explicit
submission timestamp. A review outcome takes precedence for the same
submission. Use `u` for the submitter and the UTC `ts` for the opening.
Keep missing fields unknown and link to the draft for review.

[afc-queue]: https://zh.wikipedia.org/wiki/Category:正在等待審核的草稿
[afc-template]: https://zh.wikipedia.org/w/index.php?oldid=93060854
[afc-resubmission]: https://zh.wikipedia.org/w/index.php?oldid=57437686

Video games featured and good topic nominations and reassessments use signed
sections on the Video games WikiProject talk page. A candidate identifies its
topic subpage and a specific nomination grade or reassessment. The topic
box supplies the lead article and members. At least one must match current
project membership, and one alert represents the group. Keep the exact
discussion anchor and opening signature. Closed discussions and the potential
topic catalogue supply no active cases. The sitewide topic review remains a
draft. [Project procedure][alert-topic] · [Topic group source][alert-topic-box]

[alert-topic]: https://zh.wikipedia.org/w/index.php?oldid=91798272#流程
[alert-topic-box]: https://zh.wikipedia.org/w/index.php?oldid=90777350

Reviews require verified headings/categories, canonical titles, original
anchors and source revisions. Response activity excludes
nominator-only replies; unknown participants and dates stay unknown.
Review cards retain opening/reply authors, signature counts and verified
DiscussionTools comment anchors. Active discussions cover level-two topics
on associated talk pages in every project namespace. The central project talk
page also treats level-three headings as separate topics. Collection retains
signed activity in the preceding 30 days. The dashboard keeps every topic
with a comment in the last seven days and can add earlier topics from the
four-week archive to balance the columns. Latest comments lead across subject
types and assessment grades. `/discussions/` groups
the last 28 days by article week and the same nonarticle types, newest
comment first per group. Both discussion views omit assessment chips.
Recognized reviews are excluded from general discussions by exact section or
verified comment identity, preserving other topics on the same talk page.
Collection also excludes archived sections whose move notices identify a
configured community review source. Changes to this rule refresh the saved
reviews report and reparse cached discussion revisions.
Activity evidence comes from signed comments in the topic's own wikitext. The
dashboard selects at least four available showcase entries from upcoming
appearances and the latest distinct subjects shown on the homepage across
featured articles and lists, good articles, DYK, news, and anniversaries. It
can include additional candidates when the highlights column is shorter.
Saved source reports refresh hourly and revisit the last observed UTC day to
capture appearances between passes. They retain the complete window and
enough earlier dated subjects to fill the showcase across quiet periods.
The dashboard snapshot contains observed appearance evidence. The dashboard and
current newsletter preview read the same forecasts from private source reports.
Those reports retain current dated slots for the next two UTC dates and pending
estimates from the DYK closed-passed queue, with saved article introductions for
the dashboard cards. The dashboard includes DYK estimates
later today and beyond the two-day schedule window. The newsletter preview
selects the next two UTC dates within its issue. A forecast source failure
preserves confirmed refreshes and any still-current saved forecast rows.

Consistency worklists compare verified nomination banners, article award tags,
recorded homepage dates, manual certified lists and quarterly challenge rows.
They retain source/checked revisions and actual observation times. Record
unknown coverage when a required source fails. Quarterly suggestions require
exact historical boundaries. Editors review and apply the proposed changes.
The [consistency-check guide](webservice/maintenance.md) defines the checks
and their limits.

The public frontend serves versioned assets and forwards requests to the
private FastAPI backend. The backend serves localized HTML with native
controls, bounded table fragments and read-only WebSockets.
The optional Vue compatibility view requests the localized page model. Use
escaped text and security headers, with debug/reload disabled. Dynamic responses are
no-store; matching digest assets and prepared quality resources are immutable.
Quality resource URLs identify the locale and saved preset explicitly.
Locale selection is query,
cookie, then Accept-Language. Saved title identities and link anchors keep
their original spelling; article and discussion-heading display labels follow
the interface's Chinese script conversion. Taiwan article labels additionally
use saved MediaWiki `Games` and `Games-zh` conversion-group results collected
in the background with exact transcluded revision provenance. The Article List
evaluates creation, last edit and contributor conditions from the same saved
directory as the displayed rows. A short-lived worker reads current replica
facts for wiki conditions and title previews. It scopes subject IDs to the
directory's source wiki before resolving relationships and cross-wiki links.
Mixed expressions combine the
directory's known matches and nonmatches with those replica observations
using three-valued logic. Links and forms work without scripts.
[Frontend](webservice/frontend.md) owns browser behavior, including the
common page and attribution layout.

## State and source semantics

| Runtime path | Contract |
|---|---|
| `reports/` | Durable datasets, reusable results and independent archives |
| `state/observability/status.json` | Versioned service, execution, dataset and publication observations |
| `logs/diagnostics/` | Bounded UTC diagnostic segments for investigation |
| `logs/activity/` | Typed UTC activity segments with process, execution and attempt identities |
| `cache/` | Bounded disposable optimization |
| `dry-run/` | Isolated observations, datasets and proposed edits |

`shared.support.dates.parse_iso_date` reads machine date fields in `YYYY-MM-DD`
form and returns `None` for missing or invalid input. Each input boundary
decides whether a missing date represents unknown coverage or invalid data.

`shared.support.timestamps` reads ISO timestamp fields at input boundaries.
`parse_aware_timestamp` preserves the supplied offset and `parse_utc_timestamp`
requires a zero offset. Both return `None` for missing or invalid fields. Each
data reader owns its format, precision and length requirements and decides how
an invalid field affects the record. Website section caches require whole
seconds with `Z` or `+00:00`. Presentation converts accepted offsets to UTC.

`data.runtime.status` owns the sole saved-status interface. Web writes its
heartbeat through an independent store, merged with the shared status on read.
Service lifecycle and heartbeats describe the web process and any recovery
monitor. Execution records describe
individual reports and collections; dataset records describe accepted generations
and coverage; publication records describe destination attempts and confirmed
saves. A successful task may make zero edits, and a failed collection may still
commit useful independent datasets. Use the record for each domain to report
its outcome.

Writers merge under a process lock and file lock, validate the complete snapshot,
and atomically replace it. A persisted `store_id` identifies a reset generation.
`revision` increases with each accepted update. Choose the current owner by
its recorded times and order its updates by sequence number. Preserve
terminal executions.
All active executions survive pruning. Completed executions from the preceding
168 hours remain available, with at most 64 stages each. A safety cap of 8,192
completed records and a 64 MiB envelope limit may expire the oldest complete
records sooner while preserving active work and the other status domains.
Publications retain the latest attempt for each bounded destination and its last
confirmed save. Read this state through the saved status store and use the logs
for investigation.

Execution leases identify live owners. Startup recovery marks abandoned work
interrupted with the detection instant; its unknown finish, duration and save
count stay null. Durable publication checkpoints and accepted data persist
when an observability write fails. Writers retain corrupt status in place and
the reader reports it as unavailable. Preview status and leases stay under
`dry-run/state/observability/`.

`read_status` distinguishes missing, corrupt and unreadable observations and
recomputes freshness at read time without writing. A service heartbeat expires
after 90 seconds. Dataset freshness follows its declared midnight, 19:00 UTC
Pageviews, or interval policy. Missing measured coverage stays unknown. The
monitor combines the Web heartbeat with the deployment identity for its uptime
summary. Report timing uses independently saved Toolforge schedules. HTTP
handlers read this envelope. Service-owned heartbeat tasks perform writes
outside requests. [Saved data](data/storage.md#observability) defines the storage
contract. Runtime data stays under `/data/project/aranami`, outside immutable
source and installed dependencies.

Only unambiguous paired `aranami` comments delimit generated wikitext. Preserve
surrounding text, attributes and functional section tags. Parse nested wikitext
with `mwparserfromhell`; use Pywikibot for namespace/title normalization and
canonical page URLs. Verify local templates, documentation, aliases and invoked
modules before changing an extractor; Chinese and English semantics differ.

The [updater instructions](../src/updater/AGENTS.md) define edit-summary
formatting and the byte limit. Use measured counts and omit deployment versions
and timing from edit summaries.

Historical evidence remains ordinary data when its original extraction code
retires. Source-specific import receipts preserve provenance and validated
coverage. The [storage guide](data/storage.md#retained-historical-evidence) defines
how to validate a replacement before retiring its source.

### Cross-language article badges

The `website-badges` acquisition discovers subjects through the [Wikidata
video game data model][wikidata-games]. It includes games, series, add-ons,
mods, [platforms][wikidata-game-platform], controllers, genres, themes,
features, mechanics, engines, characters, developers, and publishers. The
scope follows instance and subclass statements and includes items whose main
subject or list subject matches the same scope. Each result needs a
nonredirect Wikipedia sitelink. The collector and the report's Selection
rules dialog use the same class IDs from `shared.wiki_badges`.

The source adapter reads item IDs from the main Wikidata Query Service graph
and validates sitelink responses in batches of up to 50 IDs. Every nonredirect
Wikipedia sitelink contributes its title, URL, and distinct recognition
badges. The report supports featured articles, featured lists, good articles,
good lists, and recommended articles. Its count is the number of distinct
non-Chinese Wikipedia editions carrying at least one selected badge.
A topic can have a count of zero. The current day's saved
Chinese 电子游戏 project membership supplies the assessment for its Chinese
sitelink. The collector checks Chinese sitelinks outside that membership
against the main-namespace page table and excludes redirects and absent
pages. A member with no class is unassessed. A confirmed article outside
the project has no banner in this snapshot.
[Badge semantics][wikidata-badges] · [Wikibase badge configuration][badge-config]

The Wikidata speaker estimate takes the largest best-ranked P1098 quantity
for each P424 Wikimedia language code. When a topic has no Chinese or
English title, its fallback title uses the edition with the largest speaker
estimate, with ties broken by edition code. [Wikidata language use][wikidata-speakers]

The web report orders its language choices and foreign sitelinks by the
principal language editions of the top 20 markets in the published 2015
games revenue ranking. Shared languages take their first market's position.
The order is `en`, `ja`, `ko`, `de`, `fr`, `es`, `it`, `pt`, `ru`, `tr`, `nl`,
`hi`, `pl`, then the remaining codes in alphabetical order. The topic column
shows the Chinese edition when available. [2015 games revenue ranking][games-revenue]

The saved Parquet generation retains the assessment date separately from the
actual collection time. Sitelinks use item ID and edition as their key.
Language estimates use edition codes. Retain explicit empty observations
after a complete read and keep the previous generation selected after an
acquisition failure. The Wikidata scope has its own storage key. HTTP reads
use only saved observations.

[wikidata-games]: https://www.wikidata.org/wiki/Wikidata:WikiProject_Video_games#Data_model
[wikidata-game-platform]: https://www.wikidata.org/wiki/Q27666158
[wikidata-speakers]: https://www.wikidata.org/wiki/Property:P1098
[games-revenue]: https://gamingrespawn.com/featured/2466/top-100-countries-by-games-revenue-revealed/
[wikidata-badges]: https://www.wikidata.org/wiki/Help:Badges
[badge-config]: https://noc.wikimedia.org/conf/highlight.php?file=InitialiseSettings.php#l10452

### Saved dataset updates and article comparisons

Collection retains bounded file-level outcomes separately from service health.
The operational status page reads those records and exposes retained Parquet
baselines through the read-only, paginated dataset viewer. Missing historical
clocks stay unknown. An active collection requires a current heartbeat.
The update schedule lists ongoing collectors, including independent manual
processes, and every collection due or queued within the next hour. Recent
file outcomes are displayed for two hours. Manual collection ownership refreshes
every thirty seconds; its process identity is independent of the scheduler.

Hourly category collection includes all fifteen article/list grade categories.
It compares complete category membership with PageAssessments in both directions
and retains disagreements with both source identities. The article-statistics
page and its dialogs render saved calculations.
