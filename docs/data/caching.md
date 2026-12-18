# Caching and freshness

Start with the consumer. A successful source read can be shared for one pass, a
parsed result can survive a restart, and a browser response can belong to an
earlier published generation. Each layer has a separate validity check. Paths
below are relative to the runtime home.

## Source reads

Each article backfill worker keeps a [status cache](../../src/data/runtime/status.py)
for one pass. Each poll reopens `status.json` and recalculates freshness.
The worker reuses validated records as read-only data when the path and
file identity match. A change triggers validation of the new file.
A missing, unreadable or invalid file yields an empty set of executions.

[Project cycles](../../src/runtime/fetch/project_observations.py) pin a Replica
observation per wiki. A daily consumer requires its exact saved midnight
boundary. The [source context](../../src/shared/sources/cycle.py) shares
membership by wiki and project, covered categories and successful top lists.
Nested passes isolate their observations. Closing a pass clears them, including
copies of its context. An observed empty category is usable. An uncovered
category can require a query.

For both saved heads and live Replica rows, the database namespace
determines the full title. Restore spaces in the database key and
prepend the localized namespace once. Keep prefixes inside the key
literal. For example, namespace 828 and `PJ:VG/NL/data` identify
`Module:PJ:VG/NL/data` even where `PJ` is an alias for WikiProject.

The [wiki reader](../../src/shared/sources/wiki.py) keeps the text, page
ID, revision ID and UTC edit time together for each title and cutoff.
Selecting a cached current or historical text restores its own evidence.
Project list checks use the revision time in `source_timestamps` for
the editor's base revision check. An unknown edit time leaves the
finding available without a script action. Never substitute the time of
the check. Reading these fields requires no additional wiki request.

The same reader records `source_redirects` when the title query follows
a redirect to an existing page with a known ID. A spelling change from
normalization or script conversion alone does not qualify. A redirect
chain that includes a section target cannot be rewritten as a link to
the whole page. Cached aliases retain these distinctions.

