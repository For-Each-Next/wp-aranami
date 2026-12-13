# Aranami workflows

## Collect data and update reports

The Toolforge hub captures completed UTC days and refreshes current
observations. The maintenance service audits saved coverage and backfills
article evidence between foreground requests. Their entry point is
`runtime.services`. See the [Toolforge schedules](administration.md#register-toolforge-services)
and [report contracts](architecture.md#report-contracts) for the work
each service owns.

`shared.sources` adapters normalize responses from Wikimedia APIs,
replicas and attribution services. `tasks` calculates observations and
`data` owns the stored schemas and readers. Runtime coordinates the
work, records its outcome and provides saved inputs to `updater` for
configured wiki report updates. Saved readers preserve missing
observations and observed zeroes separately. A failed acquisition leaves
the previous accepted results available and records which work remains due.

The hourly website pass checks active central discussion pages and
subject or talk-page tags against current project membership. It saves
maintenance alerts independently of nomination reviews. Project activity
combines both reports with confirmed main-page featured article schedules.
For recent confirmed outcomes, the report collector retains closure evidence
across successful refreshes. The dashboard applies the seven-day window when
rendering saved results.
Use the Chinese workflow and its original discussion, including the shared
day logs for several kinds of deletion. Read the
[source and evidence contract](architecture.md#saved-website-and-consistency-checks)
before changing how an activity date or byline is established. The
[workflow mapping](tasks/project-activity.md) lists each Chinese venue.

The hub schedules the homepage popularity fetch separately after the hourly
project inputs. Its saved top list can update the dashboard under the normal
writer lease while other website reports continue collecting. A delayed
projection retries from the saved observation. The top-list fetch keeps its
own disposable extract cache so concurrent writes preserve both refreshes.

The hub refreshes cross-language badges once per UTC day after project inputs
commit. A separate website workload retries on the hourly pass until it saves
a complete Wikidata observation with Chinese assessments. Follow the [badge
source and storage contract](architecture.md#cross-language-article-badges)
for scope, badge status, and failure handling.

Use the [wiki reports skill](../.agents/skills/aranami-wiki-reports/SKILL.md)
to change, preview or diagnose an individual scheduled report.

## Browse saved observations

The Toolforge Node frontend serves static files and forwards dynamic
requests to the private FastAPI service. The HTTP handlers in
`src/webservice/server.py` validate request parameters and select the
saved-data readers. Presentation modules produce localized view models
for dashboard, discussion, article, report and operational pages. The
[frontend guide](webservice/frontend.md) describes each representation.

The default pages render as Jinja HTML. Browser modules enhance native
forms, tables and dialogs. The Vue compatibility view accepts the
versioned `application/vnd.aranami.page+json` envelope. Its bootstrap in
`frontend/app.jsx` owns the envelope check. Each page owns readiness and
unavailable-data messages for its controls. The HTTP and browser fixture
suites exercise these interfaces with saved observations.

Native home and discussions documents carry a generation for their saved
observations. The browser checks the same route with that validator and
the document's resolved locale, starting after 30 seconds. Unchanged
observations return a bodyless 304 after checking file metadata only.
Changed observations render the page content and contents links from the
same templates as the initial document. The UTC date also rolls the
forecast slots and discussion windows forward on quiet days. The handler
checks the generation again before sending a response of up to 8 MiB.
A failed, incomplete or superseded read leaves the last accepted content
in place. The status footer and Vue compatibility view keep their
existing transports.

Each visible tab allows one refresh at a time and checks every 30 to 60
seconds, with failure retries up to 120 seconds apart. Hidden tabs and
tabs leaving the page cancel pending work. The browser defers updates
during selection, scrolling and open dialogs. A successful refresh keeps
the reader's position and focus on available links. Native links and the
complete initial document work without JavaScript.

The dashboard estimates its two wide-screen column content heights when preparing
the view. It keeps every current review, every discussion with a comment
within seven elapsed days, and the first four available entries in each
highlights list. It adds ordered entries to the shorter column to minimize
the estimated difference. Both panels extend to the taller content height.
The native document, observation fragment and
compatibility view render the selected entries in their reading order.

The saved Article List preparation publishes both homepage counts from the
same catalog generation. The homepage includes the count file in its reader
validator. High-quality history preparation projects the latest saved Article
history for each article into a bounded event directory and annual counts.
The history page reads that projection and applies its local selection. It
carries former project members and source revision IDs.

The English project article list at `/article-list-enwiki/` reads the latest
complete English Video games snapshot through the current UTC date. The
daily project collection owns membership. The hub advances saved English
counterparts, public revision evidence, assessment history, prose, and
contributor measurements in bounded batches. The pass checkpoints revision
visibility before measuring prose or attribution. Independent groups rotate
by five-minute UTC slot. The English slice admits work for up to 60 seconds,
or 40 seconds while historical talk reconciliation is due. A date pass
selects at most 32 talks and admits source reads for 14 seconds. An
attribution pass selects at most eight article heads and admits source reads
for 25 seconds. Both article directories use the saved public revision
archive and replay exact histories with the locked WikiWho library. The
[background archive](data/project-revision-mirror.md#acquisition-and-local-reads)
downloads consecutive batches in the maintenance window. A replay can also
fill up to two batches of 50 missing bodies per article per pass. Work that
has yet to start remains eligible when the pass yields. An interrupted replay
keeps its usual retry delay so other histories can run. Author activity follows
attribution so the pass can check newly credited accounts. The webservice
validates the same directory selections and uses the same HTML and bounded
response representations as the Chinese Article List, with each cohort scoped
to its own wiki. After observing the Chinese project membership, the live pass
uses a short independent replica
slice to checkpoint creators. It then checks exact revision visibility and
checkpoints the current cohort before enrichment and the general talk revision
scan. Live and idle collection read missing public editor histories in
bounded replica batches before rating history and token attribution. These
reads keep their own retry state and checkpoint independently of token
attribution. The live pass also refreshes registered Chinese
contributors’ latest public edit times from the replica once per UTC hour
per account. The next publication includes those observations even when
article revisions and attribution stay current. Unfinished scans resume
from saved progress.
Creator acquisition checks new, changed and due article heads. Idle current
attribution also fills creator evidence. The article directory matches creators
only against saved observations for the selected revision.
Each completed stage checkpoints independently. The hub reserves the final
minute of each refresh window for publication from committed evidence.
The English page handler validates the selection before waiting up to ten
seconds for the shared directory worker to read the saved tables. If the worker
stays busy, the page returns a localized 503 with `Retry-After`. A failed
snapshot read returns the localized snapshot-unavailable message.
The English rotation includes a bounded quality-history stage. It advances
up to 32 exact talk heads per pass and refreshes a daily replica lookup for
former-recognition candidates. The stage writes accepted source snapshots
before preparing the matching English history projection. Saved result pages
serve available history while the collector fills the remaining coverage.
See the [article directory guide](webservice/quality-analysis.md) for filters
and units.

**Cross-language badges** in the Article lists menu opens the read-only report
at `/badges/`. The HTTP handler accepts repeated `badge` and `zh_status`
choices and either repeated or comma-separated `edition` codes. It validates
the filters and pagination before reading the last accepted Wikidata
observation. The `zh_status` choices use each ranked article and list code in
the current Chinese Video games project profile, plus `Other`, `NoBanner`
and `Missing`. The language checkboxes select foreign editions. A saved URL
can still use `edition=zh` to match Chinese badges.

The Node frontend owns versioned asset selection. Plain asset URLs and
URLs with current digests use the selected generation. For `app.js` and
`codex.css`, the promotion receipt identifies the preceding source and
its manifest verifies each asset's digest. When a verified asset has the
current digest, the frontend checks that asset in one further predecessor
using the preceding source's receipt and the older source's manifest.
Cached pages can request the resulting distinct asset by its exact digest.
Unmatched requests follow the normal backend path. The repair userscript
is served from the current generation's stable install URL.

## Review a proposed wiki edit

Start with the finding and its source links on `/checks/` to verify one
talk-header proposal or prepare a diff for the editor.
[Wiki repair review skill](../.agents/skills/aranami-review-wiki-repairs/SKILL.md)

The maintenance checks prepare talk-header proposals from retained
revision evidence. Collection bounds the number of exact plans by the
finding limit and bounds their input text and metadata to 12 MiB per
report. The separate prepared cache accepts up to 32 MiB, including the
findings and complete proposals. The checks page and action API use that
cache when its check timestamp matches the compact dashboard snapshot.
Each checks worklist renders a table with a summary link per finding. The
Project articles directory links to the talk-header worklist from its article
section. Shortened previews link to `/checks/?repair=<digest>`, which checks
the saved revision and renders the full before and after template as escaped,
uncached HTML.

Aranami includes the complete, attributed schema 2 repair in each ready
button as compressed JSON. The Tampermonkey script can open one repair or
all prepared repairs on the current talk-header worklist page. The script saves each
proposal under a short-lived local ticket and opens the Chinese Wikipedia
section-zero editor in a new tab using MonoBook. The URL carries the ticket
and proposal ID. The editor consumes the ticket and verifies the source form,
page, revision, original section and summary. `/api/consistency-repair`
serves retained action URLs from older script installations.

The script places the complete prepared wikitext and summary in section 0,
including other template changes and ordering, and opens the native diff.
The reviewer decides whether to save in MediaWiki.
Stale proposals or changes to the editor surface as localized notices.
The HTML and action API apply the current summary attribution to older
saved proposals while preserving the action identifier and revision checks.
The quarterly and annual newsletter pages provide wikitext for manual
review and copying. Their editor links keep the Chinese source label.
Both workflows use the same ` [[toolforge:aranami|🌊]]` suffix as the
scheduled reports. See [maintenance checks](webservice/maintenance.md#review-a-prepared-talk-header-repair)
and [newsletter review](webservice/newsletter.md#review-and-copy).

## Build and verify the distributions

WP allocates the project release version in UTC as `YYYY.MDD.N`. In a
prepared Aranami checkout, run `npm run version:sync -- <rev>` with the
allocated version. Commit the synchronized Python and npm metadata,
lockfiles, and generated browser files with the intended changes. The source package,
npm package, distribution manifest, and repair userscript use that single
value. Development builds are identified by their commit and file digests.
Saved reports and retained Toolforge generations keep their recorded versions.

`npm run build:web` runs Vite and uses WP's metadata helper to build
`/consistency-repair.user.js`. Aranami owns the script source and install URL.

`npm run verify` checks locked metadata, generated assets, Python
formatting and lint, launcher syntax, offline Python and JavaScript
behavior, and the reviewed runtime file inventory. Set
`ARANAMI_CHROMIUM` to the Chromium or Chrome executable when fixture
verification needs a specific installation. `npm run verify:interface`
runs the desktop and narrow layout checks from rendered synthetic
fixtures. The local tests use temporary data and mocked external systems.

`npm run verify:distribution` runs verification and fixture checks from a
clean committed checkout. It builds and verifies the Toolforge source
archive from committed bytes, saves the standalone repair script, and
writes the WP distribution manifest under `dist/`. The uploader records
the packaged revision and its UTC source timestamp in `deployment.json`
and hashes each reviewed runtime file. The archive contains the built
browser assets so the Toolforge Python service can start with its locked
environment. The uploader also packages the reviewed browser build inputs
from that same snapshot as a public static source download and records its
digest in the deployment manifest. The source verifier checks integrity
again before promotion. [Frontend source download](webservice/frontend.md#sources-and-rendering)

The GitHub Verify workflow uses WP's pinned reusable workflow and uploads
the verified source archive and userscript for inspection. WP's Release
workflow selects an exact Aranami commit in the release plan and publishes
those artifacts with `LICENSE.txt`, `manifest.json`, and `SHA256SUMS` under
`v<rev>`.
Toolforge promotion uses the verified source archive and its recorded commit.
[WP release workflow][wp-release]

For Toolforge source promotion, see the
[operations guide](administration.md#validate-and-upload-source).

[wp-release]: https://github.com/For-Each-Next/wp/blob/trunk/docs/workflows.md#prepare-and-publish-a-release
