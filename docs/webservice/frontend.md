# Website development

Aranami serves multilingual HTML pages from saved data. Use this guide when
changing the dashboard, Project articles, consistency checks, newsletter,
monitoring, logs or About pages. Requests read retained observations.
Background acquisition remains in tasks coordinated by runtime.

[Quality analysis](quality-analysis.md) documents the saved quality charts,
article directory, hourly background work and memory bounds.

## Sources and rendering

`src/webservice/server.py` registers read-only FastAPI routes. The ASGI
application limits input and response sizes, streams logs and handles live
WebSocket subscriptions. The `aranami-web` frontend serves built files and
proxies dynamic requests to `aranami-webservice` inside Toolforge.

Browser navigations receive Jinja HTML with versioned CSS and small
page-specific JavaScript modules. Both Article List routes display their frame
and filter controls first. They reveal the saved figures and first page of
results from the same document after the initial paint. The viewport reserves
space for a classic scrollbar from the first paint so the header and filters
keep their horizontal positions when results appear. Search, change a
page or open details to request more saved data.

The `render=html` link opens either Article List with results visible
immediately. Both native pages inherit the same Jinja base for the filters,
coverage, figures, and directories. The Chinese instance supplies grouped
grade headers. The English instance supplies flat grade headers, the English
route, and the counterpart column. The Project articles compatibility Vue
view uses `render=vue` and requests localized page data with
`Accept: application/vnd.aranami.page+json`.
The compact Article List response includes the labels used by the shared
navigation. Older payloads can omit the English high-quality entry's label.

High-quality history uses the native page registration. Its language links
retain the current article-list and event selections. The page cache checks
the retained event projection and the saved catalog inputs independently.
Each wiki reuses a saved catalog until an input changes. A catalog miss uses
the shared directory worker. If the worker stays busy, the document still
includes retained event records and returns a retryable response.