| Input | Reuse and expiry |
| --- | --- |
| Site top lists | Separate production and preview process caches keep up to 24 complete results each for one hour, keyed by normalized hostname, all-access and exact period. Failed or absent results remain due. |
| [Revision text](../../src/shared/sources/revisions.py) | Verify current ownership and visibility through supplied observations, pinned heads or replica metadata before reuse. Check the bytes against the stored digest. Hidden text is withdrawn. SQL misses require source verification. Chinese and English project passes use [RevisionStore](storage.md#revision-files-and-coverage) and the optional [mirror](project-revision-mirror.md). |
| Other wikis | `cache/revision-contents/revision-text/<digest>/` stores `revision`, `sha1`, `text` and `used_at` per wiki for 30 days since use. Limits are 5,000 rows, 1,000,000 UTF-8 bytes per text and 16 MiB per table, with an 8 MiB staging budget for text plus row allowances. Successful reads can persist even when later work fails. Preview uses `dry-run/`. |
| [Report membership](../../src/data/runtime/report_membership.py) | `cache/report-membership/<digest>/` binds destination wiki and full report title to one published revision. Rows carry `revision_id`, `title` and optional source `page_id`. One null member denotes an empty report. Mismatched revisions miss. Stable IDs recognize moves. A preview can seed the original revision's membership. |
| [Report inputs](../../src/data/runtime/report_inputs.py) | `cache/.toolforge-inputs/` keeps one selected bundle per report. Schema 2 binds typed values and Parquet tables to a UTC cycle and revision restriction epoch. Missing or mismatched input requires another fetch. |

Keep raw revision caches and intermediate evidence private. Revision
bodies, anniversary sources, repair inputs, article extracts, alert evidence,
review parses and reply anchors produce no public file events, preview
links or dataset history copies. The source collector records its request
counts independently. The website publishes the verified results.

### Pageviews

[Daily observations](../../src/data/caching/pageviews.py) live under
`cache/pageviews/<escaped-lowercase-host>/observations/`. Each page has one row
with null `date` and `pageview`, plus unique dated counts within
`[coverage_start, coverage_stop)`. A marker describes the request interval.
Only dated rows prove continuity. An explicit zero counts as a measurement. An
omitted day stays unknown.

The [report collector](../../src/tasks/zhwiki/pageviews.py) opens an empty
staging selection and can share covering downloads within an active batch.
Where retained histories are supplied, a continuous prefix can seed a
supplement. A gapped supplement triggers a full refresh. Fresh replacements
exclude old counts for omitted dates. The collector saves active titles after
availability and ranking checks, normally retaining 800 days plus temporary
catch-up allowance. Preview writes go under `dry-run/cache/`. The
[durable snapshot](../../src/data/pageviews.py) separately feeds
`cache/directory-pageviews.parquet`. Its contract tracks the selected source
files, window length and averaging rule. For each Chinese page ID, use the
observed dates in the 60 days before the earlier of the coverage stop and the
UTC calculation date. Count measured zeros, skip gaps and round the mean to
the nearest integer with halves rounded up. Omit pages with no dates or
duplicate dates. Rebuild older complete-coverage caches on the next projection.

## Dashboard and parser checkpoints

The [website worker](../../src/runtime/fetch/website.py) stores private section
results in `data/parsed/`. Look for `reviews.json`, `project_alerts.json`,
`recognized.json`, `dyk.json`, `news_history.json`, `pageviews.json`,
`newsletter.json` and
[`consistency.parquet`](../../src/data/caching/consistency.py). The
[schema 2 envelope](../../src/data/website.py) retains successful `data`,
`config_id` and `observed_at` separately from `attempt_config_id`,
`attempted_at` and `failed`. Compare both timestamps when diagnosing stale
output.

The [planner](../../src/tasks/website/collect.py) checks each section's source
contract, interval and relevant dates. A failed refresh preserves the last
valid result and its original date. The normal retry wait is one quarter hour
for the same configuration. Scheduled acquisition can retry immediately.
[Dashboard publication](../../src/runtime/reporting/website.py) requires all
six live sections to succeed against the same Chinese observation before
replacing `dashboard.json`. Pageviews and newsletter have separate daily
checks.

Newsletter pages use the saved observations and quarterly and annual
calendars. Annual chart values belong to the observation. Requests do
not consult the historical first-appearance provider, the current
Article List or a rendered image cache. The former `data/webservice/newsletter-charts/` directory
contains derived files only. Keep authorized cleanup separate from
drafts and the dated JSON observations in `data/parsed/`.

Refresh project alerts on the next collection after retiring topic
reviews. Discard their rows from fallback data before reusing earlier
cases. The discussion collector still reads the project talk page.

The updated project alert key also enables the current In the news
candidate board. Include that title in the Chinese project capture and
read its public revision separately from other boards. If the revision
is missing, restricted, redirected or unsupported, keep the other
alerts and retry the candidate board on the next observation. A
verified empty board has no candidates and no availability warning.
After a visibility change, withhold nominations from that revision
until the dashboard visibility check confirms their source.

Recheck the recognized section when adding featured lists and good
articles to the [Main Page schedule](storage.md#scheduled-main-page-appearances).
Reuse the subject parser for each exact daily revision. An unavailable
schedule retains previously confirmed slots still in range. An observed
empty schedule clears them. The short forecast remains an independent
fallback when the schedule is absent. With a revision restriction,
recheck the dated blurb revisions when preparing the dashboard. Omit
unverified or withdrawn assignments from the visible schedule.

The daily newsletter's shared homepage input includes the news source
title and permanent revision link. Rebuild the previous input contract
on the next scheduled collection. Current and archived drafts already
holding that evidence can show recent deaths when rendered. Reads leave
the retained facts and publication dates untouched.

Newsletter creation counts reuse the Article List's first edit for each
matching page ID and selected revision. Look up uncovered heads in bounded
Replica batches and keep only the creation timestamp. Missing evidence
must never invent a zero or an unassessed page. Drop the old parsed
new-page register dependency from new captures. Existing daily captures
remain immutable.

For new daily drafts, pin the settled revision restriction marker
before collecting the issue. After a restriction, use the dashboard's
revision header checks for the quarter's candidate bulletins. Withhold
all affected bulletin links and appearances if the archive check fails.
A pending withdrawal or marker change before saving stops the refresh
and leaves the previous selection intact for a retry.

On the first news refresh after adding bulletin identities, reread the
news window while retaining verified anniversary rows. Reuse exact
subject parses and the existing article history ledger. The new dashboard
classification needs no further wiki queries during page rendering.

The consistency check keeps every verified bulletin in the shared
appearance ledger. Exclude recent-deaths evidence when reading that
ledger for talk-page checks, including after a failed reread. Recheck
the display window to recover distinct same-day news slots. Include
protected recent-death dates in the talk-page suggestion cache key.
While a saved dashboard or repair sidecar still contains the older
evidence, withhold affected history proposals until the next successful
check. Other pages remain available.

Recheck the [four project lists](../tasks/project-activity.md#check-project-lists)
on the first collection with list proposals. The `current-list-2`
parser checkpoint keeps each ordered row's normalized and original
target, grade, date and subsection as a compact JSON tuple under the
exact list title, revision and source digest. Rejoin current membership,
resolve redirects and check promotion evidence on every pass.
Reuse the existing [finding extension](storage.md#project-list-proposals)
for saved proposals. No new wiki reads occur on the checks page.

The live collector stages article cards in memory until it has checked the
introductions against the selected page, public revision and touched time.
It first requests original Chinese introductions for the saved traffic
ranking, then for other sections and forecasts, one title per list in each
round. That text serves every interface while other variants are pending.
Within each priority, missing variants precede failed attempts, with the
oldest attempts retried first. Retry an empty ranked original from the
next quarter hour, as for a failed request. For other cards, recheck an
empty original once per 24 hours even if every variant was empty. Recheck
other empty variants daily when the same article has verified text.
All retries share the same request, time and throttle limits.
A deadline stops new requests and keeps completed variants. Each section
switches to the new observation and its verified text in one write.
Interrupted passes can reuse the separate introduction checkpoints. A
failed section write leaves the other sections eligible to save their
new introductions.

For a current content review, including a DYK nomination, use the
original Chinese observation time to distinguish an unfinished request
from a verified empty introduction. A public article with no successful
original read waits for the next pass. Reuse verified text for the same
page, revision and touched time. A missing, redirected or restricted
subject has no eligible introduction to fetch. Keep the review facts for
activity, closure history and discussion matching in every case. Recheck
reviews once on upgrade to record which cards are still waiting.

The hourly Pageviews collector owns the private candidate ranking and
its traffic date, success and attempt timestamps. Updates to introductions
alone preserve these fields. The live collector fills gaps between hourly
runs using its own introduction cache. It reads the hourly cache without
writing to the hourly collector's files.
The [monthly and annual matches](storage.md#dashboard-traffic) share
that candidate and its successful observation. Cache successful annual
Topviews datasets separately from Analytics API dates in the site list
cache. Missing periods are never cached as empty matches. A new traffic
configuration invalidates the candidate for the next eligible download.
On upgrade, recheck a populated daily-only ranking at the next hourly
run. Respect the normal daily cutoff and retain the original candidate
if the download fails. Midnight alone does not invalidate an eligible
empty daily ranking or one already checked for calendar comparisons.
At publication derive the creation month again from the visible article
head. Withhold it together with unverified introductions.

At publication, match all ranked titles against both caches and the
current Chinese observation, even when an hourly update is in flight.
Each public article requires a verified, nonempty original introduction.
If any is pending, check the last published ranking in the same way and
keep its original traffic observation only if it still qualifies. Without
a complete ranking, publish other sections independently and leave
Pageviews unavailable. A measured empty list is complete. A changed
article cannot inherit its earlier introduction. Continue to withhold
text for restricted or transferred heads. The next live pass can finish
the private candidate without another traffic download. Assembly of a
saved dashboard performs no source requests.

After a revision restriction, the
[page worker](../../src/data/caching/dashboard_visibility.py) checks
Chinese dashboard evidence against the selected project capture and
available revision headers. It can infer a head for a live section when
its successful observation matches the dashboard and project times.
Verified observations remain usable if the archive has no record.

For hidden or transferred article heads, withhold introductions in every
script and keep article links, traffic and dates. Daily rankings and
retained review results can predate the capture, so older introductions
must match the same public head, touched time and saved script text.
For each ranked article and script, select the latest verified text
from either cache. Withdraw affected discussions, reviews
and maintenance alerts including closed cases. Also withhold a news
appearance when its recorded bulletin revision is restricted or the
visibility check cannot finish. Check tag attribution
separately from article text. Repair proposals retain their own
ownership checks.

The worker atomically replaces one checksummed projection in
`cache/zhwiki-dashboard-visibility.json` (at most 1 MiB). It stores row
decisions without source text, bound to the selected dashboard, revision
archive configuration and restriction epoch. Dynamic reads apply the
same decisions without opening the archive. Until the first restriction,
the saved dashboard needs no projection. After a restriction an absent,
damaged or stale projection withholds sensitive rows and introductions
until the worker can verify them. A failed project or archive read
prepares that same limited display. The next preparation retries. Workers
read only referenced revision metadata in batches of at most 256.
No read updates saved observations.

The [discussion collector](../../src/tasks/zhwiki/discussions.py) retains
the opening's rendered text up to 2,048 characters and converted labels
privately with the source, kind and checked revision. A changed revision
or conversion contract requires a fresh parse. The rendered-comment
contract includes external-link numbering. Rebuild older parses and
their language variants on the next reviews collection even if the talk
revision is unchanged. The collector batches up to 50
distinct headings and opening texts per language request, with up to
28 requests per pass. A malformed response splits that batch in half
within the same budget. A failing topic then gets separate requests so
that other topics can finish. Only active topics need conversions.
Successful languages survive a deadline or a parser outage. Missing
languages retry on a later collection and readers can use a plain `zh`
fallback in the meantime. An unverified revision cannot supply an opening
or a converted label. The separate Taiwan game label pass skips discussion
headings that already have display labels.

| Location | When the result can be reused |
| --- | --- |
| `data/parsed/article-extracts/`, `pageview-extracts/` | [Introductions](../../src/data/caching/extracts.py) match visible title, script variant, page ID, revision and touched time. Keep up to 10,000 rows used within 30 days. Retry unsuccessful variants in a later quarter subject to throttling. Checkpoint every ten attempts within a 120-request, 60-second budget. |
| `data/parsed/review-sources-anchors/`, `discussion-sources-30d-v4/`, `review-comment-links/` | [Review parses](../../src/tasks/zhwiki/review_cache.py) match source, kind and verified head. Rebuild older parses when the closure rules change. On reuse, nomination checks retain the board's explicit workflow and reclassify other entries using current talk banners and grades. Reply anchors match the exact revision, including confirmed empty lookups. Partial passes checkpoint successes. Complete passes prune inactive keys. |
| `data/parsed/project-alerts.parquet` | [Alert facts](../../src/data/alert_metadata.py) bind wiki, page, revision, parser and source. Deletion facts include the relist flag for each section. Mutable dependencies rotate in staggered six-hour windows and expire on a restriction change. |
| `data/parsed/game-title-conversions.parquet` | [Taiwan game labels](../../src/tasks/zhwiki/game_titles.py) carry dependency revisions. A fully covered quarter skips another lookup. Recheck dependencies around conversion batches and retain previous labels on failure. |
| `data/parsed/zhwiki-homepage-subjects.parquet`, `cache/today-in-history/` | [Homepage parses](../../src/data/homepage_metadata.py) check the selected source, revision and input digest. [Anniversary rows](../../src/tasks/articles/history_archive.py) retain completed dates, redirects, target revisions and separately timed subject observations. |
| `cache/zhwiki-article-density.json`, `cache/article-assessment-backfill.parquet` | [Density samples](../../src/data/caching/quality_density.py) match algorithm and weighted histogram inputs. The [backfill index](../../src/data/articles/assessment_history.py) tracks article and talk IDs, head, parser checks and visibility version. |

## Article List query index

The [query worker](../../src/runtime/fetch/article_query.py) selects both
project bases for one quarter. Its
[partition builder](../../src/tasks/articles/article_query.py)
combines current membership and assessment fields with a rolling sample
of relationships. This is why a title can appear immediately while a link
condition on the same title stays unknown.

- Each [Replica branch](../../src/shared/sources/quarry/article_query.py)
  uses a per-kind limit plus a sentinel row for truncation. The next
  sample can include up to 192 source IDs per wiki, reserving up to 48
  for categories. Smaller retries take priority over the usual blend
  of changed, unchecked and older rows.
- The [index](../../src/data/articles/query_index.py) stores per-site
  Parquet partitions under `data/parsed/article-query/<generation>/`.
  The plan carries subject or talk revision, assessment revision, touched
  time, checked time, key, change flag and retry size. Coverage rows
  describe the observed relationship kind and depth. Complete keys
  identify fully covered category and template inputs. Link, template,
  backlink and title lookups use 32 buckets by normalized title key.
- A schema 2 `current.json` switches both directories together after
  complete validation. Each wiki's observation must advance. A prior
  generation can remain selectable while its non-category plan IDs are
  still represented. Expired IDs require a new selection. A failed build
  leaves the existing selection available.

Check [refresh tests](../../tests/unit/test_query_refresh.py) and
[search examples](../webservice/quality-analysis.md#add-an-advanced-condition)
when investigating unknown results.

## Shared HTTP responses

The [quality history directories](storage.md#quality-history-projections)
remain readable at schemas 2 and 3 with annual samples only. The next
preparation rebuilds either older schema or a changed archive from the saved
talk observations. It rechecks the archive identity before publication.
An interrupted rebuild leaves the previous directory in place. HTTP requests
read the selected directory without reopening the archive.

The [badge report](../../src/data/articles/badges.py) is optional during page
preparation. A missing, incompatible or damaged selection produces the
localized unavailable notice on `/badges/`. Other pages refresh independently.
Readers leave the saved files intact. A verified schema 2 observation replaces
the notice at the next successful preparation. Report selection stays valid
when cleanup encounters an unreadable artifact in an older generation.
The writer logs the failure and leaves the unreadable artifact for repair.

The [Chinese Article List presets](../../src/webservice/quality_pages.py)
use a separate [schema 4 bundle](../../src/data/articles/quality_pages.py)
at `data/webservice/quality-page-{locale}-{cohort}-current.json`. Each
of the three interface languages has an `all` and a `0` preset. The
source identity combines quality data, the assessment comparison and
the build. A restriction invalidates the bundle. It can retain previous
hashed resources for in-flight requests while visibility is unchanged
and the document fits within 32 MiB. Account-based URLs resolve only
against the current resources.

The private Chinese directory has a 32 MiB decoded limit. Store article
metadata, including editor memberships and contribution days, separately
in the same atomic bundle. Group pages by page ID modulo eight. The
directory's `metadata_shards` array records the SHA-256 resource name
for each bucket, with null for empty buckets. Each `metadata-*.json`
resource holds up to 8 MiB decoded. The directory digest covers all
eight references. An unchanged bucket can serve both generations.
There is no public metadata resource route.

Validate the complete set of references before replacing the selected
bundle. Reassemble one directory from the same pinned bundle. Check
each reference, digest, size and page's bucket before admitting the
private snapshot to the query cache. Reject incomplete or inconsistent sets.
Existing inline directories stay readable during turnover. A visibility
change retires both the directory and all its metadata.

The Chinese article metadata includes the latest public editor when
the same project observation confirms the article head. The existing
report digest and visibility epoch protect this field. In the English
directory the membership selector and restriction identity cover the
head edit. Sorting by actor or edit time requires no history read.

The Chinese assessment parser retains a verified blank banner as its
own history state. When preparing article details, join that state to
the validated daily ProjectBase captures for the same subject and talk
IDs. Include the current observation when it confirms the same talk
head. In the projected series, points mark the first observation and
changes in grade during a blank span. Periods without evidence stay
unknown. The result uses the ordinary prepared-report digest and
restriction epoch.

The prepared Chinese directory retains each contributor's default
profile order, exact weighted article scores and project totals.
Opening the profile reads the saved first page. Later page sizes and
explicit sorts use the same retained measurements.

Prepare Chinese article chart facts with the saved quality report. The
article metadata shards carry these facts to the browser's initial and
paged rows and to the standalone detail response. A reader with an
older report can still see its saved measurements and annual counts.
Opening a dialog does not need a second history request. The standalone
assessment-history JSON endpoint remains available to existing callers.

The [archive prose pass](../administration.md#remeasure-archived-prose)
reuses successful measurements with the active parser's exact keys.
Changing the parser makes older measurements ineligible for this
pass. It leaves raw source sizes and the revision archive intact.
Resume from the [historical checkpoint](storage.md#historical-prose-checkpoints)
after committing each bounded prefix of the catalogue.

Prose measurements use one parsing contract per wiki for article and
list forms. An assessment change leaves the exact revision's measure
eligible for reuse. An extraction change makes old counts ineligible
for current collection. The next complete cohort checkpoint applies
the new contract. Sampled timeline and English directory results use
versioned paths. Their legacy list flag remains in the row format and
new rows use a constant value. Attribution scores follow the same prose
version. Existing revision bodies, byte sizes, edit counts and dates
remain reusable independently of the parser.
Article Statistics coverage receipts pin the same measurement contract
before accepting a completed cohort.

Chinese contributor edit counts reuse the saved article metadata under
the same directory digest and visibility epoch. Sum recorded counts
across the selected heads. Read earlier metadata without a count map
as unknown. Directory requests use the prepared counts without opening
revision histories.

Both directories bind contribution days to the same article metadata
as the selected revision. The Chinese resource digest covers that
metadata. The English catalog follows the saved attribution file
identity. Apply the dates to the selected articles without changing
the cached directory. Browser page and prefetch keys include both
applied bounds, the article selection and the requested page controls.
Undated requests reuse existing totals. No directory request starts a
replay or reads revision bodies.

[Prepared views](../../src/data/caching/http_views.py) publish
`cache/http-views/current.json` after writing SHA-256-named gzip files. A
writer lease protects selection. The writer rechecks input identities, project
observation times and the restriction epoch, rejects older cycles and reuses
verified documents with unchanged build and input. Limits are 32 MiB decoded
and 8 MiB compressed per document, 128 MiB compressed per generation and 128
KiB per manifest.

When a restriction retires the selected generation from this build, a
worker can refresh it within the current UTC cycle. Only a selector for
this or an earlier cycle is eligible. The worker must finish pending
[withdrawals](storage.md#revision-invalidation) for both wikis before
preparing the local inputs. Publication checks the same restriction
identity and empty queues before rendering and again before selection.
A change during the build keeps the restricted generation unavailable
until a new attempt can complete. Documents from a different restriction
identity cannot be reused.

[Request selection](../../src/webservice/prepared_pages.py) matches path,
locale, representation and cohort. Readers verify the build, manifest and body
digest. A corrupt selector or body can fall back to `previous.json`. A missing
key is a miss. Dynamic requests for protected pages check the selected
restriction identity independently of the requested key and build. A cold
start has no selector to invalidate. An epoch mismatch returns HTTP 503
with `Retry-After: 30`. The
[repair owner list](../../src/data/caching/repair_metadata.py) in
`cache/zhwiki-repair-owners.json` ties confirmed talk revision owners to the
mirror configuration and epoch. A missing or invalid list with the mirror
configured withholds excerpts.

Within one process, [custom page renders](../../src/webservice/page_cache.py)
cache successful responses for up to 60 seconds under the request controls and
saved input identities (32 entries, 8 MiB).
[Assets](../../src/webservice/asset_cache.py) follow file and dependency
identities and share a weak validator across encodings (64 entries, 16 MiB).
Neither cache writes runtime files.

## Diagnose a miss before clearing anything

[ParquetCache](../../src/shared/support/cache.py) validates the `aranami.cache`
schema 1 contract, logical column order and types, row count and encoded and
decoded sizes. Change the contract when parsing semantics change. `read`
returns a typed empty frame on a miss or corruption. `read_required` propagates
errors. Optional decoded reuse tracks the open file's identity and reader
contract, with a shared limit of 16 tables and 64 MiB.

An exact `.parquet` destination is atomically replaced. A directory selects the
latest UTC `YYYYMMDDTHHMMSS.parquet` and retires older generations after
success. Where `cache_key` is used, the name is a family followed by the
SHA-256 of the ordered identities encoded as compact UTF-8 JSON.
[Parquet children](storage.md#physical-parquet-tables) belong to their parent.

The [monitor](../../src/runtime/scheduling/monitor.py) refuses clearing while
it is running. Its clear operation removes the working directory's entire
`cache/` tree, including staging, fetched inputs and prepared views. It leaves
`data/`, `state/`, logs and `dry-run/` in place. Coordinate with writers and
obtain explicit maintainer authorization before live changes. Use the
[refresh workflow](../refresh.md) to rebuild the affected layer.

Offline examples cover
[cache validation](../../tests/unit/test_parquet_cache.py),
[source visibility](../../tests/unit/test_source_revision_cache.py),
[Pageviews gaps](../../tests/unit/test_pageviews_cache.py),
[section failures](../../tests/toolforge/test_section_cache.py) and
[prepared responses](../../tests/toolforge/test_prepared_pages.py).

## English newsletter translations

Keep one validated translation archive per web process, keyed by its
regular file identity. An atomic replacement invalidates the cached
selection. Missing or invalid inputs cannot serve an older copy.
The web service renders the requested language and issue on demand.
