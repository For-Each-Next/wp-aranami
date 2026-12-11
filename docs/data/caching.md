# Disposable caches

Caches let collectors reuse downloads and parsed observations. A missing cache
is rebuilt on demand. Stop active writers before clearing `cache/`. Preserve
saved observations in `data/`, reports, checkpoints, credentials and recovery
copies. The saved-data guide defines their retention contracts. [Saved data](storage.md)

## Define an owner contract

Declare a `shared.support.cache.ParquetCache` with an ordered schema, an
extraction contract, a row limit and limits on compressed and decoded size.
`aranami.cache` records the owner contract in the file, for example
`{"schema":1,"contract":"article-extracts:2"}`. Use a new contract when source
semantics change. Keep compatible files across application releases and rebuild
incompatible ones on demand. The common storage envelope also records the
actual write time and stored schema. [Storage envelope](storage.md#storage-envelope)

Use typed Parquet columns for background tables and JSON for frontend-ready
documents. Put schema revisions in metadata and use descriptive names for
source identities. For arbitrary source titles, `cache_key` combines an ASCII
family with the full SHA-256 digest of ordered identities. Report membership,
for example, uses `cache/report-membership/<digest>/20261110T143025.parquet`.
Keep exact source names in the rows or metadata. Pageviews uses a normalized
hostname and template aliases use URL-encoded identities.

## Read, replace and recover

- Pass a generation directory, an exact `.parquet` path or `None` to `read`.
  Directory reads select the newest UTC timestamped filename. Missing, unsafe,
  incompatible or damaged files yield an empty frame with the declared schema.
  `None` gives the same typed miss for a caller running without disk storage.
- Use `read_required` with an exact file when the input is required. It returns
  a validated table or raises a filesystem or validation error.
- Both readers take metadata and rows from the same open file. Readers
  validate stored types and return the declared logical schema. Owners check
  semantic invariants such as unique observations, freshness and whether a
  zero-row frame represents confirmed emptiness. Size limits bound acceptance
  of a file and its decoded rows.
- `write` validates the table and stages a complete replacement on the same
  filesystem. Directory writes use `YYYYMMDDTHHMMSS.parquet` filenames and
  retire older generations after a successful replacement. Writes within one
  second replace the same file atomically. A failed replacement leaves the
  previous generation selected.
- When observation is enabled, the writer reports one start with the previous
  generation when available and one completion after installation. Activity
  links identify the file used at the time. A retired generation is
  unavailable in the viewer. Use the saved-data stores for retained evidence.

## Reuse source observations

| Owner | Reuse requirement |
|---|---|
| Hourly project/category observations | Exact completed UTC hour, complete page lists, replica revisions and category coverage |
| DYK/quality dates | Exact talk revision and alias/parser contract |
| Review sources | Fresh revision check and matching parsed-source contract |
| Raw revision text | Verified content hash plus fresh SQL ownership and visibility or fresh API metadata |
| Article introductions | Title/script identity, freshness and retry interval |
| Taiwan game titles | Exact `NoteTA` game-group and transcluded dependency revisions, checked hourly |
| Article authorship attempts | Unresolved listing identity and most recent attempt time |
| Report membership | Destination identity and exact published revision |
| Pageviews | Fresh full-window observations for detailed reports |

Hourly membership and category inputs live under `data/raw/`. Their filenames
identify the completed UTC hour, so the wpvg file written at 01:00 is
`2026111400.parquet` on November 14. Each input retains two periods. Daily
Chinese project observations remain under `data/archive/`. Validated hourly and
daily tables can be shared in process memory across consumers. Category
coverage distinguishes complete project-page links from additional site-wide
assessment-list matches. An uncovered page has unknown category membership.

Source passes reuse validated site-wide top lists for one hour. Retry missing
or failed observations. Detailed Pageviews report batches stage fresh
full-window observations, so corrected counts for older dates reach rankings.
The stored observations remain available to saved-data readers. Coverage
markers describe where a request looked for data. Use actual dated rows for
observations, with explicit zeroes preserved. Preview passes use isolated
storage.

Template alias observations are valid for up to 24 hours. The source adapter
reads canonical and redirect metadata from Wiki Replicas. Alias expiry follows
the observation time because redirects can change independently of the template
revision. Expired aliases become unavailable if refresh fails. A failed cache
write can still return a complete fresh alias set.

Shared passes keep bounded raw text per wiki under `cache/revision-contents/`,
and previews use `dry-run/cache/`. Revision reuse requires ownership,
visibility and a matching text hash. Fall back to a fresh API read when
replica metadata is unavailable, and treat hidden revisions as unavailable.
The raw text remains usable across parser versions after those checks.
Full revision evidence lives in the sharded `data/revisions/` store.

Discussion activity and review revisions use batched SQL metadata. Review
comment anchors retain exact-revision results, including confirmed empty
discussions, under `review-comment-links`. Retry failed source reads as
unavailable. Direct canonical titles use SQL and titles needing conversion or
redirect resolution use MediaWiki. Destination checks and saves use fresh
Pywikibot reads to protect concurrent edits.

## Website labels and collection retries

The website collector refreshes Taiwan display labels after its ordinary
reports. It applies Chinese Wikipedia's `Games` and `Games-zh` conversion
groups through `NoteTA` with `variant=zh-tw`. The file
`data/parsed/game-title-conversions.parquet` retains labels and exact
transcluded dependency revisions. Reuse covered titles when those revisions
match. Check origin revisions before and after each bounded parse to reject
mixed-source results. A failed refresh retains verified labels. For uncovered
titles, HTTP falls back to local script conversion. Page identity, canonical
title, source URL and anchor continue to come from the original observation.
[Games module](https://zh.wikipedia.org/wiki/Module:CGroup/Games) and
[Games-zh module](https://zh.wikipedia.org/wiki/Module:CGroup/Games-zh)

Hourly attribution records retry times in `cache/article-authorship-attempts/`.
Each pass tries unattempted listings first, followed by the least recently
attempted failures. Each attempt saves its time before progress callbacks.
Throttling ends the pass. Clearing the retry cache resets its ordering, while
durable authorship observations stay available in the saved-data store.

## Rendered pages

The web service reuses complete documents by route, visible controls, locale
and representation. The local cache retains up to 32 documents and 8 MiB
for 60 seconds from installation. Saved input generations and UTC calendar
boundaries can invalidate a document earlier. Native documents read the Web
service observation at delivery. The reader reuses validated status generations,
selects the newest eligible Web lifecycle record, and derives its current
freshness. A heartbeat can update the footer without rebuilding page content
or reading operational schedules and dataset progress.

On a miss, one renderer can serve concurrent requests for the same
representation and input generation. Each process tracks up to 16 renders,
with a five-second deadline for joined requests. Requests that reach either
limit can render directly. Joined requests receive the same result or error.
An error, expired render, unsafe input generation, or detected change during
rendering leaves the cache unmodified.

The prepared Article List can also reuse authenticated Redis entries. Each
allowlisted representation uses a slot for its saved generation, so a slow
writer for an older generation cannot replace the current document. Redis
retains entries for at most 45 seconds and keeps its existing compressed and
decoded size limits. The web service renders from local saved inputs when
Redis is unavailable. Newsletter issue visibility uses current retained
publication metadata and the UTC date. HTTP responses keep their
`no-store` policy. [Shared page cache](../administration.md#enable-the-shared-page-cache)
