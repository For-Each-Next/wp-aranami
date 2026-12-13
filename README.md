# Aranami

Aranami (荒波, “rough waves”) runs on Toolforge and provides project reports,
consistency checks, and newsletter drafts for
[WikiProject Video games on Chinese Wikipedia][project].

## Results

| Page | What it shows |
|---|---|
| [Dashboard][dashboard] | Current content reviews, active discussions, popular articles, and recent or upcoming main-page appearances. |
| [Discussions][discussions] | Active project-talk topics from the past 28 days, grouped by project, article, and other pages. |
| [Project articles][article-list] and [English Wikipedia articles][article-list-enwiki] | Article directories, assessment and contribution statistics, and saved revision details for each wiki's Video games project. |
| [High-quality articles][quality-history] and [High-quality English Wikipedia articles][quality-history-enwiki] | Current high-quality articles and lists, annual recognition totals, and source-linked events. |
| [Cross-language badges][badges] | Video game topics with Wikipedia badges across languages and Chinese project assessments. |
| [Maintenance checks][checks] | Metadata findings and quarterly update hints. The linked Tampermonkey script prepares talk-header repairs for manual diff review. |
| [Newsletter drafts][newsletter] | Copyable quarterly wikitext and a separate January annual review for manual publication. |
| [Operational status][monitor] and [Logs][logs] | Service and job status, Wikipedia report results, next scheduled checks, and execution details. |
| [Saved data][data] | Project captures with source links, original metadata, field schemas, and a bounded preview. |

Daily reports share a completed-day observation of project membership and
assessments. Hourly reports can use newer observations. Saved article evidence
and daily Pageviews support later reports and newsletter drafts.

Saved results remain available during source failures and distinguish unknown
observations from observed zeroes. Published and cancelled newsletter issues
retain their saved facts. Delayed drafts can incorporate newer evidence.

## Toolforge schedule

| Job                        | UTC launch                                                                                                                                      | Work                                                                                                                         |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Web service                | Continuous                                                                                                                                      | Serves saved data and generated pages.                                                                                       |
| Update hub                 | Continuous. Reports hourly at :00, article data every five minutes when a worker is free, and historical reconciliation due at 11:00 and 23:00. | Captures the midnight project snapshot, publishes wiki reports, refreshes Article Statistics, and runs Pageviews from 19:00. |
| Data maintenance           | Completeness audit hourly at :38. Article Statistics backfill between checks.                                                                   | Audits saved data, requests supported repairs, and fills remaining article coverage gaps.                                    |
| Article List queries       | On demand                                                                                                                                       | Joins selected articles with current wiki relationships and briefly reuses matching observations.                             |

Daily assessment, newsletter, and PexBot work is due after midnight. The next
hourly pass retries incomplete work for the same day and skips confirmed
results. Reviews and active discussions can update on ten-minute checks when
a worker is free after the midnight hour. Yesterday's Pageviews become
eligible at 19:00 UTC. See the
[Toolforge operations guide](docs/administration.md#register-toolforge-services).

## Build and verify

Use Python 3.15 with uv and Node.js 26.12.1 or later. Run these commands from
the repository root.

```sh
uv sync --locked --dev
npm ci
npm run verify
```

Run `npm run build:web` to regenerate the browser assets. See the
[development guide](docs/development.md) for offline setup, the
[workflow guide](docs/workflows.md) for report collection, wiki edit review,
and distribution builds, and the [documentation index](docs/README.md) for
operations and saved-data contracts.

## License and credit

Source is licensed under [CC0 1.0 Universal](LICENSE). Upstream content and
bundled assets retain their attributed licenses.

[project]: https://zh.wikipedia.org/wiki/WikiProject:电子游戏
[dashboard]: https://aranami.toolforge.org/
[discussions]: https://aranami.toolforge.org/discussions/
[checks]: https://aranami.toolforge.org/checks/
[article-list]: https://aranami.toolforge.org/article-list/
[article-list-enwiki]: https://aranami.toolforge.org/article-list-enwiki/
[quality-history]: https://aranami.toolforge.org/quality-history/
[quality-history-enwiki]: https://aranami.toolforge.org/quality-history-enwiki/
[badges]: https://aranami.toolforge.org/badges/
[newsletter]: https://aranami.toolforge.org/newsletter/
[monitor]: https://aranami.toolforge.org/monitor/
[logs]: https://aranami.toolforge.org/logs/
[data]: https://aranami.toolforge.org/data/
