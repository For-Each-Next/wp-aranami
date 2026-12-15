# Architecture

Aranami runs four continuous services against one private runtime
directory. The update hub owns collection and scheduled publication.
Maintenance audits saved results and advances expensive history work.
A Node server handles public assets and forwards dynamic requests to
the FastAPI application. Both web processes can serve readers while
collectors are offline.

## Where a change belongs

[Import tests](../tests/unit/deployment/test_source_deployment.py)
enforce these directions, including lazy imports. Each package may
also import its own modules.

| Package | Other product packages it can import | Responsibility |
| --- | --- | --- |
| [shared](../src/shared/) | None | Configuration, identity, typed source contracts, external adapters, common I/O and clocks |
| [data](../src/data/) | shared, excluding source adapters | Validate, store, select and invalidate evidence, projections and operational state |
| [tasks](../src/tasks/) | shared, data | Interpret wiki sources, align histories and calculate domain results |
| [updater](../src/updater/) | shared, data | Render prepared wikitext and perform guarded publication through the publisher |
| [webservice](../src/webservice/) | shared, data, updater | Read saved results and render pages, fragments, downloads, API responses and status |
| [runtime](../src/runtime/) | All five | Coordinate workers, capture source provenance, enforce budgets and record outcomes |

The [browser sources](../frontend/) and [build script](../scripts/build_web.mjs)
produce the deployed JavaScript, CSS and repair userscript.
[Toolforge scripts](../scripts/toolforge/) own setup and activation.
The selected code, its Python environment and mutable runtime storage
have separate lifetimes.

## From a query to a reader

1. [Project capture](../src/runtime/fetch/project_data.py) asks for the
   Chinese 电子游戏 and English Video games projects. Each wiki's
   [Replica statement](../src/shared/sources/quarry/project_base.py)
   returns membership, subject and talk heads, categories, aliases,
   requested pages and sampled relationships. It can also include
   account activity. Chinese project branches cover templates and
   project intersections. The daily Chinese capture adds new-page
   candidates and incoming history redirects. A shard heartbeat in the
   same statement checks that replication has reached midnight UTC.
2. [ProjectBase](../src/shared/project_base.py) defines eleven typed
   tables. A [disk selector](../src/data/project_base.py) points to
   verified Parquet files and their actual SQL completion time. The first
   complete observation for each UTC day feeds its [daily snapshot](../src/data/project_data.py).
   The latest observation supplies current lists. Each wiki keeps its own
   time. [Project links](../src/tasks/articles/project_links.py) use
   Wikidata sitelinks to join the two memberships and queue external
   titles for a subsequent capture.
3. A [project cycle](../src/runtime/fetch/project_observations.py)
   chooses the appropriate membership once per consumer pass, records
   snapshot and page revision references, and scopes revision text and
   top-list reads. Extra evidence can require additional SQL or HTTP
   calls. A first project query cannot establish historical text,
   traffic or every external page.
4. [Article processing](../src/runtime/services/workloads.py) reconciles
   changed heads and rotates through saved histories. The directory,
   charts, attribution and advanced filters use saved projections and
   indexes. The optional [private revision archive](data/project-revision-mirror.md)
   progresses in the background. Missing history can leave individual
   measurements pending or unavailable.
5. [Dashboard collection](../src/tasks/website/collect.py) retains
   section results. [Website publication](../src/runtime/reporting/website.py)
   checks a common observation time for the live sections. It commits
   the dashboard with related repair evidence. Daily traffic and
   newsletter facts carry independent dates.
6. [Prepared pages](../src/webservice/prepared_pages.py) cover common
   requests in each supported locale. For other queries the web service
   reads bounded saved data. [Live status](../src/webservice/live.py)
   reports recorded progress. Neither route starts a worker, performs
   a wiki edit or runs a Replica query.

## From a proposal to a wiki edit

The hub captures the destination baseline and source inputs in a
[cycle-specific bundle](../src/data/runtime/report_inputs.py). An
analysis worker restores the typed payload and provenance. A renderer
creates wikitext. [JobContext](../src/runtime/reporting/context.py)
attributes the summary and coordinates retention and verification.
[The publisher](../src/updater/publisher.py) compares the current page
with the proposal and baseline, guards any save and confirms a revision.
The runtime records the outcome against the destination.

PexBot refreshes use a delegated request for eligible subscriptions.
Newsletter drafts remain available for editorial review. The optional
repair userscript opens the native editor's diff. These workflows have
different completion rules in [project activity](tasks/project-activity.md),
[newsletter production](tasks/newsletter.md) and [checks](webservice/maintenance.md).

## Identity and visibility

Keep wiki, page ID, branch and revision ID together. Titles can move,
different wikis reuse IDs and an editor's visibility can change without
a new head. A confirmed restriction can withdraw dependent evidence
and change the [restriction marker](../src/data/revision_invalidations.py).
Consumers recheck this marker before using saved inputs or prepared
documents. History sweeps are incremental, so the time a change is
observed can differ from the time it occurred.

See [refresh](refresh.md) for scheduling, [storage](data/storage.md)
for durable contracts and [caching](data/caching.md) for reuse and
expiration.

## Index revision evidence by UTC day

Start with the [project revision catalog](data/project-revision-mirror.md)
for both editions and both article and talk histories. One edit keeps
its exact timestamp and ID. A calendar day is a range of those keys.
Resolve a particular revision by wiki and ID, follow one page in edit
order, or seek across pages by wiki, UTC time and revision ID. Read
headers without loading source bytes. Load and verify only the independent
compressed frames containing the requested slots when text is needed.

| Reader | Day used for lookup | What must remain distinct |
| --- | --- | --- |
| Edit activity | UTC day of the revision | Each edit on a page, including edits in the same second |
| Surviving contributions | UTC day of the edit that introduced the surviving tokens | Current head, scoring rules, editor and page |
| Recognition history | Confirmed event or listing day | Talk evidence, event type and grade |
| Daily project reports | Completed day represented by a snapshot | Actual capture time and membership on that boundary |
| Traffic | Day measured by the source | Missing days and measured zeros |

Use canonical inclusive ISO dates at the reader boundary. Search sorted
daily observations directly. Where a bound is open, keep that side of
the index unrestricted. Derive longer periods from the evidence for the
requested measure. Rebuild missing daily facts from verified revisions
or leave them unknown. Never spread an annual total over its days.
Every projection follows the visibility and invalidation rules of its
sources. A day index alone cannot establish complete revision coverage.