Follow the [local setup](../development.md#prepare-the-workspace). Run
`npm run build:web` after editing Vue or Codex files. Run `npm run check:web`
for asset checks or `node --test tests/toolforge/test_*.cjs` for browser behavior.

The Codex license page links to `/aranami-frontend-source.tar.gz`, a static
download from the selected Toolforge generation. The source uploader builds
it from the same snapshot as the deployed `app.js` and `codex.css`. The
reviewed archive contains the Aranami sources, build inputs, locked
dependencies, output checksums, and upstream source locations. Ordinary page
loads make no request for the archive. See the [frontend build instructions](../../frontend/README.md).

## Native controls and DOM ownership

Templates use semantic lists, tables, GET forms, disclosures and native
`dialog` elements. Shared styles load Wikimedia Codex design tokens and
CSS-only components. Local CSS handles responsive wrapping and scrolling.
Use whitespace before section headings and between entries to group related
content. Keep a heading close to its description. Tables, fields, change
previews and focus states keep their visual boundaries.

Tables use the Project articles directory's small text, neutral header
background and centered column labels. Sortable headings inherit the header
text color, indicate the active direction and keep a visible keyboard focus
outline. Links in result rows keep the site's link styling.

Use the Article List's bordered color swatches and palette for assessment
grade indicators in tables. Pair a swatch with the localized grade label.
Keep the swatch inline with the start of its label or title in tables and
chart legends. Longer labels and titles may continue on subsequent lines.
When it precedes an article title, provide the full grade in a tooltip
that is also available to assistive technology.

Use the CSS-only Codex Accordion for inline disclosures in Jinja and
`CdxAccordion` in the Vue compatibility view. Reserve the newsletter
heading outline for draft sections and use Accordion labels for source and
figure controls in both renderers. Repair comparisons, evidence, newsletter
drafts and the log run filter use native `details` and `summary` with Codex's
`none` separation.
Worklist summary links open native dialogs with the evidence and suggested
manual wikitext. The comparison starts collapsed, fills the dialog width and puts
before and after code side by side where both columns fit. Open a populated run
filter on navigation. Replacement check results and newsletter drafts render
their own initially closed disclosures. Keep the Accordion's local chevron
and visible keyboard focus.
Preserve forced-color support and use platform fonts without external requests.
Retained icon artwork keeps its original source and license attribution.
[WP interface guidance][wp-interface]

Desktop and mobile contents start with a link to the page top. Level-three
section links are indented beneath their level-two sections. At widths below
1120 CSS pixels, a labeled icon to the left of the wordmark opens the contents
in the header. The primary navigation has consistent gaps between controls.
The Article lists disclosure opens links to Project articles, English Wikipedia
articles, High-quality articles, High-quality English Wikipedia articles and
Cross-language badges, in that order.
Tools follows it and opens maintenance checks and newsletter drafts. Both
dropdowns stay within the viewport at narrow widths. The current-page marker
belongs to the destination link inside its disclosure. Retained Project
articles documents use the current navigation in their interface language.

JavaScript enhances sorting, pagination, copying and fragment navigation through
browser APIs. Module entry points use `type="module"`. Standalone live-status
and newsletter scripts remain independent. Preserve supported native navigation
when scripts fail.

Shared navigation loads table pagination for documents with tables, pager
controls or deferred table results. It loads highlighting when the document
includes wikitext sources. Retained documents use the same markup to select
their enhancements. Checks and newsletter pages initialize previews in their
replacement content. Plain wikitext stays available if highlighting fails.
Quality-detail controls load their own authorship enhancement when their
authored tables, links or edit charts are present.

### In-place table updates

Use [Project articles][article-list] as the model for pagination and filtering.
Page links, page-number fields, page-size selectors, applied filters, resets,
and server-side sorting update the affected results in place. Keep the page
frame and unrelated sections mounted. Update the rows, range, page links,
and the empty state together after accepting a result.

Paginated tables use a leading `#` column with bold row numbers and
regular-weight row titles. The number is the row's one-based position in the
filtered and sorted result, continuing across pages. Native HTML and browser
updates use the same numbering. Keep the index outside the sort options.

Show an indeterminate progress bar beside the affected results or on the
active pager while the browser waits for data, and mark the affected region
busy. Keep the previous rows and the committed URL visible during the request.
An update from rows already in memory is immediate. A failed request keeps
the previous results and editable filter choices and shows localized feedback
beside the controls. A newer request supersedes an older one.

Use canonical GET URLs for links and filter forms. Commit the URL when the
results are ready, and restore the applied filters and results in place on
Back and Forward. Keep scroll and keyboard focus at the initiating controls.
Modified clicks and navigation without JavaScript use the same URLs.

Use `ui-table-pager` for server-rendered and browser-rendered pagination.
Place table controls before their scroll region so the controls keep their
position when a page has wrapped text or fewer rows. Paged dialogs open at a
fixed top inset and grow to the viewport limit. When a short page would move
visible controls at the scroll limit, keep only the additional scroll space
needed for the current position. Release it when the reader scrolls back into
the content. Three-region pagers align page size and actions to the two edges
and center the item range between them. With less space, the range moves to the opposite
edge from page size and the actions move to a centered second row. The groups
stack when page size and range need separate rows. Size the range from the
localized total so additional digits on later pages do not move the actions.
Dialogs use the same layout.

Browser-managed tables use the controls in `public_html/table_pager.js`. The
pager supplies its size options, localized item range, page number field and
four navigation buttons. Its caller handles requests and updates the pager
after applying a result. Native GET forms keep server-driven pagination
available when JavaScript fails.

Preload the pages covering the 200 items immediately before and after the
visible rows, stopping at each end of the result. Use the active filter and
sort order. Give background reads up to 15 seconds to finish, reuse
overlapping reads and give an explicit jump priority. Tables that already
hold their rows page locally.

Article directory tables share one server read slot. An explicit jump can
reuse an overlapping preload or follow the one already sent. Further
preloads wait for the jump. If the slot is busy, the interactive read retries
within its 15-second deadline and keeps the same progress indication until
the page succeeds, fails or is superseded.

Sorting the English article directory or high-quality event history loads
the newly ordered rows in place. A sort starts a new preload window. The
active heading keeps keyboard focus, and the URL, pager, filters and row
details follow the selected order, including on Back and Forward.
English directory page changes keep the article and contributor dialogs for
the visible rows in both tables. Bind the native table pagers during the
initial module load so a jump made as soon as the page loads stays in place.
Keep linked HTML and SVG chart filters in sync with the displayed page size.

Report history, dataset previews and newsletter issue selections use
`public_html/page_fragments.js` for same-origin HTML requests. Resolve the
route and supply its cancellation signal. The helper returns a parsed page
for successful HTML on that route and rejects redirects, failed requests and
unexpected representations. Each page confirms its expected result before
applying the newest response, refreshes its controls and preserves focus where
applicable. History updates its rows and detail links independently of live
status. The newsletter shows progress while the issue request is pending and
keeps the displayed issue if it fails.
[Newsletter issue selection](newsletter.md#choose-an-issue-and-date)

The newsletter's GET and HEAD responses report the size of the negotiated
page, including gzip when selected. HEAD sends an empty body. The footer's
current status read time can change the encoded size when the saved draft
stays the same.

Editor tables reorder existing escaped cells by their full UTC timestamps, ISO
dates, and integer measurements. Display labels can round or omit detail.
Missing values stay last in either direction. Opening a dialog resets its
sorting and pagination.

Native dialogs keep focus trapping, Escape/close behavior, background inertness,
focus restoration and closed-state hiding. The navigation, language and contents
disclosures support mouse, keyboard and touch. Page and section headings reserve
room for a trailing `#` copy control. It appears on hover or keyboard focus and
stays visible on touch devices. Keep title text in place when the control loads.
Keep ASCII fragment IDs across locales, localize only the label, and omit the
language query from copied links.

## Saved-data presentation

The operational status page opens from the shared footer. Its Wikipedia reports
section shows each configured routine once, with its wiki destinations,
latest observed result, confirmed coverage and next check. A running or
unsuccessful result shows the known phase, attempted date or cause. Success
shows confirmed edits when known, including zero. Prior coverage stays visible
when a later run fails or awaits a retry.
The next scheduled check comes from the scheduler's eligibility observation.
Once the daily report is confirmed, it shows the next UTC day's check.
Pending daily work can retain an hourly retry. The last run and confirmed
report date stay separate from the schedule.

Recent history excludes source collections and covers the last 168 hours, with
ten records per page. Each response carries the selected page's start times,
routine names, results and detail links. The status label links to the run.
Confirmed edit counts and failure reasons appear inline after it as plain text.
Completed runs with zero confirmed edits show “Completed (no edits needed)”.
Enhanced pagination updates the table in place, preserving focus and browser
history. Native GET links work without JavaScript. Live status refreshes the
current report rows separately.

On `/monitor/`, a `report` selection opens a configured routine's latest check
and per-destination publication results. A `run_id` selection opens the one
matching retained report execution. A details view shows the saved duration,
progress, failure facts and stages, and links to the pertinent day's filtered
activity. It provides a return link to the report or history row. The HTTP
handler validates the selection and returns 404 when a report or retained run
is absent. Live updates and overview responses carry summary rows alone.
Publication tables preserve their headers and scroll within the details view
at narrow widths. Show pagination when publication results exceed the
smallest available page size of ten. Execution and activity tables keep each
UTC date and clock time intact and can wrap between them. Result words and the
UTC column heading stay intact while longer notes can wrap. The footer shows
the deployed source version and uptime from the Web heartbeat.

Server status shows the Aranami version linked to its deployed GitHub
revision or release tag, followed by the Web start time in UTC and elapsed
uptime. An unavailable or expired heartbeat leaves the linked version
visible with a localized uptime notice. The list links to the Aranami
account, maintainers, Kubernetes namespace, Grafana dashboard, SAL and
Toolviews traffic history filtered to Aranami.
The live protocol refreshes the uptime observation and current report rows.

Hourly report rows show the latest successful check hour, including checks that
needed no wiki edit. Active reports show their start time. Grouped report
destinations remain individually linked. Assessment lists use compact `a`–`f`
labels with full destination titles. Stage descriptions in execution details
link source pages, page IDs and documented database tables.

`/logs/` shows structured activity and archived segments for the selected UTC
date. Activity rows show the event, affected routine or target, and a known
outcome or useful count. A run link applies its exact ID to the day's filter.
The date picker reaches every retained date. The archive's filename links open
the saved segment and its download links return the full raw file. Technical
fields remain available in raw activity and the versioned `/api/logs` response.

Project snapshot dates identify completed days. Midnight membership retains
its snapshot date when the Pageviews report arrives. Capture and traffic keep
their own observed dates. API and HTML renderers read prepared facts through
saved-data interfaces. Confirmed empty and unknown are distinct states. A
failed refresh retains the last healthy result.

A two-line welcome introduces Aranami as a tool for the Chinese Wikipedia
Video games project and links its name to the project page. The saved article
and high-quality counts
link to Project articles and the quality history using the current interface
locale. The dashboard puts article reviews and active discussions
in one pale green panel, with popular articles and main-page highlights in a pale blue panel.
Each column has one outer border and uses heading strips in its own color to
group sections. Horizontal rules separate entries. The panels share a height
on wide screens and follow reading order on narrow screens. Excerpts use the
regular body size in both panels. Section headings
and links in Contents keep their stable fragment targets. Entries keep their
own linked headings,
complete saved excerpts and metadata lists. Links to different source evidence
have separate focus targets. Review and highlight evidence appears before the
full saved article introduction, which is visible in the initial document.
Article reviews and active discussions show the review report's last successful
refresh at the right of their headers. Project activity uses the latest successful
refresh of reviews, alerts, and the featured schedule. Main-page highlights use
the latest successful refresh of their combined appearance reports. Display
these times in UTC when the corresponding observation is known.
Unusually long unbroken titles use compact type and wrap, with status chips
below long titles on narrow screens. Status chips sit beside the heading
when room allows.
These views omit class and importance chips and use the shipped Codex InfoChip
for short, observed statuses and the Codex Message for page-level notices.
Confirmed empty groups show a short message in place of a list. The popularity
date applies to the entire list. Entries appear in pageview order and use the
same unnumbered rows as the other sections. View counts and site-wide ranks
link to their sources. Showcase types identify the saved appearance kind.
Apply display limits after reading the complete saved observations.
On `WikiProject talk:电子游戏`, each signed level-three topic has its own
title, activity counts and section link. Level-two topics count only comments
before their first level-three topic.

The popularity and showcase sections start with four available entries each
and can draw more from saved observations to balance the wide columns. The
showcase starts with upcoming appearances in UTC date order. It shows estimated
slots from the closed-passed DYK queue and scheduled featured articles,
featured lists, good articles, and anniversaries for the next two UTC dates.
Each card shows the full local calendar date and its relative distance in UTC
calendar days in parentheses. Estimated and scheduled dates identify their
status. A sampling date carries a visible note. Latest distinct confirmed
appearances fill the remaining slots, with DYK and news times ordering
appearances within a day. A returning subject moves up using its latest
confirmed appearance. The popularity heading carries the ranking date.

Review entries show the actual latest identified comment independently
of non-nominator response evidence. The opening comment and later comments by
its author can be the latest comment. Older saved rows can display their
recorded response as a fallback only when latest-comment fields are absent;
an explicit unknown latest time remains unknown. Keep every known start,
latest comment, participant/comment count and full section source length
visible, including a single participant and a single comment. Counts and size
remain available without known timestamps. The review source and indicators
share a metadata line that wraps as needed. The opening and last-comment
phrases each have a dotted underline and a tooltip with the source time and
any known author. The last-comment phrase includes the relative time and
action. A verified comment destination links the action label. Chinese time
labels put the age before the action and use 個月 or 个月 for relative months.
Sizes round up to whole decimal kilobytes.

The shared browser navigation sets Wikimedia page link tooltips to interwiki
references such as `w:zh:條目名#章節名` and `d:Q12345`. It reads the link's
destination, including revision and section links, and also applies to links
added by browser enhancements. Last-comment links show their source-time
details with the reference.

The article heading links to its page and the review type links to the review
section. Once voting closes, DYK, GAN, FAC and FLC entries show the outcome or
closing status beside the heading and in the review link's accessible name.
An elapsed deadline establishes an ended vote. Explicit DYK closing results establish selection or
rejection. Closed entries remain visible while listed on the current nomination
page, and their nomination history remains available afterward.

GAN uses seven days and FAC uses fourteen days, respecting explicit source
periods when they differ. DYK permits a four-day period plus a conditional
three-day extension; FLC permits fourteen days plus a conditional fourteen.
Without a verified early closure, these conditional reviews remain active
through the possible extension. Activation requires evidence beyond the
printed optional FLC extension dates. Use source closing results for selection
status. Voter eligibility is a wiki editorial decision.

Discussion entries use a semantic article. The heading links to the subject
and the original talk section, in that order, separated by an em dash.
The metadata line appears before the opening excerpt. Legacy records resolve only known Chinese
Wikipedia talk namespaces to their corresponding subject namespaces. Excerpts
omit embedded files. Include their contribution in the full topic's UTF-8
source size. A one-comment topic retains all known metadata, including identical
start and latest-comment times. The last-comment action links to a verified
comment anchor when available. Text chips mark topics started within the last
48 hours and topics with at least three participants, ten comments and a comment
in the last seven days. These conditions use known timestamps at or before the
render clock.
Ordinary topics need no activity label.
Opening excerpts consume revision-pinned rendered comments from
DiscussionTools, retaining external-link
labels and expanded template prose. A complete opening comment has no added
ellipsis; only an actually truncated comment gets a continuation mark.
Overlapping DiscussionTools trees share identical comment observations; collapse
those repetitions and leave conflicting IDs unknown. Request rendered comments
for pages with recent signed topics.

The dashboard shows all current reviews and topics with comments within seven
elapsed days. Latest comments lead across all namespaces and assessment grades,
with stable subject, topic and source-link ties. When the review and
discussion column is estimated to be shorter, the homepage can add older
discussions from the four-week archive. When highlights are estimated to be
shorter, it adds popularity ranks and homepage appearances in each list's
existing order. The estimate uses wide-screen column widths and text wrapping.
The same entries follow reading order in the stacked layout. The global
navigation links to the full discussion archive.

Project activity follows both dashboard columns. It combines reviews from the
saved nomination boards with maintenance alerts and scheduled appearances.
Groups follow [the Chinese project activity workflow](../tasks/project-activity.md).
Article deletion has its own heading. Other deletion discussions share the
page deletion heading and retain their original discussion links. Review
openings and dated maintenance proposals are newest first. Ongoing reviews
can have an older or unknown opening date. Closed entries follow open entries
in their group and are ordered by closing date. They remain visible on the
closure day and the next six UTC dates, following [AAlertBot's retention
window][article-alerts-archiving]. Show the original opening date in gray and
use the recorded result in the sentence. Use the unknown opening date label
when the original date is unavailable. An elapsed vote deadline can show that
voting ended while an outcome is pending. Each bullet uses the compact subject,
action, byline and discussion phrasing of [Military history Article Alerts][military-alerts].
Link the subject, its talk page, edit form and history. Shortcut labels
follow the interface's Chinese script. Review sentences give the observed
nominator with links to their talk page and contributions, and point to
the original review section. Show each known opening at its recorded day or
month precision. For an unverified opening label the last successful source
observation as a check date, or identify the opening as unknown if an older
snapshot has neither. Bold the open subject title when the known activity date
falls on the current UTC day or either of the two preceding UTC days.
Scheduled appearances use their display dates and link to their blurbs.
Review activity ends with the available discussion reference. Maintenance
activity can also show observed participation.
Maintenance entries identify the discussion opener or the editor who added
the tag according to the available evidence. Chinese speedy deletion entries
put a known tag editor before “提出快速删除” or “提出快速刪除”. Display the plain
date and verified tag editor for notability and for split, merge and move
proposals with a verified template placement. Merge entries state the direction
with linked destinations.
In Chinese, put the subject and byline before the proposal verb. The verb reveals
any saved reason for a signed merge proposal. Discussion links point to the
saved source.
When a tag placement has only a talk-page fallback, link the word “discussion”
within the localized “no discussion” label. Split proposals use the same
wording for an identified discussion opener or tag editor. Link the
subject to its tagged section when recorded. End a split tag placement
with no discussion at the localized “no discussion” label.
Deletion discussions show signed respondents and a localized breakdown of
recorded delete and keep opinions. Use singular wording for one participant.
The action label reveals a saved nomination reason in a tooltip. The
participant label reveals the recorded breakdown, including observed zeroes.
Use dotted underlines for these tooltip triggers. Hover, keyboard focus and touch
activation reveal the tooltips, and both triggers support native activation
without JavaScript.
Group headings use bold body-sized text. In both renderers, each heading and
its bulleted list are consecutive direct children of the section. They fill
the section's content width, and long entries wrap. Keep a missing source
distinct from confirmed empty results.

[article-alerts]: https://en.wikipedia.org/wiki/Wikipedia:WikiProject_Video_games/Article_alerts
[article-alerts-archiving]: https://en.wikipedia.org/wiki/Wikipedia:Article_alerts/Subscribing#Archiving
[military-alerts]: https://en.wikipedia.org/wiki/Wikipedia:WikiProject_Military_history/Article_alerts

The dedicated discussion page shows twenty-eight elapsed days in the same
two-panel layout. The green panel presents four exclusive article discussion
sections (0–7, over 7–14, over 14–21 and over 21–28 days). Each week has a
level-two heading and its own entry in Contents. The blue panel presents
projects and portals, drafts, categories and templates, and other subjects.
Keep the headings for confirmed empty groups and retain existing fragment targets.
Within every group, newest comments lead regardless of
assessment grade, with stable subject/topic/source-link ties. Classes from the
shared profile identify content types; legacy unclassified rows fall back to
known subject namespaces. Both discussion views omit assessment chips and
link verified latest-comment times to their original comments.
Recognized reviews appear as content reviews. To exclude them from general
discussion, match a saved section URL or a verified comment URL. Archived
community reviews with a move notice linking to their review source are
excluded during collection.

Consistency worklists filter complete saved groups before 10/20/50-row
pagination. Each table has a continuous row number, linked subject, summary
link and action column. Homepage history orders the filtered group by latest
affected appearance. The setup notice uses the Codex block Message and links
to the Tampermonkey script at the top of the worklist. The repair button opens a
new wiki tab through the installed script. The batch button appears when the
current Homepage history page has prepared repairs and opens those row actions
in background tabs. Manual editor links and the fragment targets for details
remain usable with JavaScript disabled.
Other groups support sorting through the query string, with
title/page-ID ties, unknown values last and assessment hierarchy preserved.
The task menu links to each group, and title search uses a native GET form.

Newsletter source stays literal, escaped text in autosizing readonly controls.
Copy the same literal wikitext and provide selectable text when Clipboard API
access fails. Preserve date bounds, issue identities, labeled controls and
source-linked edit URLs. [Newsletter drafts](newsletter.md) defines editorial
behavior.

## Project articles

The Article lists menu links to `/article-list/`. The earlier author-directory
URL redirects here. The page displays current article and list assessments,
saved measurements, and main contributors in one cohort. The Codex Accordion
groups the title, contributor, assessment matrix and advanced condition.
Select **Search** to apply the form. The overview, coverage, both directories
and their filtered article lists use the same title, contributor, assessment
and advanced filters. The ellipsis beside a contributor's name opens their
profile and significant contributions across the complete saved project
catalog. The contributor field has three mutually exclusive scope options,
each with keyboard-accessible help. The in-page status announces the update and
its outcome. The annual chart groups articles and lists by the year of their
earliest saved edit and their current project assessment.
Use **Set advanced condition** to build a filter for creation time, last edit
time, contributor or wiki relationships. **Set** returns the code to the form.
See the [query syntax and examples](quality-analysis.md#advanced-filter).
Article lists retain paging even when empty.
The article and contributor tables use Codex small text. Quality, importance,
dates and measurements stay on one line. The assessment date column reserves
space for the adjacent featured or good article milestone indicator. Keep
numeric values aligned at the end of their columns. Complete article titles
and contributor names can wrap, including uninterrupted text, inside the
focusable horizontal scroll region. The pager stays outside this region.

The directory links to contributor details and each account's latest observed
public edit. Hourly idle work refreshes due accounts across both authorship
views, independent of whether attribution changed. The exact review anchors,
wiki titles and contribution URLs remain tied to their saved source evidence.
Chart dialogs show an indeterminate progress bar while fetching article rows.
Once rows arrive, table footers show a centered item range, a numeric page size
selector and a page jump with a grouped page total.
Article title search folds Simplified and Traditional characters by default.
Both lists offer case and regular expression matching. The Chinese article
list also offers script-sensitive matching. The
[Project articles reference](quality-analysis.md) describes the retained proofs.

The B/BL evidence starts at the first talk revision of the latest continuous
literal B/BL banner range, including page creation when fully visible.
Historical grading uses the literal Video games project class. A missing or
blank project value can inherit one literal class from a banner shell in the
page header. A listed banner with neither class is unassessed. Hidden text,
ambiguous banners and dynamic or unsupported grades remain unknown.
[Historical B/BL evidence](../data/assessments.md#literal-assessment-history)

Authorship uses the latest article revision at or before the assessment. Its
UTC timestamp supplies the displayed B-Class date.
The Article Statistics page requires over 33% of eligible content and at least
500 attributed characters for main credit. The detail table retains editors
with at least 10% and shows attributed source characters excluding references
and bytes including references. Dates link to the entry talk
revision. Parquet retains exact talk identities, timestamps, article cutoffs
and contributor evidence; unchanged talk/parser keys reuse saved results even
after article edits. Compatible parser updates retain completed proofs and
reuse article cutoffs only when their exact proved listing boundaries match.
Changed talk identities or listing boundaries invalidate reuse. This operational
listing date does not assert a formally reviewed effective-class promotion.
A collected/total count distinguishes pending history and revisions from
observed authorship. Missing revision evidence leaves authorship unknown.
Current project membership removes departed, redirected or reclassified
pages, while their successful old revision observations remain durable.

## Cross-language badges

The Article lists menu links directly to the topic table at `/badges/`.
Use regular weight for topic titles. Show a Chinese article with a project
banner as a linked title preceded by its assessment swatch. A Chinese article
without a project banner appears as a title link alone. When a Chinese article
is missing, show the English title as plain text, falling back to the first
available title in language order. The QID links to Wikidata.

The **Selection rules** link beside the UTC observation time opens a dialog.
It explains how the collector follows P31, P279, P921 and P360, shows the
complete list of Wikidata classes directly, and identifies the badges on
Wikipedia sitelinks.
It also explains the Chinese project grade and the edition order based on the
[2015 games revenue ranking][badge-market-ranking].
With JavaScript disabled, the link opens the same content inline.

Each badge type has a checkbox. Count and link each foreign Wikipedia edition
that carries any checked badge once per topic. Order topics by this count
descending, then by QID. The leading `#` column numbers the filtered results
continuously across pages. All five types are checked initially and the full
listing includes topics with zero qualifying editions. With no edition
filter, selecting fewer types shows topics with a matching foreign edition.
Clearing every badge checkbox gives an empty result. The Filters accordion
starts open, as on the Article List. The native checkbox groups appear in the
order **Badge types**, **Project assessment**, and **Limit by language**. Show
all available foreign edition choices directly. Languages from the ranking
appear first in market order, then all other editions appear in alphabetical
code order. Each row uses the same order for its foreign links. Leaving
language and project assessment unchecked includes all editions and
assessments. A topic qualifies when any chosen edition carries a checked
badge. Each row links to every foreign edition with a checked badge. Project
assessment choices match any selected grade and combine with the edition and
badge filters before paging topics. Each ranked
grade in the current Video games project profile has its own checkbox,
including list grades. In Chinese, use the compact Article List grade labels
with their full names in tooltips where they differ. Other assessment includes
unassessed banners and grades outside those choices. No project banner applies
to confirmed Chinese articles outside the project. No article applies when a
Chinese article is absent or redirected.
Links, filtering and pagination work with JavaScript disabled.
Distinguish a missing observation from an empty selection, keep source titles
unchanged, and show the saved UTC date.

[badge-market-ranking]: https://gamingrespawn.com/featured/2466/top-100-countries-by-games-revenue-revealed/

## Localization and live status

The monitor and its footer use the same saved Web heartbeat for uptime.
A single watcher shares saved status checks across subscribers. Pages with
operational panels subscribe. Other pages use the saved footer heartbeat
and its local clock without contacting the live API. The `/api/status`
response joins execution ownership and saved per-file progress with the
validated status envelope.

Support English, Simplified Chinese and Traditional Chinese. Query language
precedes the one-year cookie and Accept-Language. Preserve canonical source
titles; regional OpenCC variants apply to saved extracts, not identity. Propagate
locale through live requests and links. Visible times use UTC; machine values
retain offsets and hover details retain complete instants.

Use `webservice.presentation.observed_time` for time fields shared by native
templates and Vue. It returns the original `value`, a UTC `label`, and `known`
to indicate whether a machine-readable timestamp is available. Use whole
seconds for execution and dataset records, minutes for section updates, and
milliseconds for recorded execution stages. Unavailable times carry an em dash
label and render as plain text.

English relative ages use `m`, `h`, `d`, `w`, `mo` and `yr`. Simplified and
Traditional Chinese use localized words for minutes, hours, days, weeks,
months and years. Each locale retains its past/future wording. Initial HTML
and live clocks share whole-unit
boundaries: weeks contain seven days, and years contain 365.25 days split into
twelve equal months. Sub-minute ages use just-now or soon labels. Review and
discussion cards skip weeks and add the next smaller nonzero unit to time
tooltips. The tooltips retain the UTC time to the minute, and machine timestamps
retain their original precision. Showcase date tooltips use whole UTC calendar
days across all appearance types. Execution durations retain seconds.

Parquet filenames in activity details open a metadata and data dialog. Once
open, it shows a page of up to 50 rows and fetches available neighboring pages
in the background. Closing the dialog cancels pending preview requests.
Ordinary GET links preserve native navigation and modified clicks.
Preview reads use bounded lazy Parquet slices and verify storage metadata,
schema and actual row counts from one open file. The collector owns full
dataset digests and dataset acceptance. Public previews cover production caches
and retained report-data roots, with visible regular files only. Replaced or
expired disposable files can become unavailable while their activity remains.

API activity verbs open request forms rather than executing endpoints.
MediaWiki links prefill API Sandbox fragments from retained public selectors;
missing request parameters are not reconstructed. Other APIs use their primary
reference pages when a suitable request form is unavailable.

The read-only live protocol is shared by WebSocket and HTTP. Each full update
carries `schema`, a process `instance`, increasing `sequence`, saved `store_id`
and `revision`, `observed_at`, and localized HTML. Transport order is independent
of the wall clock and saved-store resets. Validate the envelope and all regions
before applying a snapshot, reject older responses, and preserve focus and open
dialogs. A repeated snapshot identity needs no DOM work. Heartbeats renew the
connection deadline. Freshness deadlines on saved evidence remain independent.

One `webservice.live.LiveFeed` per application watches saved status and shares
rendered views by locale. Live updates and HTTP requests reuse the latest
validated status generation and derive freshness for each read. Large
pages and API responses share four concurrent HTTP slots through delivery.
Each live connection retains at most the newest pending update. The watcher
checks saved inputs at one-second intervals and stops when the final subscriber
leaves. While it runs, incoming subscriptions and HTTP requests share the
latest successful check for up to one interval. It recomputes freshness
periodically even for unchanged files. A failed read preserves the accepted
view, publishes an availability warning and leaves the stream open to recover.
Equivalent localized presentation keeps its sequence and uses the existing
frame. A change to an observation deadline is part of the presentation.

An online, visible monitor starts with a WebSocket. It allows five seconds for
the first status or availability frame and 45 seconds between valid frames
thereafter. HTTP fallback starts when the socket fails or is unavailable in
the browser. Idle fallback uses conditional reads every five seconds.
Failed reads have a ten-second deadline
and double the retry interval up to 30 seconds. Socket retries use jittered
backoff up to 30 seconds. Only one transport runs at a time. A due HTTP read
takes priority over a reconnect attempt, and an attempt in progress is bounded
by its first-frame deadline. A working stream stops HTTP polling. An explicit
unavailability frame keeps the warning visible until a status snapshot arrives.
Hidden tabs and pages leaving the current session stop transport and clock
work. Offline pages stop transport and retain local clocks and expiry while
visible. On return, clocks catch up and the monitor resumes the preferred
transport. Focus checks overdue deadlines without starting a second refresh.

Clocks use a monotonic server-time anchor and index their nodes when live
regions change. Whole-second durations, relative ages and freshness update
once a second while active. Completed durations remain fixed. Dynamic
responses use `no-store`. Assets requested by
exact digest can use immutable caching and ETags. Prepared quality catalogs and
contributor detail pages use the same digest-based cache policy. Their initial
HTML uses `no-store`. Allow the canonical secure WebSocket origin in CSP.

Live responses carry an empty `updates` object and keep the `server-runtime`
identifier on the summary so an older browser can reconcile its open monitor.
Reconciliation indexes sibling keys once and
preserves unchanged DOM nodes, open dialogs and focus.

## Verify changes

Run `npm run verify` for the product checks and `npm run verify:interface`
for the default Jinja pages in Chromium. The interface check uses local
synthetic fixtures and saves screenshots and results under
`test-results/aranami-interface`. The
[frontend verification skill](../../.agents/skills/aranami-frontend-verification/SKILL.md)
covers focused runs, the optional Vue pass, native fallback, request checks,
and confirming that the browser used current fixtures and assets. Combine
browser checks with device and screen-reader testing for those environments.

For a failed fixture, check the browser version and failed case in
`results.json`. A DevTools evaluation timeout includes the start of the
expression that was still pending.

Codex and Vue notices are available at `/codex-license.html`. Local icons retain
their credit tables. [Branding](branding.md) owns artwork and attribution.

[article-list]: https://aranami.toolforge.org/article-list/
[wp-interface]: https://github.com/For-Each-Next/wp/blob/trunk/docs/tool-design.md#interface
