# Website and HTTP reference

The [reader guide](../usage.md) follows the public interface. This page
describes how to reproduce a view locally and how clients request saved
data. Obtain explicit maintainer authorization for live changes.

## Run a local check

Use the Aranami repository root with Python 3.15, uv, Node.js 26.12.1 or
newer, npm and Git. Install the locked dependencies first.

```sh
uv sync --locked
npm ci
npm run check:web
npm run verify
npm run verify:interface
```

- Edit [Vue components](../../frontend/) and
  [userscript source](../../frontend/aranami-helper.js), then run
  `npm run build:web` and `npm run check:web`. The
  [browser build guide](../../frontend/README.md) identifies generated
  files and explains archive verification. Native templates and separate
  scripts under [public_html](../../src/webservice/public_html/) are also
  source files.
- [Verification](../../scripts/verify.sh) checks locks, generated outputs,
  Python style, shell syntax, Python and Node tests and a deployment dry run.
  The separate [interface check](../../scripts/verify_interface.sh) uses
  synthetic local fixtures and installed Chrome or Chromium. Set
  `ARANAMI_CHROMIUM` to the executable if detection fails. Results go to
  `test-results/aranami-interface/`. Repeat with
  `ARANAMI_CHECK_RENDER=vue npm run verify:interface` for the compatibility
  views. For a focused pass use
  `ARANAMI_CHECK_SURFACES=home,checks npm run verify:interface`.
- To inspect an empty local runtime, run the backend below and visit
  `http://127.0.0.1:8000/`. The service writes its own log and lifecycle
  status in the temporary directory. Missing data notices are expected.
  Stop with Ctrl+C. Use the fixture checks for populated pages.

```sh
PYTHONPATH=src PYWIKIBOT_NO_USER_CONFIG=2 uv run --locked --no-sync python -m webservice.server --host 127.0.0.1 --port 8000 --runtime "$(mktemp -d)"
```

## Follow a request

On Toolforge the [Node frontend](../../scripts/toolforge/frontend.mjs)
listens on port 8000. It serves public assets, the frontend source archive,
its own readiness response and eligible Vue loading frames. It forwards
other HTTP requests to `aranami-webservice:8080` with a 45 second timeout.
Only `/api/live/ws` is forwarded as a WebSocket upgrade.

[create_app](../../src/webservice/server.py) wraps FastAPI in an
[ASGI application](../../src/webservice/asgi.py) served by Uvicorn.
It starts no report jobs. The lifespan records startup, a 30 second
heartbeat and shutdown separately from request handling. Public reads
use saved files. [Prepared views](../../src/webservice/prepared_pages.py)
cover common route, language and rendering combinations. A cache miss
or custom selection can render from local inputs. A restricted prepared
generation fails with 503 and `Retry-After: 30`. The
[page cache](../../src/webservice/page_cache.py) shares concurrent renders
and checks input identities before reuse.

The normal page worker and visibility recovery both verify that the two
withdrawal queues are empty and pin the revision restriction epoch before
reading the dashboard or projecting repair owners. If an upstream worker
supplies the epoch it observed after draining the queues, the page worker
must see the same value.
Preparation checks the epoch again when publishing the complete set.
A change during the build discards the attempt. Recovery checks that
all six Article List presets match the current quality report, assessment
comparison, application build and visibility before reusing them.
If a preset remains unavailable or belongs to a withdrawn epoch,
the page shows its localized unavailable notice while other safe views
can be published. A corrupt preset still fails the build.

The preparation worker verifies affected dashboard entries against the
selected snapshot and saved revision evidence. Custom page requests use
the same saved decisions without opening a revision database. A changed
decision or restriction invalidates the corresponding reader update.
When a prepared generation has been withdrawn, changing query parameters,
the rendering mode or the build cannot restore its contents. The About
page and Data selection help without a file can still render directly
from interface messages, configuration and service status.

### Request policy

- Use **GET** or **HEAD** and the exact paths below. HEAD omits the body.
  Other methods return 405 with `Allow: GET, HEAD`. Automatic slash
  redirects, OpenAPI and interactive API documentation are disabled.
  Encoded path components, backslashes, double slashes and dot segments
  are rejected. Encode query values separately.
- The backend limits headers to 64 KiB (431) and request bodies to 4096
  bytes (413). Queries normally allow 4096 bytes and 12 fields. Individual
  forms apply their own limits. Article expression endpoints, the English
  list and directory selectors allow 7600 bytes. Repeated checkboxes have
  larger field budgets on the English list, history and badges pages.
  Invalid requests commonly return 400, absent routes or resources 404.
  An invalid or repeated newsletter issue returns 400 with the
  `page.invalid_request` alert in the selected interface language.
- ASGI admits up to four buffered requests at once for pages other than
  logs and for status, dashboard, repair and live JSON. At most three
  requests that cannot use a prepared view may occupy those slots. This
  lets a default request such as `/newsletter/` proceed while custom
  queries are busy. Eligibility follows the same route and controls as
  prepared lookup. A miss still renders locally and all visibility
  checks apply. After admission the server skips requests that have
  already disconnected. ASGI sends bodies in chunks of at most 64 KiB.
  Log downloads stream a fixed length measured at open time.
