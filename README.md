# Aranami

Aranami follows the Video games WikiProjects on Chinese and English
Wikipedia. The [public dashboard](https://aranami.toolforge.org/) brings
together discussions, reviews, article histories, maintenance checks and
newsletter drafts. Scheduled workers also maintain selected reports on
Chinese Wikipedia.

## Start with a question

| What would you like to do? | Where to look |
| --- | --- |
| Find open reviews and recent project activity | [Dashboard](https://aranami.toolforge.org/) and [discussions](https://aranami.toolforge.org/discussions/) |
| Compare article grades, dates, contributors or traffic | [Article List](https://aranami.toolforge.org/article-list/) and [how to read the results](docs/webservice/quality-analysis.md) |
| Investigate a banner or listing mismatch | [Checks](https://aranami.toolforge.org/checks/) and [review instructions](docs/webservice/maintenance.md) |
| Prepare an issue for human review | [Newsletter](https://aranami.toolforge.org/newsletter/) and [editor guide](docs/webservice/newsletter.md) |
| Check a report's source date or see why an update is late | [Monitor](https://aranami.toolforge.org/monitor/), [logs](https://aranami.toolforge.org/logs/) and [refresh schedule](docs/refresh.md) |

The website reads saved observations. Opening a page leaves collection
and wiki publication to the workers. Check the source time and coverage
on each result. A new project capture can coexist with older traffic,
partial history or unavailable authorship. Suggested repairs open a
Wikipedia diff for an editor to review.

## Work locally

Use this product's checkout, Python 3.15.0, uv, Node.js 26.12.1 or later
and npm. Install the locked dependencies and run the offline checks.

```sh
uv sync --locked
npm ci
npm run verify
```

[Development](docs/development.md) covers the local server, Chromium
fixtures and distribution checks. The [documentation index](docs/README.md)
also links to the [architecture](docs/architecture.md), [on-wiki reports](docs/tasks/project-activity.md)
and [Toolforge runbook](docs/administration.md). Reserve live operations
for explicitly authorized maintainers. The Python report entry points
default to live publication.

## Reuse and credit

Aranami's original work is released under [CC0 1.0](LICENSE). Keep the
[separate credits and licenses](docs/webservice/branding.md) for wiki
content, artwork, fonts, Codex, Vue and OpenCC with their materials.
The [frontend source download](https://aranami.toolforge.org/aranami-frontend-source.tar.gz)
includes build inputs, instructions and output checksums for the served
release. [Source repository](https://github.com/For-Each-Next/wp-aranami)
