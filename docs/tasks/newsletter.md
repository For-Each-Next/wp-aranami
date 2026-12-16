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

## Link each draft to its source

The first draft `mbox` links to the selected issue and its own heading.
Use `[{{fullurl:toolforge:aranami/newsletter/|issue=2027-01#newsletter-heading-4}} 此處]`
for the January 2027 feature. Passing the query separately keeps the
question mark out of the encoded interwiki path. Replace a previously
generated notice when reusing a layout. Preserve the other banner text,
authored links and later notices.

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
  supply display history and evidence for recent deaths.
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

## Check the announcements

For each dated news entry, match the title and UTC display date to
the earliest saved display revision on that day. Use the **Recent
deaths** label only when that revision's saved source is
`Template:Itn/Recentdeaths`. A confirmed appearance there also qualifies
without a separate talk-page notice. List the article once per day.
The date and label share one link, for example
`* [[:麻枝准]]<small>（[[:Special:PermanentLink/12345|12月16日最近逝世]]）</small>`.
Keep ordinary news dates unchanged. When snapshots overlap, prefer a
confirmed appearance over a display already in progress at the start
of a window. Keep the date type, article link and revision together
from the same record. A carry-in alone cannot establish a first date
or add a permanent link to a talk-page notice.

Before selecting the first display, check each bulletin revision
from the dashboard cache, the homepage ledger and earlier drafts.
Exclude withdrawn revisions and their source links from the new draft.
A surviving talk-page notice can still supply an unlinked date.
Keep the original dated captures unchanged.

The [open preview](../webservice/newsletter.md) may supplement the
daily draft with today's confirmed recent deaths. Its supplemental
date belongs only to the news introduction. During the next daily
collection the completed UTC day becomes eligible for retained news.

Quarterly and annual introductions use the same cutoff badge followed
by two spaces. Use `{{Badge|來源資料暫未取得。}}` for unavailable
anniversary coverage. A quarterly cutoff requires a known, incomplete
period. When reusing an announcement layout, recognize generated
`{{Badge}}` and legacy `{{Memo|…|inline:info}}` notices in their
managed positions. Keep editors' notices and comments intact.

## Edit the January feature

The [annual renderer](../../src/updater/services/newsletter_editorial.py)
follows the [January 2027 draft](https://zh.wikipedia.org/w/index.php?oldid=96111751).
The banner links to the selected January issue's feature. Editors supply
the introduction, credits, community honors and personal reflections.

Each provisional lead or caption starts with an inline date such as
`{{Badge|截至2026年12月14日}}`. The default is the last completed UTC
day. Article growth uses the overview observation, cumulative DYK uses
its last plotted point and annual traffic uses its own inclusive end.
Keep the same cutoff in both versions of a caption. Use
`{{Badge|截止日期待補}}` for an unknown cutoff and omit the badge for
final figures. Keep the individual listing dates in `<!-- MMDD -->`
comments.

Give each replaceable chart two adjacent lines. The first contains
only `<!-- {{File2|…}} -->`. The second holds the entire chart, including
any `{{Image frame}}` wrapper and caption. Use this format for the quality
history, cumulative DYK and current quality distribution. Older quality
distributions already use a single active `{{File2}}` line.

Summarize new and promoted articles and their year-on-year change in
one sentence. Follow the grade lists with the main contributors.
Write each table header on its own line with `scope="col"` and start
each data cell on a new line. Center rank numbers and share a rank cell
across tied rows. Keep each editor's dated entries in a collapsible list.
The annual promotion chart combines featured articles and featured
lists under `典特级` in wikitext and the Simplified Chinese PNG, and
`典特級` in both Traditional Chinese PNGs.
Pair the Start and C shares and compare B counts using the saved
distributions. Leave explanations of changes to the editors. Introduce
monthly leaders and both annual top 25 lists separately. Use
`{{Badge|N|good}}` in the award list introduction and next to each
verified first scorer, directly after `</small>` without a space.
Keep these green badges when the year closes.
Omit the key when there are no first scorers to mark.

In a nonempty annual DYK list, both `遊戲作品` and `角色與元素` have
separate `其他` and `待分類` bullets even when empty. Reserve `其他`
for explicit editorial placements. Put known games without a matching
release period and characters without a subgroup in their respective
`待分類` bullets. Count each title once in its parent. Titles with
no known subject stay in the top-level `待分類` list.

When reading the feature, keep links on either parent or its `待分類`
line within that parent. Accept the Simplified Chinese spellings
`游戏作品`, `角色与元素` and `待分类` as well. Merge a saved `待分类`
character subgroup into the same pending list when rendering an older
snapshot. Store pending game placements as
`game_unclassified` and pending characters as `characters_and_elements`
without a subgroup. Preserve named character groups and explicit game
periods. A top-level `待分類` entry remains eligible for automatic
classification.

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
5. If a saved annual draft opens without its figure downloads, check
   the [chart cache](../../src/webservice/newsletter_charts.py) for that
   date. A renderer or font change can give the same facts a new cache
   key. The latest draft can have downloads while older dates lack them.
   With [backfill authorization](../administration.md), prepare only the
   approved dates from their saved annual records. Keep the original
   records and verify their hashes afterward. For each figure supported
   by the day's facts, check the PNG, plotting source and file description
   in all three language variants on the dated draft.

The [publication tests](../../tests/toolforge/newsletter/test_publication.py)
and [archive tests][archive-tests] cover rollover, freezing and interrupted
writes with local fixtures.

[archive-tests]: ../../tests/toolforge/newsletter/test_newsletter_archive.py