- Dynamic responses default to `no-store`. The [HTTP policy](../../src/webservice/http.py)
  restricts scripts, styles, forms and page images to the same origin,
  prevents framing and permits the Toolforge status socket. Ordinary
  buffered bodies of at least 1024 bytes can use negotiated gzip.
  Assets use ETags. A matching `?v=<sha256>` permits one year of immutable
  caching. Unversioned static files require revalidation. Node can also
  serve a verified previous digest of `app.js` and `codex.css`.
  Install the Tampermonkey helper from `/aranami-helper.user.js`.
  The former `/consistency-repair.user.js` update URL serves the same
  script with its current version and namespace. Tampermonkey can ask
  for confirmation when it adopts a new update URL.
  [Tampermonkey update behavior](https://github.com/Tampermonkey/tampermonkey/discussions/1542)
- Static files are limited to public HTML, CSS, JS, SVG, PNG and ICO
  assets. The Node deployment additionally serves
  `/aranami-frontend-source.tar.gz` as an attachment. Dataset, chart and
  log readers have separate selectors. There is no directory browser or
  operation to run a job, collect sources or publish an edit.

### Select the representation

Native HTML is the default. A single `lang=en`, `zh-hans` or `zh-hant`
takes precedence over the `aranami-language` cookie and weighted
`Accept-Language`, with English fallback. The backend persists a supported
explicit choice for a year on non-asset responses. Generic Chinese and
Taiwan or Hong Kong preferences can retain distinct content variants while
sharing [interface messages](../../src/webservice/messages.json).

Dashboard article introductions on `/` prefer the saved text for the
requested variant. English, Singapore and Malaysia use Simplified Chinese.
Macau uses the Hong Kong text. Taiwan and Hong Kong can also use a
regionally converted Traditional Chinese introduction. If the target
text is missing, render the original Chinese lead from that card in the
requested script using the local dictionary. If the original is also
missing, convert another verified variant of the same revision, preferring
the general scripts to regional variants. Generic Chinese (`zh`) shows
only the original, with its spelling unchanged. Native pages, their
conditional updates and the Vue model share this selection. The raw
`/api/dashboard` fields retain missing values for unobserved variants.

On the dashboard and discussion archive, the same choice also selects
the saved, plain-text topic title and opening. English and generic Chinese
use the original Chinese (`zh`). Simplified Chinese defaults to `zh-cn`
and Traditional Chinese to `zh-tw`. When the reader chooses a script,
only compatible browser preferences compete by weight. A region selects
`zh-sg`, `zh-my`, `zh-tw`, `zh-hk` or `zh-mo` without changing the
interface language. Each representation keeps that preference in its
cache key. Missing variants use saved Chinese or legacy text. Links keep
the original wiki page, section and comment targets. Rendering a page
or updating its content makes no request to Wikipedia.

On `/`, the native and Vue main-page cards label a saved recent-deaths
appearance **In the news (recent deaths)**, **新闻动态（最近逝世）** or
**新聞動態（最近逝世）**. Headline, ongoing and unclassified appearances
keep the usual news label. Use the same [bulletin source](../data/storage.md#news-appearance-evidence)
in prepared pages, live updates and the `/api/dashboard` news rows.

[Page routes](../../src/webservice/page_routes.json) distinguish pages
with optional Vue views, native history pages and credits. The English
article list and badges are also native. Use `render=html` to request
native HTML explicitly, including eager article lists. On supported
routes `render=vue` selects the Vue document. For browser navigations
Node can serve a localized loading frame with a no-script HTML link.
The frame requests the same URL with the exact
`Accept: application/vnd.aranami.page+json`. Direct backend Vue documents
can embed that model.

[The model encoder](../../src/webservice/browser.py) produces schema 1
with `page`, `context`, `markup`, `scripts` and `styles`.
[app.jsx](../../frontend/app.jsx) validates the schema and page. It renders
off the document, swaps in the successful view and restores the hash target
after loading enhancements. Only paths marked by the server become authored
HTML through [rendering.js](../../frontend/rendering.js). Keep wiki text
and user input escaped. A loading failure leaves a localized error.
Retry with `render=html` to inspect the server response.

## Page routes

| Path | Selection and result |
| --- | --- |
| `/`, `/discussions/` | Dashboard and recent discussion archive. Native pages support conditional reader updates below. |
| `/article-list/` | Saved Chinese project analysis. `all_grades=1` is the default, `0` selects high-quality grades. Missing presets show an unavailable view. Legacy `/quality-authorship/` and accepted `listing_authors` selections redirect with 301. |
| `/article-list-enwiki/` | Native English project directory. Use title `q`, `author`, `contribution-role`, `creator_only`, `expression`, `year`, `grade`, `importance` or repeated `cell` selections. See the [form parser](../../src/webservice/enwiki_articles.py) for flags and sort fields. |
| `/quality-history/`, `/quality-history-enwiki/` | Current counts by grade and independent event and article tables. Events use `grade`, `view` (added or removed), `date_from`, `date_to`, `article`, `year`, `sort`, `order`, `page` and `size`. The current list uses `title`, `case_sensitive`, `script_sensitive` (Chinese articles only), `regex`, `article_grade`, `workgroup`, `listed_from`, `listed_to`, `article_page` and `article_size`. |
| `/badges/` | Repeat `badge` with [badge QIDs](../../src/shared/wiki_badges.py), `edition` with language codes and `zh_status` with project grades, `Other`, `NoBanner` or `Missing`. Each group defaults to all. A lone `none` value clears that group. When checked values accompany the native form's `none` marker, only the checked values count. |
| `/checks/` | [Maintenance filters, worklists, comparison and repair responses](maintenance.md). |
| `/newsletter-enwiki/`, `/newsletter-enwiki/YYYYMMDD/` | Read the [English project newsletter translations](../usage.md#read-the-english-project-newsletter). The date is the exact eight-digit issue key from the English index. Each issue has previous, index and next links above and below the translation. The index link returns to that issue's entry. Omit unavailable neighbors. The native archive accepts the standard language choice, including with `render=vue`. Unknown issues, malformed keys and missing trailing slashes return 404. |
| `/newsletter/` | [Newsletter drafts](newsletter.md) by `issue=YYYY-MM` and optional `date=YYYY-MM-DD`. Undated open drafts can include today's confirmed recent deaths and forecasts from the visible dashboard, keyed by the UTC day, dashboard and visibility state. Each draft shows its plain page title, **Copy code**, **View page** and **Edit page**. Charts use module calls in the copied source. Retired chart and font URLs return 404. The alternative `feature_date` applies to January issues. Out-of-period selections return 400 and retired issues return 404. |
| `/monitor/` | UTC report history, `page` starting at 1 and `size` of 10, 20 or 50. Select one configured `report` or one 32-digit lowercase hexadecimal `run_id` for details. Invalid combinations return 400 and missing details return 404. |
| `/logs/`, `/data/` | Activity and saved Parquet previews described below. |
| `/about/` | Contact and [credits, license and artwork routes](branding.md). |

Article, history, badge and dataset pagers offer 10, 20, 50 or 100 rows
and default to ten. See [article analysis](quality-analysis.md) for the
meaning of each measure and the search controls.

Show dates in paginated data tables as `2025-12-12` in Chinese and
`12 Dec 2025` in English. Keep a cell's existing clock precision, machine
date, and ordering key. Format top-level typed dates and datetimes in
Parquet preview rows. Status tables, prose, charts and date controls use
their own formats.

### Choose table columns

Put the visible table name and a localized **Adjust columns** button
in the table header outside its horizontal scroll area. Give the table a
caption for assistive technology. The button opens a **Choose columns**
modal. Escape and the close button return focus to the opening button.
Use the same control on paginated data tables and on article, contributor,
chart and coverage detail tables. Place pagination below the table in
its footer. Use icon buttons with localized names. Use a native row
header for the numbered first cell. Keep the grade and importance legends
in a fixed order without settings or pagination. The assessment grid
remains a search control. Native and Vue views share these rules.
Each table keeps its own order and at least one data column. The row
number stays first on numbered tables. Show equal-width **Visible
columns** and **Hidden columns** groups, stacked in narrow containers.
Put a drag handle before each movable field name in both groups. Drag
with a mouse or touch to move between the groups or reorder visible
fields. Dropping in the visible group inserts the field at the marked
position. Dropping in the hidden group hides the field, even when that
group is empty. Hidden fields appear in the table's original column
order. In a scrollable dialog, dragging near an edge scrolls the lists.
Keep the quiet up and down buttons for reordering visible fields. The
right chevron hides a visible field. The left chevron restores a hidden
field to the end of the visible list. Omit row dividers. Disable moves
past either end and removal of the final visible field.
Give each button a localized name with the field label and retain
keyboard focus on the affected field. **Restore defaults**
recovers the table's initial selection and order. Provide focusable
explanations beside main contributors, weighted contribution and daily
views in either group. Use the directory's own language and thresholds.
In contributor detail tables on both article directories, place the
same focusable help icon beside **Prose length** and **Size**. Localize
the explanations in English, Simplified Chinese and Traditional Chinese.

Apply display changes immediately to the heading and every row, including
rows loaded after a search, sort or page change. Keep the underlying sort
keys, selection, page number and requests unchanged. Remember preferences
for this browser tab by logical page and table. If a table opens in
several views, use the same preference key as its owning page. Accept
only a nonempty list of distinct available column numbers. Use the
defaults if stored preferences are invalid and keep controls usable in
memory when storage is unavailable.
Carry customized contributor columns forward when adding fields to the
directory. Adopt the current defaults when the saved selection matched
the previous defaults. Apply the same rule when adding **Importance**
to the default Chinese article columns.
No preference changes the URL, server cache key or public response. With
scripts disabled, tables show their rendered columns. The Chinese
contributor list hides Size and Weighted contribution in its initial
markup. Unavailable tables do not offer settings.

### Filter and navigate results

Use the Codex Table sort indicators for sortable headings. Show the
unsorted indicator on available fields and the direction arrow for the
active sort. Expose the same direction through `aria-sort`. Keep the
heading's focus and update its indicator when an in-place result or
browser navigation changes the sort.

Both article directories use the same advanced query dialog. Its numbered
Codex accordions collect alternatives (OR) made of required or excluded
filters (AND). The underlying expression and preview endpoint stay specific
to each directory. Group editing must preserve typed dates, title checks
and suggestions. Keep unsupported nested expressions intact in the separate
code editor. Only a confirmed selection changes the directory form.

Both article directories have a separate **Filters** accordion under
the contributor heading. It explains that these controls refine the
article selection above. On enhanced paged directories it contains one
date range and a **Recent activity** radio group with **Filter** and
**Reset form**. Place the group below the date range. Show **Any time** first
and selected initially, then 1, 7, 30, 90 and 365 days and a custom
nonnegative whole number. Lay out options inline, wrapping between them.
Apply the two filters together. Retain the most recent successful
selection while a request is pending or fails. Reset form empties the
draft dates and restores Any time. The last submission can still finish
with its own selection.
The native Chinese page and
its Vue view share the same controls as the native English directory.
Use localized labels and errors in all three interface languages. Apply
the range to the last confirmed article selection before sorting or
paging contributors. Keep it on a new article search. Applying the form
returns only the contributor table to page one and preserves its
sort and page size. Keep invalid drafts and the last successful results.
Show unavailable date coverage separately from an empty result.
If a sort, page change, page size change or article search replaces a
pending Filter request, carry the submitted dates and activity choice.
Edits made after submission remain drafts. A successful response replaces
the list and applies its submitted filters. Show progress on the Filter
button during submission and a short retry message beside the actions on
failure. Show date coverage notices alongside the table.
In the contributor list the interface language sets the scale. The
source wiki determines whether prose counts characters or words.
Use the same units before and after filtering by article or date.

| Interface | Chinese prose | English prose |
| --- | --- | --- |
| Traditional Chinese | 45.28萬字 | 45.28萬詞 |
| Simplified Chinese | 45.28万字 | 45.28万词 |
| English | 452.8k chars | 452.8k words |

Keep the existing prose precision of 100 characters or words. Round
source bytes up to whole decimal kB in every language. Sort by the
underlying counts.

The Chinese project directory orders contributors by **Weighted
contribution** descending before a heading is selected. The default column
selection hides **Size**, **Weighted contribution**, **Edit count** and
**Articles edited**. The initial markup hides **Size** and **Weighted
contribution** so both fields start hidden during enhancement.
For `view=authors` they use `column=6`, `column=7` and `column=9`
respectively. Compute
[weighted totals](quality-analysis.md#check-contributor-credit)
from the same saved grades, author evidence and confirmed filters as the
prose column. Use exact integer thousandths of a point or null in the
prepared and dynamic models. Display whole points after summing and
group digits with thin spaces in native and Vue views,
including after local filtering. Put the weighting rule in the field's
help text. Selecting this field switches to descending order. Selecting
the active heading reverses the order. Edit counts use public revisions
through the saved heads of the selected articles. **Articles edited**
counts each page with at least one such edit once. Show **Edit count** as
the observed number. Its help explains the coverage. Mark partial
**Articles edited** counts with a lower bound and show unavailable counts
as a dash. Order missing values last. These contributor fields are
specific to the Chinese project directory.

In both contributor tables, format the latest activity date as
`2025-12-12` in Chinese and `12 Dec 2025` in English. Use short English
age labels such as `1d ago`, `1mo ago` and `5yr ago`. The link still
opens the contributor's public edits. Sort by the exact UTC instant.

Use the selected editor's surviving prose and source bytes for **Prose
length** and **Size** in each contributor detail table, including the
main-article list with an empty contribution period. Use the same values
to sort before paging. With a period, use the editor's surviving work
from those dates. Show a dash for an unavailable measurement. The
article's own details continue to display whole-article measurements.

For the Chinese project contributor profile (`view=author` with
`significant=true`), include each article's weighted contribution at
`column=8`. Apply the same rule to the editor's surviving prose on
that page. Open the profile in descending order by that exact score,
including before the first page is selected. Put missing observations
last. Hide the weighted score in the default column selection. Preserve
explicit sorting and the
project-wide scope on subsequent pages. Keep the main article count
link, chart tables and English project profiles on their existing
columns and default order.

The Chinese **Significant contributions** column starts hidden and uses
`column=8` in the contributor directory. Count each qualifying article
once within the confirmed article selection. A contribution period
requires recorded surviving work from that period. Open the count to
read `view=author` with `significant_only=true`, which carries the same
article and date filters through sorting and pagination. The editor's
information link retains the separate project-wide profile.

On the monitor, keep the visible execution history controls in place
when changing pages or using Back and Forward. Check the entire pager
in the viewport at narrow and wide widths after any scroll from a
heading link has finished. Each control must retain its position and
size within one CSS pixel.

At startup each server-paged table queues its nearest page immediately
at low priority. On a large first page, read the next two display pages
before the reader turns a page, leaving wider batches for navigation.
Small results can fit in one read. Prefer the linked table when opening
an article directory, otherwise start with the article rows. Tables
inside dialogs start when opened. Local tables already have their rows.

The browser shares one background read across tables, pauses while
hidden and reuses matching in-flight work. Each table retains its
selection, ordering and source identity. After navigation it can read
batches covering up to 200 surrounding rows in each direction. Expire
saved responses after 30 seconds for changing fragments and 60 seconds
for directories, history tables and badges. A failed background read
leaves the current view intact and can be retried on demand.

First and last page controls keep the displayed rows and range until
the requested page is ready. Match a returned page and row range to the
requested selection and size before displaying or saving it. A smaller
confirmed result can clamp a request to its new last page. If a directory
returns a different page, retry the same request once without the HTTP
cache. Keep the previous results if the retry fails. Directory foreground
reads get their request deadline when they reach the browser's shared
slot, so a running background read does not consume that deadline.

Both article tables use descending page ID before any heading is selected.
The directory selector for `view=articles` uses `column=0` for page ID.
The English directory also accepts `sort=page_id`. The ordinal header
stays outside the sort controls and the first click on any data heading
starts that column's own order.

The Chinese article table starts with **Importance** immediately after
**Quality**, followed by prose length, daily views and main contributors.
The English directory keeps importance available in **Adjust columns**.

In both directories the main article table keeps its original sort keys
1 through 8. Keys 9 through 12 select creation time, latest edit time,
creator and last editor respectively. English native requests accept the
equivalent `sort=created`, `sort=last_edit`, `sort=creator` and
`sort=last_editor`. Time columns default to newest first and names to
alphabetical order. Missing evidence sorts last in either direction.
Article and chart dialogs keep their existing set of sort keys.

In the Chinese directory, the quality distribution and creation-year
charts and the quality distribution table combine each article grade
with its corresponding list grade. The labels use the article grade.
Each chart mark opens both forms of that grade within the applied
selection. The assessment grid continues to use the exact grades.
Only prose-form articles contribute to the Chinese quality and importance
length plots. The prose headings say so on hover or keyboard focus.
Use the saved article-form histograms for the prepared view and the
applied selection. The table counts include both forms. A group with
only lists has a count and no prose plot.

Each grade or importance table reserves more than half its width for
the prose length distribution. In the Chinese directory center the column
headings and keep the prose length label and its trailing help icon
centered as a group.
In the Chinese directory, both distribution tables show the share in
parentheses beside the count, using smaller muted text. Other
distributions can wrap the share below the count.
This layout applies to prepared and filtered results. Both modes use
the same outlines and grade colors. Keep the violin
plots informational, with accessible summaries, marker labels and a
pointer guide. They have no links or dialog actions. Pie sectors,
category names and year bars open the corresponding article lists.
Follow the
[Codex chart guidance](https://doc.wikimedia.org/codex/latest/style-guide/data-visualization.html)
for distinct baselines and muted grid lines. In keeping with the
[design principles](https://doc.wikimedia.org/codex/latest/style-guide/design-principles-overview.html),
make the underlying counts readable without relying on color or hover.

On both history pages, the localized overview cards use the same saved
catalog and cache identity as the current article list. Count all rows
before filtering or paging. Show zero for empty grades, including when the
whole catalog is empty. Omit the cards when the catalog is unavailable.
A separate notice identifies unavailable historical charts and event records.
Bind the history article, event and badge column settings to their own
tables outside the filter forms. Keep source rows and sort links in their
original order in the pager cache. Apply settings to each displayed page,
including results restored from the cache or after an empty search.
An unavailable table has no settings. The native GET parameters and
cache keys are unchanged. Without scripting, all columns remain readable.
Each article filter has a label above its controls. Title matching options
follow the input and wrap as needed. At widths below 480 pixels, put both
date range labels above their controls. Keep each pair of dates on one
line with room for the four-digit year and calendar icon in each input,
including at 320 pixels with a scrollbar. In the Chinese project directory,
both the native and Vue article lists leave talk-page repairs to **Checks**.

Use the [Codex form guidance](https://doc.wikimedia.org/codex/latest/style-guide/constructing-forms.html)
on article lists and quality history. Applying filters is the primary action.
Resetting article-list filters is a neutral secondary action. History reset
links keep their GET destinations. On submission, preserve the draft and
the last results if validation fails. Mark and focus the invalid title or
end date and associate its inline message with the field. Clear obsolete
errors when editing the relevant controls or restoring a selection.
Report failed table loads near the actions, separately from field errors.

## JSON and saved resources

| Endpoint | Response |
| --- | --- |
| `/healthz` | `{"ready":true}` from the responding process. Check data availability separately. |
| `/api/config` | `version`, `revision` and `routines`. The nested [configuration](../../src/shared/config.py) has schema 1 with report definitions, collections, refresh intervals, profiles and project scopes. |
| `/api/status` | Schema 1 with `availability`, `as_of`, `store_id`, `revision`, `services`, `executions`, `datasets`, `publications` and `dataset_updates`. Missing status can return 200 with empty maps and `availability=missing`. |
| `/api/dashboard` | [Schema 2 snapshot](../../src/data/website.py) with period, update time, reports, homepage observations, sources and errors. Forecasts are omitted and expired repair actions withheld. An unavailable snapshot returns 503. |
| `/api/consistency-repair?aranami-action-id=<digest>` | One [schema 2 section-zero proposal](maintenance.md#trace-a-missing-action). |
| `/api/logs` | Structured activity or a selected text segment. |
| `/api/live`, `/api/live/ws` | Localized status via HTTP or WebSocket. |

### Article resources

The article directories and the lists opened from chart marks or coverage
cards use a table header with a visible caption and column controls.
The main article tables use the linked section heading as the visible
caption. Coverage uses the current evidence category as its caption.
The pager follows the table in its footer, and the ordinal identifies
each row.

- `/article-list/query/` and `/article-list-enwiki/query/` require one
  `expression` of up to 2048 UTF-8 bytes. For example,
  `/article-list/query/?expression=has_wiki%28%22en%22%29&preview=1`.
  The response contains `tree`, null for an empty filter. `preview=1`
  adds `checks`, `generation` and `observed_at` from saved evidence
  when relevant. `redirects` and `variants` default to 1. All three flags
  accept 0 or 1. Syntax errors return 422 with `query_error` and `offset`.
- Follow links under
  `/article-list/resources/{locale}/{cohort}/current/` for a hashed
  catalog JSON file, directory JSON selector or author HTML. Locale is
  `en`, `zh-hans` or `zh-hant` and cohort is `0` or `all`. Catalogs
  and author files take no query. Directory files and
  `/article-list-enwiki/directory/{locale}` require one `q` with a
  [URL-safe base64 JSON selection](../../src/webservice/quality_directory.py).
  Use the generated links to retain the correct cohort and digest.
  Results include tables, summaries, coverage, charts and details.
  The Chinese directory prepares contributor profile totals and the
  default order of their significant articles with each generation.
  Article detail responses include the saved measurements, annual edits,
  prose series, grade spans and attribution in one response. The
  profile and article dialogs read that generation. Creation and latest
  edit times link to the exact revisions where the evidence supports a
  link. Keep the native links for direct navigation. Foreground
  directory reads retry a busy response within 15 seconds of taking
  the browser reader slot.
  Both directories share one reader. Interactive contributor list requests
  (`view=authors`), including applying or clearing dates, send
  `Prefer: wait=3`. Only this exact preference allows one request to
  wait up to three seconds for the reader. Prefetches omit the preference.
  Other directory requests and previews return 429 immediately if the
  reader is busy or the waiting place is taken. A timeout also returns 429.
  An Accept header beginning with `text/html` requests a native detail
  or table where available. A bad regular expression can return 422 with
  `regex_error`. A busy directory or preview can return 429.
- Both directory selectors accept optional `contribution_from` and
  `contribution_to` strings for `view=authors` and the main article
  count link (`view=author`). Use canonical UTC calendar dates
  `YYYY-MM-DD`, inclusive, omitting open bounds. Malformed dates,
  reversed bounds and other views, including a project-wide profile,
  return 400. The list uses [surviving contributions](quality-analysis.md#filter-contributions-by-date)
  from saved evidence. An incomplete dated selection sets
  `period_incomplete` on the table response. A failed read preserves
  the applied range, table and controls for retry.
- Only `view=authors` accepts `active_days`, a nonnegative integer in
  either project directory. Compare the contributor's latest public
  activity date on that wiki with today's UTC date before sorting and
  pagination. Include differences of zero through the requested day
  count, inclusive. Omit contributors with unknown activity while the
  limit is set. An absent limit includes them. Keep article results,
  measurements and profile links independent of the activity filter.
- `/article-list/assessment-history/{locale}/{page_id}.json` takes a
  positive signed 64-bit subject ID and no query. It returns grade
  `spans`, `colors`, `labels` and available edit and prose trends.
  In article dialogs, the source wiki sets the prose axis to character
  count for Chinese or word count for English. The interface locale sets
  the wording. Only prose ticks at or above 1,000 use a lowercase `k`.
  Marker tooltips and the chart description keep the full counts and
  units. Show the chart once in the dialog. History loads on demand
  and a failed chart request leaves the other details readable.
  The English directory's `article` selector also accepts `value=history`
  with positive signed 64-bit `page_id` and `revision_id`. It returns
  chart JSON for that saved English revision, empty spans when unmeasured
  or 404 if the page or revision has changed. Cache histories separately
  by source, locale and page, including the English revision.

### Inspect logs and data

The [log reader](../../src/data/runtime/log_store.py) accepts `stream`
(`activity` by default or `diagnostics`), UTC `date=YYYY-MM-DD` (latest
available by default), exact `run_id` and case-insensitive literal `q`
up to 1024 UTF-8 bytes. Use `lang` only on the HTML page. Each field
occurs once. Schema 1 returns `observed_at`, `files`, `date`, `stream`,
`query`, `run_id`, `events`, `truncated` and `availability`. Activity
scans up to 8 MiB and shows up to 100 recent matches or 256 KiB in
append order. Diagnostics have no structured events.

Select a matching inventory `file` for inline plain text, or add
`download=1` for an attachment. Download without a filename selects the
first listed segment for that stream and date. Filters on events do not
redact a segment. Invalid selections return 400 and missing segments 404.

`/data/?file=<relative-path>&page=1&size=10` renders metadata, stored
types and rows in saved order. Use paths from recorded actions. The
[preview reader](../../src/data/parquet_preview.py) accepts eligible public
`.parquet` files under `cache/` and the `archive`, `jobs`, `parsed`,
`raw` and `shared` branches of `data/`. The [storage rules](../data/storage.md#public-previews-and-update-links)
exclude private sources, staging files and withdrawn generations. Paths
must be canonical and free of hidden components and symlinks.
The viewer distinguishes invalid selectors
(400), absent files (404) and unreadable or unverifiable captures (503).
Omit `file` for selection help.

## Keep a page current

On `/`, **Main-page highlights** precedes **Popular articles** in the
dashboard and both contents menus. Once the visible highlights have
been selected, including forecasts, skip those articles when filling
the popular list. Compare saved Chinese Wikipedia page IDs where both
are available. Otherwise compare the original titles with spaces and
underscores treated alike. Keep the remaining articles in their original
rank order, including articles whose appearances were outside the
displayed selection. If all ranked articles are already visible, omit the
popular section and its contents links. Missing data keeps its notice.
This display rule leaves the saved rankings and API response unchanged.

**Popular articles** uses the last successful daily ranking
refresh for its **Updated** time. A newer dashboard observation or
refreshed introduction leaves that time unchanged. Omit the timestamp if
it is unknown. In native HTML, conditional updates and Vue, keep the
daily article order. Keep each date, count and site rank together.
Place consecutive periods on the same line when they fit and wrap
whole periods first. Allow a single oversized period to wrap within
its card. Use 瀏覽 or 浏览 after the Chinese date. The day
comes first. Add the previous complete month and year independently
when the article appeared in those rankings. Omit the current year from
day and month labels. Keep each period's full ISO value in the markup.

The localized period label and colon precede the linked count, followed
by the linked site rank in parentheses when known. Each rank opens
Topviews for the same period and original title. Daily counts open the
30 days ending on the ranked day. Monthly counts open the 12 months
ending on the ranked month. Annual counts open the article's creation
month through the last complete month. Keep the annual count as text
when either bound is missing. These links use only saved ranking data,
with the existing dashboard locale and generation cache key.

On the dashboard, **Quick links** at the top of **Project activity** list
tracked workflows in display order. Topic nominations and removal
discussions have no shortcut or activity group. Use the same abbreviations
and fragment IDs in all languages, including AfD for articles and XfD for the
combined page deletion group. Use CV for copyright violations, SUB
for substubs and MP for Main Page assignments. End the shortcuts with
ASSESS, DYKN, ITNC and MP in that order. Use the same order for the
corresponding activity headings when present. Keep the existing
`#project-activity-tfa` destination for MP. In date order, name each
scheduled featured article, featured list or good article and link its
dated blurb. Older two-day forecasts without revision links open the
corresponding daily page. Give each abbreviation its localized
title. Link only to headings with entries. Show the remaining abbreviations
as plain gray text outside the keyboard tab order. The row wraps at narrow
widths and remains visible when both reports confirm an empty period.
If a report is unavailable, keep the notice and show the row only when
there are entries to display. Native pages, reader updates and Vue use
the same saved groups and existing dashboard cache keys.

In Chinese project activity entries, put the linked editor and shortcuts
before the action when a substub tag or a proposed removal of suspected
AI-generated content has a known initiator. Use 由…標記為小小作品 and
由…提出移除疑似人工智能生成內容 with the corresponding simplified
forms. Keep the date, article links and discussion link. When no editor
is known, keep the unattributed action without a byline. Apply the same
wording to the native dashboard, reader updates and Vue.

**In the news candidates** (ITNC) follows DYKN and links to
`#project-activity-itnc` when nominations are available. Use the saved
project alerts for candidates still on the board. Show the nomination
date, the article and whether the nomination concerns **Recent deaths**.
List open discussions first, then decisions, newest nomination first
within each group. Label the status in the selected language. Link an
open case to its discussion and an accepted or declined case to the
exact board revision and section. A nomination or a board decision
alone cannot establish a Main Page appearance. Keep the empty shortcut
gray, including for older snapshots without candidate records. If the
board is unavailable, display a localized availability notice alongside
any other alerts. Never report an empty period based on a failed read.

Closed cases keep their original opening date in red alongside a written
outcome. Keep the unknown-date message when there is no opening date.
An explicit project or community review outcome uses the same closed
presentation and links to the saved decision. Closed review archives are
excluded from the discussion views.
Show a saved relist notice for open and closed deletion discussions beside
the participant count, or on its own when that count is unavailable.
A relist leaves the original nomination date and credit intact.

On `/discussions/`, the native document, its updates and the Vue view show
one column in every language and at every width. Each opening uses the
full width of that column. Both contents menus follow
the two section levels. **Article discussions** groups the four weeks.
**Non-article discussions** groups projects and portals, drafts,
categories and templates, then other topics. Each subsection lists topics
by the time of the last comment, newest first. The eight subsection links
keep their existing fragment IDs. Topic titles are fourth-level headings.
Spacing separates the groups without panel borders or tinted backgrounds.
An empty group keeps its heading and a missing archive shows a single notice.

On `/#reviews`, show a new nomination's heading, metadata and article
introduction together. Native HTML, reader updates and Vue keep displaying
the completed cards while a public article's original text is pending.
Confirmed empty leads and subjects without an eligible public article
can still show their review metadata. The saved nomination remains
available to project activity, discussion matching and `/api/dashboard`
throughout. Discussion openings have their own source and timing.

On both pages, opening excerpts use the same plain text in native HTML,
reader updates and Vue. A named external link keeps its label. When the
browser would supply a number, the excerpt shows it in brackets, counted
from the start of that comment. For example, `（例子）`, `（[1]）` and
`（[2]）` remain readable without including the destination URLs.

On the dashboard and discussion archive, show the review link when
applicable, then the opening time, last comment time, participant count
and comment count, in that order. In English and both Chinese scripts,
put each value after its label and a colon. Omit missing facts independently.

Only the elapsed time after the colon has a dotted underline and opens
the popover with the precise time, elapsed time and available author.
It works with a click, tap or keyboard and also on hover or focus with
scripts. When a comment target is known, the **Last comment** label links
to it separately and keeps its ordinary wiki title. Native pages, reader
updates and Vue use the same observations and localized labels.

[Reader updates](../../src/webservice/public_html/observations.js) request
`/` or `/discussions/` with exactly one `locale` from `en`, `zh`,
`zh-hans`, `zh-hant`, `zh-tw`, `zh-hk`, `zh-mo`, `zh-sg` or `zh-my` and
`Accept: application/vnd.aranami.observations+json`. Schema 1 contains
`generation`, `path`, `locale` and `html`. A matching ETag returns
304. The client checks after 30 seconds, waits 60 seconds after an
unchanged response and backs off to 120 seconds on errors. It pauses
when hidden or offline and defers replacement while the reader interacts
with content. Both contents menus and the main region change together.

[Live status](../../src/webservice/live.py) uses a separate schema 1
envelope with `type=status`, `instance`, `sequence`, `store_id`,
`revision`, `observed_at`, `html` and optional `updates`. Compare sequences
within an instance. Each connection retains only the newest pending
snapshot. The monitor [client](../../src/webservice/public_html/live.js)
refreshes status regions, leaving paged history in place. It falls back
to conditional HTTP with `If-None-Match` and accepts 304.

The socket accepts an optional `lang` and optional `previous` of `none`
or 64 lowercase hexadecimal characters. A supplied Origin must match the
host and scheme, including Toolforge TLS termination. The limit is 16
clients. Only a text `{"type":"ping"}` is accepted from a client, with
a 512-byte message limit. Idle connections receive 15 second heartbeats.
An `unavailable` frame with `error=status_unavailable` indicates a failed
read. Keep the last valid view while waiting for recovery.

## Read archived newsletters

The Tools menu links to the chronological index. Display each issue on
one line when space permits. Separate the month from the inline section
list with a dash. Allow long entries to wrap on small screens. Issue
titles open their own page. Each section title goes to a stable fragment.
Both levels also link to the English source. Credit English Wikipedia
contributors, identify the translation model, link the license and retain
original link destinations, including those in interviews. Preserve the
index's publication notes. Omit routine statistics, promotion lists and
Main Page roundups. Skip empty sections and issues.

Use the site's three interface languages. The translation is Chinese,
with Traditional Chinese as the reading text in the English interface.
Read the [uploaded archive](../data/storage.md#english-newsletter-translations)
independently of report generations. Only listed dates are selectable.
Use the usual request limits, at most five query fields, and no extra
filters. A missing or damaged archive gives a localized 503. A malformed
date returns 404 even when the archive is unavailable. Render without
JavaScript, wiki requests or translation services. Check
each edition's links, the localized navigation, invalid dates, and direct
fragment navigation in narrow and wide layouts.

## Write interface messages

Follow the [Codex voice and tone guide](https://doc.wikimedia.org/codex/latest/style-guide/voice-and-tone.html)
in English, Simplified Chinese and Traditional Chinese. Name the object
of an action when the control might be ambiguous. Use the same label in
the control and in any instructions that refer to it.

Distinguish a search with no matches from missing data or a failed
request. Explain what failed and how to recover when a next step is
available. Keep technical details that affect the reader's interpretation,
such as date boundaries, units and contribution thresholds. Preserve the
same placeholders and meaning across languages.

## Distinguish links from actions

Follow the [Codex guidance on links and buttons](https://doc.wikimedia.org/codex/latest/style-guide/using-links-and-buttons.html)
and its [design principles](https://doc.wikimedia.org/codex/latest/style-guide/design-principles-overview.html).
Keep destinations as links with visible hover and keyboard feedback.
In Checks, the manual edit link uses a neutral, white Codex button
with an external link icon and a localized hint that it opens a new
tab. A prepared repair retains its progressive action.

Project list repairs use the same server-rendered table and details
in native and Vue views. Keep the date and subsection controls next
to their own action in the details. These values stay local to the
dialog until the reader requests a preview. Do not add them to the
page URL or hand them to another row's action.

In the Article List overview, show the four named coverage buttons once
their dialog is ready. Enter and Space open the selected details. Closing
the dialog returns focus to the same button. Keep the counts and ordinary
article and contributor links available independently of these buttons.

## Use the page navigation

Keep the masthead at the top of the viewport while the page scrolls, in
native and Vue views at all supported widths. Keep its menus reachable
and the desktop contents below it. Leave room below the masthead for
fragment targets and the skip link destination. The **Page top** link
in Contents returns to the start of the document.

## Copy a heading link

The page title and eligible section headings follow the
[Codex examples](https://doc.wikimedia.org/codex/latest/components/demos/card.html#examples).
A filter accordion's summary opens or closes the controls. Omit the
heading link from that summary in native and Vue views.
The `#` sits in the leading gutter, 0.87 em before the first line when
space permits. It inherits the heading size and line height. Hovering the
heading or focusing its link reveals it without moving the text. The
current fragment alone does not reveal it. On touch screens it stays
visible. When a browser switches input modes, use the currently reported
hover and pointer capabilities after the change. In the single-column
layout, reserve equal margins on both sides
of the main content with enough space for the link on the leading side.

Activating a section link navigates to its fragment and copies the
Toolforge wikilink. The page title copies a link to the current page.
Both omit the language choice from the copied link. Show brief feedback
after copying and offer selected text if the clipboard is unavailable.
Keep modified clicks and the link's context menu native.

On Checks, both contents menus follow the displayed check headings,
including the selected category on a full worklist and the talk-page
title on a complete comparison. Keep the existing
underscores in section IDs such as `consistency_history`. The menus
identify the targeted section even when the link opens a finding inside
it. The link beside a finding's title targets its details dialog. Keep
the current filters and page in copied links after in-place navigation.
Changing languages preserves a valid Checks fragment. No new request
fields or cache keys are required.

## Check accessibility after changes

Compare the native and Vue output in all three interface languages.
Test the skip link, mobile and desktop contents, menu dismissal, dialog
focus return, heading links, table captions and keyboard scrolling.
Keep normal links and GET forms usable without scripts. Give progress,
copy outcomes and failed loads accessible status messages. Verify that
paging and background updates preserve focus and the reader's position.
The [Chromium checks](../../tests/toolforge/check_interface.cjs) exercise
widths from 320 to 1920 pixels. The [HTTP tests](../../tests/toolforge/test_public.py)
and [Node frontend tests](../../tests/toolforge/test_frontend.cjs) cover
request handling independently.
