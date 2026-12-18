# Refresh and recovery

All schedules use UTC. A **cycle** names the quarter hour the worker
is processing. An **observation** records when the source query actually
completed. Each published result can also have a separate reporting
date, calculation time and destination revision. Compare like clocks
when deciding whether data is late.

## What runs when

| Window | Work admitted by the service |
| --- | --- |
| Startup | The hub checks refresh and Pageviews immediately. It rounds the actual time down to a quarter hour and reuses confirmed work. |
| Every hour at 00, 15, 30 and 45 minutes | Capture both projects, refresh website and article evidence, recognition history, badges, query indexes and prepared views. Check DYK and the assessment lists. |
| Midnight and later hourly checks | Use the first successful daily project capture. Check the assessment log, English comparisons, PexBot and newsletter until each daily result is confirmed. |
| Each hour at minute 0 | Check eligible new-page dates and website traffic. The separate Pageviews report has a daily boundary at 19:00 and hourly retries. |
| 11:00 and 23:00 | Advance the talk history sweep and establish a new sweep target for each configured private revision archive. Unfinished work resumes in later slices. |
| Hourly at minute 38 | Maintenance audits coverage, also checking on startup during minutes 38 through 57. |
| Seconds 7, 22, 37 and 52 | The hub checks locally for a retired HTTP generation. Only an eligible visibility change can start recovery. |
| Minutes 2–37 and 39–57 | Maintenance probes for free backfill capacity and yields to page recovery. It skips quarter boundaries and occupied slots. |

The [hub clock](../src/runtime/services/hub.py) coalesces missed
triggers, allows one foreground instance per callback and accepts up to
300 seconds of trigger delay. A late start has only the time remaining in its
cycle. The [job definitions](../src/shared/toolforge/jobs.py) describe
four continuous services. Times shown for their internal workloads are
eligibility estimates.

Reserve **23:59 through 00:01:59** for midnight collection. Schedule
deployments, cleanup and job changes outside this window, including
enough time to finish any transition.

## How a quarter runs

1. The [coordinator](../src/runtime/services/refresh.py) acquires the
   refresh lease, checks the active and grouped flags, reads audit
   requests and reconciles interrupted runs. It records the cycle as
   running.
2. The project worker validates a current base and the daily snapshot for
   each wiki. A failed wiki blocks consumers. A retry can reuse the
   successful wiki's selection. Wikidata cross-project links have an
   independent retry on the next refresh. The query index can fall back
   to shared item IDs.
3. Two worker slots serve eligible children, including the separate
   Pageviews pass. Wiki publication is serialized. Workers acquire named
   leases, and article collection and projection also share the
   statistics writer lease with maintenance.
4. The [workload plan](../src/runtime/services/workloads.py) separates
   obtaining evidence from projecting saved results. Each successful
   child earns a receipt. Independent work can finish while another
   branch waits or fails.

| Output | Prerequisites |
| --- | --- |
| Article statistics output | Article data. Wait for the newsletter history attempt to finish. A failed history attempt still allows projection of saved evidence. |
| Article List query indexes | Article statistics output, with both project bases for this cycle |
| Website dashboard | Website fetch with successful reviews, project alerts, consistency, recognized content, DYK and news/history at the same Chinese project observation |
| Prepared pages | Website dashboard and query indexes. Confirm withdrawals and the visibility of the saved article projections before selecting the HTTP generation. |
| DYK report and assessment lists | Prepared pages, then a fresh fetch for each report using the current Chinese project observation |
| Daily newsletter | Successful newsletter history, then the daily source fetch and draft archive. Chart rendering runs on the wiki. |
| Other scheduled wiki reports | Each report's own input bundle. Pageviews waits for the current project capture and daily snapshot outside worker slots. |

The newsletter source identity includes the creation-date cohort and the
annual DYK series. Their introduction invalidates previous successful
fetches for active drafts, including a fetch earlier on the same UTC
day. Preserve the original dated archive when refreshing a current draft.

The Chinese project capture requests both daily Main Page assignments
for today and the next 28 UTC dates. The recognized content check reads
the public heads for these [dated sources](tasks/project-activity.md)
in one batch. The two-day newsletter forecast retains its own bounds.

