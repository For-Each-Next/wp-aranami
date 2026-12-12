# Using Aranami

Aranami maintains Wikipedia project reports and provides saved dashboard,
maintenance and newsletter data. Use this guide to inspect or run it on
Toolforge. Local development remains offline; account access and service
replacement are in [Administration](administration.md).

## Project articles

Open **Project articles** to explore assessments, listing dates, article
lengths and contributors. Use the **Filters** accordion to enter titles or
contributor names and choose grades and importance levels. Separate
alternatives with `|`. Select **Search** to apply the filters or **Reset** to
clear the form and select all grades and importance levels. Select a segment
of the creation-year chart to open the matching articles. Directories and
chart results have pagination.

Use **Set advanced condition** to build conditions for creation time, last
edit time, or contributor. Dates use UTC. Select **Set** to return the
condition to the form, then **Search** to apply it.

The main contributor directory counts current articles and lists where a
registered editor supplied over 33% of the eligible content and at least
500 attributed characters in the current revision. Contributor links open the
matching articles and the last-active date links to the account's
contributions. Activity comes from the latest saved public Wiki Replica
observation, refreshed during the hourly idle authorship pass.

Open **Cross-language badges** from the **Article lists** menu. Each row shows a
Wikidata video game topic with its Chinese assessment icon and article link
when available. Check one or more badge types to see how many other Wikipedia
editions have any of those badges. The language codes link to those editions
in order of estimated language users. To find topics recognized in English
or Japanese, check `en` and `ja` in the language picker. Remove a selected
language using its chip or by clearing its checkbox.
The QID opens the Wikidata item.

## Inspect results and logs

