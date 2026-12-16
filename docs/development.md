# Development and verification

Use a POSIX shell in the Aranami checkout. The project is a uv virtual
project loaded from `src/`. Its AST tests exercise Python 3.15 lazy
imports. Use the [pinned Python](../.python-version) 3.15.0, uv, Node.js
26.12.1 or newer, npm and Git. The [CI job](../.github/workflows/ci.yml)
selects uv 0.13.10 and a pinned WP browser workflow.

## Prepare the checkout

```sh
uv sync --locked
npm ci
npm run verify
```

The [Python configuration](../pyproject.toml) and
[npm manifest](../package.json) have independent lockfiles. Install
from both. The test and fixture processes need no development wiki,
private database, SSH identity or Pywikibot credentials. Keep the
private tool configuration outside the checkout.

[Verification](../scripts/verify.sh) checks the Python lock and browser
outputs, runs Ruff lint and formatting checks, parses the deployment
shell scripts, runs Python unit, integration and Toolforge fixture tests,
runs the Node tests and builds a dry-run payload. It uses the prepared
environment with `--no-sync` and a default of two Polars threads.

For a focused test, set the same environment and select a suite by
filename. Repeat the full verification after the focused checks.

```sh
export PYTHONPATH=src PYWIKIBOT_NO_USER_CONFIG=2 POLARS_MAX_THREADS=2
uv run --locked --no-sync python -m unittest discover -s tests/unit -p 'test_project_base*.py' -v
uv run --locked --no-sync python -m unittest discover -s tests/integration -p 'test_refresh_pipeline.py' -v
uv run --locked --no-sync python -m unittest discover -s tests/toolforge -p 'test_prepared_pages.py' -v
node --test tests/toolforge/test_frontend.cjs
```

## Inspect pages offline

Start the read-only service with an isolated runtime and a loopback
listener. Visit [the local About page](http://127.0.0.1:8000/about/).
Missing observations exercise empty or unavailable states. Stop the
server with Ctrl+C.

```sh
runtime_dir=$(mktemp -d)
PYTHONPATH=src PYWIKIBOT_NO_USER_CONFIG=2 uv run --locked --no-sync python -m webservice.server --host 127.0.0.1 --port 8000 --runtime "$runtime_dir"
```

For populated examples use the [presentation fixtures](../tests/toolforge/test_presentation.py)
and the [interface runner](../scripts/verify_interface.sh). Set
`ARANAMI_CHROMIUM` to an installed executable if discovery fails.

```sh
npm run build:web
npm run check:web
npm run verify:interface
```

Rebuild after changing browser inputs. Review the generated `app.js`,
`codex.css` and `consistency-repair.user.js` alongside those inputs.
Inspect relevant screenshots under `test-results/aranami-interface/`.
[Frontend development](webservice/frontend.md) explains the rendering
paths and [reproduction](../frontend/README.md) covers the downloadable
source archive.

## Test the owning boundary

Use the [workflow contracts](workflows.md) first. Write Google-style
Python docstrings and use native Polars expressions for table operations.
Ruff targets Python 3.15 with a 79-character line length and a
72-character documentation limit. Check without changing files using
`uv run --locked --no-sync ruff check --no-fix .` and
`uv run --locked --no-sync ruff format --check .`.

- Inject local responses, clocks and temporary storage. Block unexpected
  source calls when testing a reader. An empty payload, a recorded zero,
  a withheld field and a deferred request need separate fixtures.
- Preserve exact wikitext spacing and source revision provenance for
  audited fixtures. Use synthetic hidden data. Never copy restricted
  text, private logs or credentials into tests.
- Exercise actual joins, keys, writer ordering and persisted reads.
  [The integration fixture](../tests/integration/test_refresh_pipeline.py)
  uses independent SQLite databases and delayed SQL clocks to test two
  wikis and Wikidata, same-cycle retries and visibility changes.
- Verify [service budgets and retries](../tests/unit/services/),
  [payload and activation safety](../tests/unit/deployment/) and
  [HTTP and browser behavior](../tests/toolforge/) with local doubles.
  A preview of a real report can still access live sources.

## Pageviews reference cases

[The adapter](../src/shared/sources/pageviews.py) builds paths below
`https://wikimedia.org/api/rest_v1/metrics/pageviews/`. The following
reference cases describe the fixture contract. Keep requests mocked
during verification.

| Source | Interpretation and executable reference |
| --- | --- |
| `aggregate/{project}/all-access/user/hourly/{start}/{end}` | Require all 24 UTC hours with matching metadata, including explicit zeros. [Whole-day fixture](../tests/unit/test_project_pageviews.py) |
| `per-article/{project}/all-access/user/{title}/daily/{start}/{end}` | Encode the raw title. Convert the caller's exclusive stop to an inclusive last date. A 404 supplies no observations. [Article fixtures](../tests/unit/test_pageviews.py) |
| `top/{project}/all-access/{year}/{month}/{day}` | Use a UTC day or `all-days` for a calendar month. Validate up to 1,000 source ranks. Apply [Topviews](https://pageviews.wmcloud.org/topviews/) exclusions before numbering the remaining articles. [Rank fixtures](../tests/toolforge/test_pageviews.py) |

For annual dashboard comparisons read the [published Topviews files](https://gitlab.wikimedia.org/repos/data-engineering/pageviews/-/blob/main/data/topviews/README.md)
through the public GitLab raw file API for
`data/topviews/zh.wikipedia/{year}.json` on `HEAD`. The
[annual dataset](https://phabricator.wikimedia.org/T413393) is a JSON
array of titles, counts and sequential ranks. Verify the project and
year against the URL. For all site lists, limit responses to 1 MiB with
a 10-second timeout and use the same article exclusions. Calendar years
remain unsupported by the Analytics API top-list reader for wiki reports.

The adapter records its 2026-10-18 check of Topviews'
`config/topviews_excludes.yaml`. The filter excludes known namespace
prefixes, main-page spellings and the configured global exception.
Ordinary colon titles can qualify and redirects keep independent
counts. [Pacing tests](../tests/unit/test_pageviews_rate.py) enforce
20 ms between request starts within a process, including retries.

## Package a release

Keep [the reviewed runtime file list](../scripts/toolforge/source-files.json)
and [payload policy](../scripts/toolforge/payload-contract.json) aligned
with the tree. Include added browser build inputs in the nested archive.
The uploader rejects unexpected runtime files, private paths and
symlinks. Review the dry-run inventory and manifest hash as part of
verification.

Use `npm run version:sync -- <rev>` only for an intended WP release
version. It synchronizes Python and npm metadata, lockfiles and browser
outputs. Review and commit those changes before checking a distribution.

```sh
npm run verify:distribution
```

[Distribution verification](../scripts/verify_distribution.sh) requires
a clean checkout. It verifies committed HEAD, runs the interface checks,
unpacks and validates the source archive, then writes `dist/` with
`aranami-source.tar.gz`, the standalone userscript, license, manifest
and checksums. Confirm the recorded version and revision before using
any existing artifact. Packaging ends locally. Follow the
[Toolforge runbook](administration.md) for authorized uploads.
