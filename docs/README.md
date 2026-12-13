# Aranami documentation

## Readers and editors

- [Using Aranami](usage.md) introduces the dashboard, navigation, language
  choices and saved data.
- [Article lists and quality history](webservice/quality-analysis.md)
  explains article selection, filters, charts and coverage.
- [Maintenance checks](webservice/maintenance.md) follows the evidence
  from a discrepancy to a proposed Wikipedia diff.
- [Newsletter workspace](webservice/newsletter.md) covers reviewing a
  draft, copying wikitext and handling figures.
- [Project activity and wiki reports](tasks/project-activity.md) connects
  reviews, traffic and assessments to their destinations.

## Data and services

- [Architecture](architecture.md) maps the six Python packages to their
  responsibilities and traces data from sources to readers.
- [Refresh schedule](refresh.md) explains the UTC clock, dependencies,
  partial progress, retries and completeness audit.
- [Storage](data/storage.md) and [caches](data/caching.md) describe
  schemas, ownership, retention and invalidation.
- [Project revision archive](data/project-revision-mirror.md) covers
  private database selection, collection and recovery.
- [Assessments](data/assessments.md) explains grades, chronology,
  revision evidence and how contributor estimates are derived.
- [Newsletter production](tasks/newsletter.md) follows issue selection,
  source dates, layout and publication evidence.
- [Web interface](webservice/frontend.md) covers the read API,
  representations, browser behavior and verification.
- [Branding and credits](webservice/branding.md) identifies assets,
  licenses and attribution requirements.

## Contributors and operators

- [Engineering workflows](workflows.md) locates the contracts to update
  for each kind of change.
- [Development](development.md) covers installation, local fixtures,
  tests and packaging. The [frontend build guide](../frontend/README.md)
  also ships in the browser source archive.
- [Toolforge administration](administration.md) covers source promotion,
  service definitions, troubleshooting, rollback and retirement.
