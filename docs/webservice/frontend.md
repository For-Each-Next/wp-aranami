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
  [userscript source](../../frontend/consistency-repair.js), then run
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
- Four buffered requests can occupy the ASGI delivery slots at once for
  pages other than logs and for status, dashboard, repair and live JSON.
  ASGI sends bodies in chunks of at most 64 KiB. Log downloads stream a
  fixed length measured at open time.
- Dynamic responses default to `no-store`. The [HTTP policy](../../src/webservice/http.py)
  restricts scripts, styles, forms and page images to the same origin,
  prevents framing and permits the Toolforge status socket. Ordinary
  buffered bodies of at least 1024 bytes can use negotiated gzip.
  Assets use ETags. A matching `?v=<sha256>` permits one year of immutable
  caching. Unversioned static files require revalidation. Node can also
  serve a verified previous digest of `app.js` and `codex.css`.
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
[app.jsx](../../frontend/app.jsx) validates the schema and page, renders
off the document, swaps in the successful view, restores the hash target
and loads enhancements. Only paths marked by the server become authored
HTML through [rendering.js](../../frontend/rendering.js). Keep wiki text
and user input escaped. A loading failure leaves a localized error.
Retry with `render=html` to inspect the server response.

## Page routes

| Path | Selection and result |
| --- | --- |
| `/`, `/discussions/` | Dashboard and recent discussion archive. Native pages support conditional reader updates below. |
| `/article-list/` | Saved Chinese project analysis. `all_grades=1` is the default, `0` selects high-quality grades. Missing presets show an unavailable view. Legacy `/quality-authorship/` and accepted `listing_authors` selections redirect with 301. |
| `/article-list-enwiki/` | Native English project directory. Use title `q`, `author`, `contribution-role`, `creator_only`, `expression`, `year`, `grade`, `importance` or repeated `cell` selections. See the [form parser](../../src/webservice/enwiki_articles.py) for flags and sort fields. |
| `/quality-history/`, `/quality-history-enwiki/` | Independent event and current-article tables. Events use `grade`, `view` (added or removed), `date_from`, `date_to`, `article`, `year`, `sort`, `order`, `page` and `size`. The current list uses `title`, `article_grade`, `workgroup`, `listed_from`, `listed_to`, `article_page` and `article_size`. |
| `/badges/` | Repeat `badge` with [badge QIDs](../../src/shared/wiki_badges.py), `edition` with language codes and `zh_status` with project grades, `Other`, `NoBanner` or `Missing`. Omitted badges select all, `badge=none` alone selects none. |
| `/checks/` | [Maintenance filters, worklists, comparison and repair responses](maintenance.md). |
| `/newsletter/` | [Newsletter drafts](newsletter.md) by `issue=YYYY-MM` and optional `date=YYYY-MM-DD`. The alternative `feature_date` applies to January issues. Out-of-period selections return 400 and retired issues return 404. |
| `/newsletter/charts/{generation}/{name}`, `/newsletter/charts/{name}` | Follow generated links. The [chart registry](../../src/webservice/newsletter_charts.py) limits names to published chart images, plotting source, file-page text, legacy files and specific fonts or notices. |
| `/monitor/` | UTC report history, `page` starting at 1 and `size` of 10, 20 or 50. Select one configured `report` or one 32-digit lowercase hexadecimal `run_id` for details. Invalid combinations return 400 and missing details return 404. |
| `/logs/`, `/data/` | Activity and saved Parquet previews described below. |
| `/about/` | Contact and [credits, license and artwork routes](branding.md). |

Article, history, badge and dataset pagers offer 10, 20, 50 or 100 rows
and default to ten. See [article analysis](quality-analysis.md) for the
meaning of each measure and the search controls.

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
  An Accept header beginning with `text/html` requests a native detail
  or table where available. A bad regular expression can return 422 with
  `regex_error`. A busy directory or preview can return 429.
- `/article-list/assessment-history/{locale}/{page_id}.json` takes a
  positive signed 64-bit subject ID and no query. It returns grade
  `spans`, `colors`, `labels` and available edit and prose trends.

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

[Reader updates](../../src/webservice/public_html/observations.js) request
`/` or `/discussions/` with exactly one `locale` from `en`, `zh`,
`zh-hans`, `zh-hant`, `zh-tw` or `zh-hk` and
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