The [dashboard](https://aranami.toolforge.org/) shows active reviews and
discussions beside popular articles and homepage appearances. Discussions
with comments in the past seven days appear in newest-comment order.
[Recent discussions](https://aranami.toolforge.org/discussions/) keeps four
weeks of article discussions alongside discussions from other namespaces.

Open [High-quality articles](https://aranami.toolforge.org/quality-history/)
from the dashboard count or the Article lists menu. The page charts
the recorded Article history and links withdrawals to their source revisions.

The Article lists menu also links to
[Project articles](https://aranami.toolforge.org/article-list/) and
[English Wikipedia articles](https://aranami.toolforge.org/article-list-enwiki/).
Browse English articles and their main contributors, or compare their Chinese
counterparts and project grades. Search by either title and combine the
English and Chinese assessment filters. Open
[maintenance checks](https://aranami.toolforge.org/checks/) from Tools to see
issues grouped by type. [Their guide](webservice/maintenance.md) explains the evidence.
The footer's [Operational status](https://aranami.toolforge.org/monitor/) page
shows the deployed version, Web uptime and links to Toolforge status tools.
Its Site reports section lists report destinations, schedules, latest results
and recent executions. Select a result to inspect its action log and
publication details.
[Logs](https://aranami.toolforge.org/logs/)
provides structured activity and downloadable diagnostic segments. A check with
no changed content need not save an edit; missing evidence remains unknown.

As the `aranami` tool account:

```shell
cd /data/project/aranami
toolforge jobs list
toolforge jobs logs aranami-hub
toolforge jobs logs aranami-web
toolforge jobs logs aranami-webservice
tail -n 100 logs/diagnostics/YYYYMMDD.000.log
```

Choose a UTC log date and segment. `state/observability/status.json` retains the
four independent status domains; logs explain their activity. See the [saved-data map](data/storage.md) for project observations,
traffic facts, report results and newsletter archives. Read these through data APIs rather than editing them.

## Routine names and UTC triggers

The table gives source boundaries and earliest eligibility. The hub dispatches
due reports. Data maintenance runs its own UTC schedule.
[Job launch plan](administration.md#register-toolforge-services)

| Identifier | UTC trigger | Result |
|---|---|---|
| `project-data` collection | Every hour :00; daily at 00:00:00 | Shared page lists, replica revision IDs and categories; complete daily snapshots |
| `assessment_log` | Daily idle after 00:00 | Adjacent saved assessment differences |
| `dyks` | Hourly :00, deferred | Revision-aware completed DYK entries, nominees and statistics |
| `new_pages` | Idle after 00:00; hourly retries while behind | Keyword-selected creations and redirect conversions |
| `assessment_lists` | Daily idle after 00:00 | Quality and project-review lists |
| `enwp_key_articles` | Daily idle after 00:00 | English importance/quality comparisons |
| `pageviews` | 19:00 normally; hourly :00 retries while behind | Project and task-force rankings from verified traffic |
| `pexbot` | Daily idle after 00:00 | Delegated maintenance refresh requests |
| Newsletter collection | Daily idle after 00:00, due retries | Updated saved facts for eligible unpublished drafts |
| Article data | Every five minutes when a worker is available | Current article and talk revision text, assessment dates, prose counts, authorship, and saved Article Statistics |
| Talk history reconciliation | Due at 11:00 and 23:00 | Rechecks prior revision inventory and visibility, then resumes incomplete batches on subsequent polls |
| Website collection | Every hour :00 | Saved reviews, showcases and maintenance data |
| Cross-language badges | Daily after project inputs, with hourly retries | Saved Wikipedia sitelinks and badges for Wikidata video game topics |
| Data maintenance | Completeness audit at :38 hourly | Saved data coverage and repair requests, with article backfill between checks |

Use the report names with `run_once(tasks=...)`. Scheduled reports run as
their inputs commit. Midnight reports use the daily observation. Later
hours share current-hour Parquet. Article data uses fresh replica observations
and pauses through the midnight collection window. PexBot skips reports it
updated within the preceding 24 hours.

Each filename names the completed UTC day, captured at the next midnight.
Every file comes from a fresh full query. Missed dates stay missing; actual
query time is recorded separately from midnight.

Pageviews uses titles, classes, importance and task-force flags from the saved
closing observation for its report date, even on delayed retries. For example,
November 2 traffic uses `20261102.parquet`, captured at November 3 midnight.
Missing historical files block the report. Acquisition and calculation require
source readiness from 19:00 UTC, including catch-up.
Each report batch fetches the full required daily history so corrections to
earlier counts reach the rankings. Detailed daily observations are saved
independently of wiki publication and can be reused by other consumers.

## Preview selected routines

Submit a one-off Toolforge job using the pinned runtime launcher:

```shell
toolforge jobs run aranami-preview --image python3.13 --no-filelog --mount=all \
  --command 'tool_dir=/data/project/aranami; set -eu; . "$tool_dir/app/scripts/toolforge/runtime-env.sh"; export PYWIKIBOT_DIR="$tool_dir"; exec "$runtime_python" -c "from runtime import run_once; run_once(dry=True, tasks=[\"new_pages\", \"pageviews\"])"'
toolforge jobs logs aranami-preview
```

Previews can read existing production snapshots and save their results under
`dry-run/`. A live run is required to advance production datasets, publication
baselines or completion status, or to request a PexBot refresh. Inspect
summaries and exact `.wikitext` proposals, then delete the completed job
definition before reuse.

## Run an immediate update

When that routine is idle, use the same one-off pattern with
`run_once(dry=False, tasks=["assessment_lists"])`. This authorizes live wiki
publication. The public API is
`run_once(date=None, dry=False, tasks=None, clear_cache=False)`. Use `tasks=None`
to select all routines. `date` anchors the report period. Project membership
comes from the required saved observation, and Pageviews readiness uses the
actual UTC invocation time. Normal startup and immediate work preserve recurring
schedules. Reserve cache clearing for deliberate revalidation.

## Managed report settings

Generated ranges are paired comments, for example:

```wikitext
<!-- aranami begin="assessment-log" days="30" -->
...generated history...
<!-- aranami end="assessment-log" -->
```

New pages uses `new-pages` and retains the previous calendar month by default;
`days` can override that window. Traffic uses `page_views` and
`history-days="800"`, plus `<!-- report date YYYY-MM-DD -->`. Missing,
duplicate, reversed or ambiguous required markers prevent publication. Preserve
attributes and text outside ranges; keep functional section tags outside them.
Creating initial markers or historical backfills is separate wiki maintenance.

Assessment changes compare page IDs and retain the last observed titles of
departing pages. Only adjacent unchanged snapshots may record `無變更`.
DYK charts require `dyk`, `dykn`, `dyk-chart-x` and `dyk-chart-y` ranges with
comma-space CSV chart values.

## Prepare a newsletter

Open [Newsletter drafts](https://aranami.toolforge.org/newsletter/) for
quarterly wikitext and January's separate annual feature. Use the
[newsletter editorial skill](../.agents/skills/aranami-newsletter-editorial/SKILL.md)
to choose a saved date, review the evidence and prepare the draft for handoff.
The [drafts guide](webservice/newsletter.md) covers the page controls and
archives. [Newsletter collection](tasks/newsletter.md) explains source history.