A slow daily traffic or badge source can finish after the dashboard.
The website fetch checks introductions for the saved ranking within
the same bounded pass as the live sections. Before changing the update
time the publisher matches the selected ranking to the saved introductions
for this cycle's public article heads. It can use either collector's
verified text without waiting for another daily download. Keep a new
ranking private until every public article has its original introduction.
While waiting, recheck the previously published ranking against the
current heads. Keep its date, traffic source and successful observation
together if it still qualifies. Otherwise leave the ranking unavailable
and publish the other sections. Retry missing text on the next live pass.
Confirmed restrictions and redirects allow metrics only.
On a nonempty daily download the traffic worker also requests the
previous calendar month and year, relative to the UTC collection date
even when the daily list falls back to an earlier day. Use one
[site list per period](development.md#pageviews-reference-cases).
Unavailable comparison periods do not delay the daily result. Recheck
them on the next traffic download. The quarter-hour dashboard pass
uses only saved traffic and revision timelines.
Badges join fresh assessments to the available Wikidata coverage and can
defer a new external title until a later base query. A successful worker
can therefore leave a prior observation selected.

The badge worker gives Wikidata a 90-second slice and reserves 30 seconds
before the worker deadline for checkpointing. Each sequential source read
has a wall-clock limit of 60 seconds or the remaining slice, whichever
is shorter. When time runs out or the source defers a request, the worker
saves completed classes and complete batches of up to 50 items. Later
quarters that day resume at the first unfinished request. A new UTC day
restarts class discovery and reuses responses with matching item and
revision IDs. The saved `Retry-After` deadline survives midnight. Class
identifiers, timings and item counts in the worker log identify slow reads.

For Chinese discussions, the [source reader](../src/shared/sources/discussions.py)
matches signature-free DiscussionTools comments to the selected public talk
revision. It recovers Ping names and visible text from Parsoid's
[language conversion blocks](https://www.mediawiki.org/wiki/Parsoid/MediaWiki_DOM_spec/Language_conversion_blocks).
The collector submits up to 50 titles or opening texts of at most 4,096
characters each to [MediaWiki's read-only parser](https://www.mediawiki.org/wiki/API:Parsing_wikitext)
per requested variant (`zh`, `zh-cn`, `zh-tw`, `zh-hk`, `zh-mo`, `zh-sg`,
`zh-my`). Only local text choices can affect the output. The reader
escapes template calls, links and HTML. It returns plain text in request
order and rejects incomplete, duplicate, nested or empty results and
responses over 8 MiB. A failed conversion leaves that batch unverified.

## Boundaries and budgets

The first complete capture on day D supplies the completed day D−1.
A delayed capture keeps its actual time. For example, a first successful
capture at 00:17 records that observation even if the cycle is 00:15.
The daily membership stays fixed through later quarters. A dated
consumer requires its saved boundary. The runtime cannot recreate
missing past membership from today's rows.

[Cycle deadlines](../src/shared/toolforge/state.py) leave five seconds
before the next quarter and an extra minute before midnight. At 13:00,
the normal deadline is 13:14:55. At 23:45 it is 23:58:55. Article
acquisition ends five minutes earlier to leave time for projection,
and the collector reserves another five seconds for checkpointing.
When a history sweep is due, it reserves 55 seconds from the current
article pass. The independent Pageviews workers have their own daily
readiness gate and can span a quarter.

The [article pass](../src/runtime/services/workloads.py) bounds current
talk work at 70 seconds, English directory and history work at 60 seconds
when a sweep is due or 90 otherwise, and Chinese metadata at 100 seconds,
all subject to the remaining window. Changed heads and a rotating slice
of stable histories share [reconciliation](../src/runtime/fetch/history_reconciliation.py).
A cursor records progress. Oversized histories, unconfirmed dates and
missing text can remain unresolved.

## Reading the receipts

Inspect the following files under `state/toolforge-jobs/` in the
authorized runtime. A checkpoint belongs to the exact UTC cycle stored
inside it. Most use schema 2. DYK and assessment-list confirmations
belong to their quarter; a confirmation cannot satisfy the next quarter.
Daily wiki tasks and tasks marked for hourly retry use a cycle-only
confirmation.

| Evidence | What it establishes |
| --- | --- |
| `fetch-project-refresh.json`, `project-data.json` | A current project capture and the day's snapshot gate |
| `refresh-active.json`, `fetch-status.json` | Foreground work in progress and the latest fetch outcome, cycle and elapsed seconds |
| `data-fetch.json` | Required collection stages outside the individual wiki report fetches completed |
| `report-update.json` | All planned analysis stages completed. Check Pageviews separately. |
| `page-cache.json` | The preparation worker succeeded. Restart checks also validate the installed view selector, build, sources and visibility. |
| `completeness.json`, `article-statistics-coverage.json` | Latest audit and separate backfill counters, observation times and rotation |

A successful fetch can coexist with a failed report update. Check
per-workload receipts and destination outcomes. Within the dispatch
plan a failed non-writing stage gets at most two attempts. A failed
wiki write waits for another pass. On a worker exception the coordinator
invalidates that report's fetch receipt so a retry gets a new baseline.
Failed prerequisites block only dependent stages. Confirmed stages can
survive a same-cycle restart.

On publication, the Chinese Article List records the four overview
counts for each preset if its source clock matches the saved membership
capture for that quarter. Republish within the quarter to update its
counts while retaining the preceding quarter's baseline. Compare only
adjacent published quarters with matching visibility and measurement
rules. A missing quarter or changed rule establishes a new baseline.
The result measures net change in visible coverage over the quarter.

## Maintenance and partial coverage

[Maintenance](../src/runtime/services/maintenance.py) checks daily
boundaries from activation onward, dashboard readability, recent service
receipts and available evidence. The snapshot audit covers the last seven
UTC boundaries, including today, capped by each project's
[retention limit](data/storage.md#find-the-right-project-observation).
This covers seven boundaries for the Chinese archive and two for English
raw lists. A missing boundary stays visible even if an older capture is
still available. Gap dates name the completed day before each boundary.

Only a missing or invalid snapshot at today's boundary requests snapshot
repair. Missing or invalid dashboard data can request website repair.
An unreadable file calls for investigation. The snapshot request expires
at the end of the audited UTC day. The hub records the audit timestamp
when it satisfies a request.

### Restoring pages after a visibility change

The normal article and page output workers first replay up to 32 pending
withdrawals per wiki and require both queues to be clear. The page
worker checks all six Chinese Article List presets against the saved
inputs. When they no longer match, it projects the current statistics
and presets again. This includes both language editions of the quality
history directory. HTTP publication must still match the restriction
epoch established after replay. An incomplete withdrawal, another change
during projection or a failed render leaves the old generation blocked.

The maintenance clock yields to recovery before admitting idle work
and between workers. Revision collection finishes a withdrawal and
checkpoints the batch before yielding. A statistics worker yields on its
next status poll. Once this cycle has published its pages, idle collection
reserves 90 seconds and one 15-second probe interval within the existing
quarter, audit and midnight deadlines. The nested statistics worker
honors its parent's shorter deadline, including shutdown and coverage.
The same-cycle `project-revisions-active.json` receipt prevents early
recovery if an interrupted mirror write also changed visibility. A
successful worker clears the receipt. A failure with unchanged visibility
can retry normally. The next quarter uses its own checks.

The hub checks the active build's selected HTTP generation after a
restriction. With current project, article output, website and query
receipts and a settled foreground pass, it holds the refresh lease,
shared article writer lease and one hub slot for two existing local
workers. A second probe can skip a busy slot. Recovery starts with
at least 90 seconds remaining and leaves 45 seconds for page preparation.
The article output process exits and releases its memory before the page
process starts. The hub passes the post-replay restriction identity
to the page worker. A changed identity or invalid preset stops the pass
before rendering. The recovery page worker never runs article
projection in its own process. Both steps use local evidence and the
quarter's existing directory index. They make no wiki reads or edits.
Only successful installation and validation of the selected pages
confirms the page receipt. Fetch, report and daily confirmations stay
unchanged. A busy lease, interruption, failed worker or insufficient time
defers recovery to another eligible hub probe or the ordinary quarter-hour
refresh. The maintenance container never renders pages.

### Idle collection

Idle work requires a confirmed current project capture and a settled
foreground fetch outcome, either success or failure. The maintenance
service disables backfill probes when the detected memory limit is below
1,280 MiB. A configured [revision archive](data/project-revision-mirror.md)
can receive a 55-second slice when at least 60 seconds remain for
statistics, or the available window once statistics are checked. A saved
prose remeasurement can use more of that idle window. Workers yield
before the next quarter, audit or minute 58.

After an operator [starts the revision migration](administration.md#migrate-the-revision-archive),
the same idle revision worker spends up to four seconds admitting
small frame batches at the start of its existing slice. The shared
article writer lease, per-wiki collection lease, archive transaction
lock, shutdown and visibility guards still apply. One batch can finish
after the admission cutoff. The worker leaves its ten-second checkpoint
margin and the reserved statistics and recovery windows intact.
Migration work is also suspended from 23:52 until 00:02 UTC.
Compaction uses a separate connection pool with two-second database
lock timeouts. A lock conflict defers only the affected wiki.
While both wikis have pending frames, the first wiki alternates by
slice. The worker saves the next turn before attempting either wiki.

Each wiki stops at its original frame ID ceiling. The worker saves
progress after a committed batch. An interrupted pass resumes from
the last checkpoint. A busy or failed migration leaves normal revision
collection eligible. A completed history sweep can still admit an
unfinished migration. Finishing both ceilings ends this work without
altering the history sweep receipts or service definitions.

An operator can [remeasure archived prose](administration.md#remeasure-archived-prose)
with the deployed parser. The existing idle revision worker runs this
pass after frame migration and admits successive batches up to the real
idle deadline. When ordinary article statistics are due, reserve half
the remaining window or at least 60 seconds for them. When an ordinary
revision sweep is due, share the revision window remaining after frame
migration equally between prose remeasurement and the sweep. Once the
sweeps have finished, prose can use the rest of the revision window.
Keep the visibility recovery reservation and the ten-second checkpoint margin.
Suspend this work from 23:52 through 00:01:59 UTC. Alternate the first
wiki across slices, using the shared article writer lease and the
per-wiki revision lease. Stop before another read when the source
selection, restriction identity or worker deadline changes.

The pass scans the two mirror catalogues in revision-ID order through
fixed high-water marks. It uses the archived namespace, exact revision
owner and currently available main-slot wikitext. Edits of articles
that have left the project can still qualify. New source bodies are
acquired by the ordinary sweep. Each committed count is usable by
article statistics and historical charts under the same parser
contract. Reads are bounded to batches of up to 50 bodies or 8 MiB, with
a separate batch for an oversized body. The batch size controls memory
and I/O. The scan advances through each wiki's full pinned range. A
failed batch leaves its unfinished records due while the other wiki
and scheduled work can proceed.

[Article statistics](../src/runtime/backfills/article_statistics.py)
rotate among prose, assessment history and contributor evidence. Compare
the cohort observation with the current Chinese source, then check
measured, attributed, dated, charted, unavailable and unchecked counts.
A checked target can still lack a measurement. The completion flag
requires a nonempty current cohort and zero pending counts across
groups. Maintenance results become visible through later projections.

The Chinese and English directory prose passes continue through new
measurements for the current parser until their allotted time expires,
the visible cohort changes, or higher-priority work requests a pause.
They fetch and commit bounded batches and can begin another batch in
the same pass. A committed prefix survives a pause. Once first attempts
are complete, due retries retain their existing request bounds. Date
and contributor stages retain their own allocations. The English
directory keeps its regular prose slot in the rotation. After the
ordinary stages have run, it uses the remaining pass time for revisions
awaiting their first attempt.

The assessment-history group revisits every current article and list
when the banner parser contract changes. It restarts from the selected
talk head using the usual bounded batches, leases and checkpoints.
Completed histories are replaced one page at a time. Confirmed
automatic grades use captured project observations within blank
banner periods, with time gaps where the grade could not be observed.

The Toolforge article worker checks for cancellation and an expired
deadline at every checkpoint and again after each status poll. It
reuses the poll result for one second after the poll finishes. The
worker yields to queued or running foreground jobs whose last update
falls within the past 90 seconds.

In a [Chinese contributor pass](../src/runtime/backfills/quality_analysis.py),
the worker checks visibility and gives current revision replay the first
half of the available time. The regular article pass handles creator
lookups. Public editor histories get up to a quarter of the remaining
time, capped at 15 seconds. Rating history then gets up to two thirds
of what remains, capped at three eighths of the original slice. The
worker uses the rest to resolve article cutoffs from saved rating proofs.
These stages run sequentially under the same lease. A request already
in progress can overrun its share. If rating history exhausts the window,
the worker still saves the matching cutoff cohort and defers the lookup.
A later pass resumes unfinished work from saved evidence and replay
checkpoints.

The public editor stage retains edit counts and names together through
the exact Chinese article heads. It reuses matching saved revision
histories or reads bounded editor aggregates from the Replica.
Both sources count only revisions with public text and a public editor.
Retained names without counts stay eligible under the same retry ledger
and maintenance coverage check. Hidden and missing heads stay unavailable
until they can be verified. If revision visibility changes during
collection, the next pass acquires fresh editor observations.

Both directories [interleave](../src/tasks/articles/authorship.py) due
revisions that already have full-period credit but lack daily figures
with the ordinary attribution queue. Each queue can use the other's
spare capacity. Alternate which queue starts by UTC quarter hour and
rotate the first undated revision after each pair of quarters. This
lets another page start even if one history needs the entire time
allowance. Continue to skip hidden heads and respect retry delays.
An interrupted replay remains due without a failed attempt.

For operational diagnostics and recovery, use the [runbook](administration.md).
For regression cases see the [service tests](../tests/unit/services/test_toolforge_jobs.py)
and [offline two-wiki pipeline](../tests/integration/test_refresh_pipeline.py).

## Revision body retries

The regular refresh collects current article revisions and talk-page
revisions, including older edits, in one queue per wiki. The historical
sweep updates the talk inventory. A completed sweep can still leave
bodies pending.

Check the warning `deferred unverified revision bodies for retry` for
the wiki and revision IDs. For example, when the text and reported SHA-1
disagree, the collector checks the exact revision through MediaWiki REST.
If it cannot confirm the same page, revision, timestamp and public
wikitext, it leaves that ID pending and retains the verified bodies in
the batch. A later pass retries outstanding IDs.

Only verified public text counts toward body coverage. Treat a deferred
ID as unresolved. MediaWiki reports hidden and missing revisions
explicitly. Conflicting owners and malformed batch responses fail the
collection.
