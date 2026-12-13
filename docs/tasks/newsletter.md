# Preparing a quarterly newsletter

Aranami prepares Chinese wikitext for editors. The daily job saves facts
and figures locally. Editors own the issue pages, uploads and publication
record. Get explicit maintainer authorization before any live change.
See [Reviewing newsletter drafts](../webservice/newsletter.md) for the
preview, copy controls and final checks.

## Which issues refresh

An [issue](../../src/shared/newsletter.py) takes its name from its
publication month. January, April, July and October cover the preceding
quarter in UTC. For example, `2027-01` covers October through December
2026. Its annual feature covers all of 2026 and can start accumulating
facts in January 2026.

The [publication reader](../../src/tasks/zhwiki/newsletter/publication.py)
reads `Module:VGNL/data` on Chinese Wikipedia and retains the exact
revision. It accepts a literal Lua table and never executes Lua.

| Example record | Effect on collection |
| --- | --- |
| `{id="2027-01", date={2027,1,nil}}` | Refresh once reporting starts. |
| `{id="2027-01", date={2027,1,4}}` | Freeze existing facts as published. |
| `{id="2027-01", date={-2027,1,nil}}` | Cancel collection for the issue. |

A complete date declares publication even if it lies in the future.
Keep the day `nil` while editors need updates. The reader extends the
plan with future quarterly drafts through the following January.
Several drafts can be active together. An overdue draft keeps refreshing
with its reporting period capped at the original end.

Publication preserves the latest saved facts. If an issue was already
published when collection began, Aranami cannot reconstruct its drafts.
For issues from `2027-01`, the
[public archive](../../src/data/newsletter/publication.py) opens on the
declared publication date and closes on the first anniversary. The October
2026 draft retired on 23 November 2026. Closing public access leaves dated
captures intact.

## Trace a figure to its source

The [hub](../../src/runtime/services/refresh.py) runs `newsletter-history`
every 15 minutes after project capture. It keeps recognition events from
article talk revisions and current assessments. At 00:00 UTC,
`fetch-newsletter-daily` waits for that history and uses the daily project
observation. Its membership and Replica completion time come from the
same immutable Chinese project snapshot for that midnight boundary.
Hourly retries reuse that snapshot even when a deployment first captures
the live project later in the day. A missing snapshot leaves the last
successful draft available for the next retry.

The [collector](../../src/tasks/zhwiki/newsletter/collection.py) records
source revisions and cutoffs. The report's `observed_at` and each active
issue's `updated_at` retain the daily Replica completion time, including
fractional seconds. The observation date determines the exclusive
`observation_end` within each reporting period. The data date is the
last completed UTC day before it. A complete period can still have
missing evidence.

- **Overview and quality.** Open counts use observed project grades.
  Closed counts require the exact saved boundary. The Did You Know
  (DYK) register and topic page supply separate totals. Talk records
  date promotions, removals, DYK and news. Saved main-page appearances
  supply display history.
- **New articles.** The
  [register reader](../../src/tasks/zhwiki/newsletter/newpages.py)
  reconciles `WikiProject:电子游戏/新进条目` with the annual archive
  `/YYYY年存档`. Blank, missing or conflicting days leave totals unknown.
  Active drafts can reflect register corrections and current grades
  after quarter end. The [keyword report](project-activity.md) screens
  potential entries separately.
- **Awards.** Quarterly gains compare whole points at both boundaries in
  `Module:ACGaward/list`. Fifth-place ties count. New recipients cross
  ten points.
- **Annual review.** Check surviving promotions, contributor credits,
  DYK classifications, edit counts and calendar-year traffic. The current
  cumulative DYK point uses the observation date capped at December 31,
  even when the archive is saved on a later UTC day. The
  [traffic reader](../../src/tasks/zhwiki/newsletter/popularity.py)
  combines saved daily aggregates and retained historical periods. It
  consults older HOT reports for gaps. Check provisional dates before
  quoting a full-year total.

## Diagnose missing or stale drafts

1. Check `newsletter-history` and `fetch-newsletter-daily` in the run
   logs. Duplicate IDs, invalid dates, unsupported Lua and failed source
   requests can stop a refresh. Check the recorded revision before
   proposing a correction.
2. The [observation store](../../src/data/newsletter/observations.py)
   validates and saves each capture before updating
   `data/parsed/newsletter--observations--current.json`. Check the
   issue's own timestamp. Published facts can be older than the file.
3. If the current draft exists but a date is missing, check
   [newsletter-daily](../../src/runtime/reporting/website.py). It reads
   the successful `data/parsed/newsletter.json` report, saves daily facts
   and prepares charts. The [archive](../../src/data/newsletter/archive.py)
   keeps the first valid capture per data date in separate quarterly
   and annual calendars. Scheduled publication uses the saved daily
   observation as `generated_at` in both calendars with full UTC
   precision. The private report retains the acquisition clock separately
   in `attempted_at`. A capture before its source observation is invalid.
   Later corrections can change the current draft. Preserve both
   calendars and their records when investigating a failed check.
4. If a section reads `來源資料暫未取得。`, check source coverage
   and the [layout](../../src/tasks/zhwiki/newsletter/layout.py). When
   the main, quality or announcement page lacks a parsed layout, the
   collector searches the four preceding issues for a supported one.

The [publication tests](../../tests/toolforge/newsletter/test_publication.py)
and [archive tests][archive-tests] cover rollover, freezing and interrupted
writes with local fixtures.

[archive-tests]: ../../tests/toolforge/newsletter/test_newsletter_archive.py
