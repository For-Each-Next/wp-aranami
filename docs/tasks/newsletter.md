# Preparing a quarterly newsletter

Aranami prepares Chinese wikitext for editors. The daily job saves facts
locally. Editors own the issue pages and publication record. Get
explicit maintainer authorization before any live change.
See [Reviewing newsletter drafts](../webservice/newsletter.md) for the
preview, copy controls and final checks.

## Which issues refresh

An [issue](../../src/shared/newsletter.py) takes its name from its
publication month. January, April, July and October cover the preceding
quarter in UTC. For example, `2027-01` covers October through December
2026. Its annual feature covers all of 2026 and can start accumulating
facts in January 2026.

The [publication reader](../../src/tasks/zhwiki/newsletter/publication.py)
reads [Module:PJ:VG/NL/data](https://zh.wikipedia.org/wiki/Module:PJ:VG/NL/data)
on Chinese Wikipedia and retains the exact revision. Saved observations
from before the [page move](https://zh.wikipedia.org/wiki/Special:Log?logid=17257757)
keep their original `Module:VGNL/data` label. The reader accepts a
literal Lua table and never executes Lua.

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
- **New articles.** On every active refresh, select current nonredirect
  mainspace articles and lists in the Chinese Article List's all-grade
  scope. Count each page ID once by the UTC time of its first surviving
  revision. For the January 2027 issue, the window starts on 1 October
  2026 and ends just before 1 January 2027. Clip it to completed days.
  A rename keeps the page identity. Deletion or leaving the project
  removes the page, and a later addition can bring in an earlier
  creation from the same quarter. Recompute the monthly lines, grade
  chart, quarter total and annual quarterly counts from the same daily
  observation, including current grades, until the issue freezes.
  Count only an observed unassessed grade as unassessed. Treat missing
  creation evidence as unavailable. The [keyword report](project-activity.md)
  continues to screen potential entries separately.
- **Awards.** Quarterly gains compare whole points at both boundaries in
  `Module:ACGaward/list`. Fifth-place ties count. New recipients cross
  ten points. Display the cumulative score in both rankings as
  `（累計586分）` after the period score.
- **Annual review.** Check surviving promotions, contributor credits,
  DYK classifications, edit counts and calendar-year traffic. The DYK
  chart counts dated appearances of current project members before the
  annual cutoff. Each appearance of a page on a different date counts,
  even within a year. Collapse duplicate notices for the same page and
  day. Use page ID where available, otherwise the article title. The
  prose and classified list still count distinct titles. The
  [traffic reader](../../src/tasks/zhwiki/newsletter/popularity.py)
  combines saved daily aggregates and retained historical periods. It
  consults older HOT reports for gaps. Check provisional dates before
  quoting a full-year total.

## Check the main page

Keep the verified issue layout, navigation, links and authored content.
Render signed overview changes in a `span` with relative font size,
a skin-aware text color and a fallback. Read both legacy `small` and
updated `span` delimiters, including on archived drafts. Keep unknown
and unchanged comparisons blank. Use the available width up to 750px.
Keep the original `#ccf7e6` masthead on its own `skin-invert` layer.
Restore that layer in drafts with the former generated translucent
masthead. Leave custom colors alone. The skin controls the text and
links. Check the masthead, links, columns and deltas on Vector
2022, legacy Vector, Minerva, Timeless and MonoBook with light and dark
backgrounds.

## Check the announcements

In the homepage introductions, join the quoted column names with
`、`. Use `「典範條目（特色列表）」、「優良條目」栏目` for recognized
content and `「新聞動態」、「歷史上的今天」、「動態熱門」栏目` for the
combined list. Refer to the new article recommendation column as
`「你知道吗？」栏目`.

The three homepage lists show each article once. Order the articles
and their column groups by the first UTC display date in each.
Within a column group, join dates in order with `、`. Join different
column groups with `，`. Link each date to its own verified display and
append the Traditional Chinese column name immediately after the dates.
Keep schedule markers outside the link and leave estimates as text.
Accept earlier date and quotation formats when reusing a source layout.

In `新條目推薦`, join each article's dates with `、` and place the
archive link on the first displayed occurrence of each date.

In `典優內容`, append the article or list grade directly after its dates,
as in `[[:Wikipedia:典范条目/2026年10月13日|10月13日]]典範條目`.
In `古今风云`, mix news, anniversaries and daily popular entries. Use a
shared cutoff and flag incomplete source coverage before the
introduction. Fold older sections into the combined list when reusing
a layout. Keep their editorial notes and accept the Traditional heading.

Collect `動態熱門` from the exact public revisions of `Template:Uptrends`
for the elapsed quarter. Match the displayed links to the daily project
membership and keep the first verified template revision for each title
and UTC display day. Use the revision's publication date on the homepage.
The comment inside the template dates the underlying traffic report.
Match that traffic date and article to the most recent public revision
of `Wikipedia:动态热门` available when the template appeared. Link to
that ranking revision. Keep the displayed date as text when its ranking
revision is unavailable. Reuse prior matching evidence on a failed read.

For each dated news entry, match the title and UTC display date to
the earliest saved display revision on that day. Use the **Recent
deaths** label only when that revision's saved source is
`Template:Itn/Recentdeaths`. A confirmed appearance there also qualifies
without a separate talk-page notice. Retain one appearance per title
and day. Use `[[:Special:PermanentLink/12345|12月16日]]新聞動態·最近逝世`
for a verified recent death and `新聞動態` for ordinary news. When
snapshots overlap, prefer a confirmed appearance over a display already
in progress at the start of a window. Keep the date type, article link
and revision together from the same record. A carry-in alone cannot
establish a first date or add a permanent link to a talk-page notice.

Before selecting the first display, check each bulletin revision
from the dashboard cache, the homepage ledger and earlier drafts.
Exclude withdrawn revisions and their source links from the new draft.
A surviving talk-page notice can still supply an unlinked date.
Keep the original dated captures unchanged.

The [open preview](../webservice/newsletter.md) may supplement the
daily draft with today's confirmed recent deaths. Its supplemental
date belongs to the combined introduction. During the next daily
collection the completed UTC day becomes eligible for retained news.

Quarterly and annual introductions use the same cutoff badge followed
by two spaces. A quarterly cutoff requires a known, incomplete period.
For an empty homepage list, put only `* （暫無）` inside the columns.
If a source in the combined list has incomplete coverage, put
`{{Badge|來源資料暫未取得。}}` before the introduction.
When reusing an announcement layout, recognize generated
`{{Badge}}` and legacy `{{Memo|…|inline:info}}` notices in their
managed positions. Keep editors' notices and comments intact.

## Draw the newsletter charts

Editors maintain [the Scribunto module](https://zh.wikipedia.org/wiki/Module:PJ:VG/NL/graph)
on Chinese Wikipedia. Preview it with the generated draft calls.
Keep local module copies and draft calls in a temporary directory
outside the checkout. Aranami only prepares the wikitext. The module uses
`strict`, `Module:Arguments` and `mw.svg` without fetching any data.
Load [Graph's TemplateStyles](https://zh.wikipedia.org/wiki/Module:Graph/style.css)
once per invocation. Place axis numbers, years and stack totals over
the image as HTML that inherits the page text color. Hover or focus a
stack segment, line point or pie slice to highlight it and read its
value. Match these targets to the drawing as it scales. Keep missing
observations out of the targets and respect reduced motion on entry.

Use a maximum pixel width per chart (`600px` or `600`), an optional
`thumb`, `frame` or `frameless` and `left`, `right`, `center` or `none` in the positional arguments.
The chart shrinks to the available width. In very narrow columns the
plot scrolls horizontally to keep year labels legible. Titles and the optional
`caption` are wikitext. Supply JSON objects with nonnegative integer
counts for each observed grade, including separate article and list
grades. The module checks the keys and series, combines grades for
display, assigns colors in project order and reports invalid data to
the editor.

Keep the module, function, width and other positional arguments on the
opening line. Put each named argument on a separate line beginning with
`| `, with a space on both sides of `=`. Keep each JSON object on one
line and place the closing `}}` on a line of its own. In annual
pairs, place each year immediately above its data, newest first.

| Function | Input and result |
| --- | --- |
| `promotions` | `data` contains ordered `years` and equally long series for observed grades such as `FA`, `FL`, `A`, `AL`, `GA` and `Bplus`. The module sums equivalent article and list grades year by year and shows each stack's total. Use solid fills without outlines and include only active groups in the legend. |
| `annual_trends` | `data` contains ordered `years`, `dyk` appearances and `articles` created. Use the same centered, unframed 600px chart and heading above the plot as `promotions`. Space year labels evenly back from the last year with at most six intervals. The left axis counts appearances, with 100 aligned to 500 articles on the right. A missing point is `false` and breaks the line. |
| `annual_quality` | Use `year1` and `data1`, and optionally `year2` and `data2`. Each year supplies its own heading and cumulative legend. Use counts keyed by grade, for example `{"FA":30,"FL":6,"GA":215}`. Group `FA`, `FL`, `A` and `AL` as 秀逸 with the FA color, and `GA` and `Bplus` as 良質 with the GA color. Explain both groups with `{{tooltip}}` in the legends. The other grades still combine equivalent article and list levels. Each pie and right legend share at most 400px and inherit the body font size and line spacing. |
| `new_articles` | Use `data` for a single quarterly grade object. Keep featured articles and featured lists visible as separate entries. Combine the other equivalent article and list grades as in the monthly prose. Show grade, article count and slice share, with whole percentages in the legend, slices and tooltips. |

Label slices of at least 8% with their own share. Show one decimal place
in the annual report. Its legend sums counts from the highest group down
and uses each year's own total, as in `良質 222 <small>累積2.0%</small>`.
The quarterly legend uses small text for slice shares, as in
`初級 38篇 <small>45%</small>`.
Set `legend=right` or `bottom` and optionally use
`format=$label $value篇 <small>$percent</small>`.
Counts have thousands separators. Use `<1%` or `<0.1%` for a positive
share that would round to zero. Previously copied `class_count` calls
continue to use their original titles and legend settings.

Check the chart colors against the Chinese project assessment profile.
Annual and quarterly charts use the `newsletter_annual` and
`newsletter_new_pages` variants respectively, falling back to the
grade's standard color.

For the right axis, use the Chinese [Article List](../webservice/quality-analysis.md)
default creation-year counts across all grades. Each current article or
list with a known first revision contributes once to its UTC creation
year. Use the same daily membership and first edits as the monthly
counts. Keep their observation time separate from the DYK cutoff.
Exclude later years. Changes in stock and
cumulative first appearances cannot supply these two annual series.
Show a missing-data notice when either series is absent. Never apply
today's membership to an older saved draft.

For `新進條目`, keep the observed grade keys in the chart data and
combine equivalent grades when rendering the monthly prose. On reuse,
replace the old `Pie chart new` layout with the newsletter pie, retaining
saved observations. A single newsletter pie keeps its display options
and receives fresh data. Reject ambiguous charts. Omit the chart when
there are no positive counts.

## Edit the January feature

The [annual renderer](../../src/updater/services/newsletter_editorial.py)
follows the [January 2027 draft](https://zh.wikipedia.org/w/index.php?oldid=96111751).
The banner links to the selected January issue's feature. Editors supply
the introduction, credits, community honors and personal reflections.
Show `{{Badge|待撰写|bad}}` after `社群表彰：` in the generated draft.

Each provisional lead or caption starts with an inline date such as
`{{Badge|截至2026年12月14日}}`. The default is the last completed UTC
day. Article growth uses the overview observation, DYK events use
the annual cutoff and annual traffic uses its own inclusive end.
Keep the plotted cutoff in the chart title before
`各年新建條目和新條目推薦數推移`. Put the Article List link and its
UTC observation date in a source comment above the chart. Use
`{{Badge|截止日期待補}}` for an unknown cutoff and omit the badge for
final figures. Keep the individual listing dates in `<!-- MMDD -->`
comments.

Use one module call per chart block, without image placeholders or
external frame templates. Use one `annual_quality` call for the two
comparison years. Skip years without positive counts. The same renderer
builds current and dated drafts from the saved observations. Keep grade
counts separate and omit zero totals from the pie data.

The daily job archives facts only. Chart images, plotting scripts and
file descriptions are no longer generated or served.

Summarize new and promoted articles and their year-on-year change in
one sentence. Introduce the annual grade comparisons with
`條目品質方面，`. Follow the grade lists with the main contributors.
Write each table header on its own line with `scope="col"` and start
each data cell on a new line. Center rank numbers and share a rank cell
across tied rows. Keep each editor's dated entries in a collapsible list.
The promotion module legend combines featured articles and featured
lists under `典範` from separate `FA` and `FL` series. Label the trend
legend `DYK入選次數` and use a tooltip on `新增條目數` to explain that
creation times for existing articles differ from net article growth.
On the trend chart, the 2026 points show `入選DYK 135次` and
`新條目 698篇` for those sample values. Omit a missing measurement
from the point tooltip.
Pair the Start and C shares and compare B counts using the saved
distributions. Leave explanations of changes to the editors. Introduce
monthly leaders and both annual top 25 lists separately. Use
`{{Badge|N|good}}` in the award list introduction and next to each
verified first scorer, directly after `</small>` without a space.
Keep these green badges when the year closes.
Omit the key when there are no first scorers to mark.

After the annual ACG participation and newcomer counts, name the
leaders by gain and cumulative score in the annual ranking, including
ties. Congratulate every scorer whose prior total was below 400 and
whose observed total reached 400. The annual score rows use the same
`#uic` user information button as `{{User}}`, followed by the username
link. The scores and the newcomer badge follow the signature.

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
   the successful `data/parsed/newsletter.json` report and saves daily
   facts. The [archive](../../src/data/newsletter/archive.py) keeps the first valid capture per data date in separate quarterly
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
5. If a chart is missing, check that the selected observations have
   promotion cohorts, dated DYK points or grade counts. Verify the
   module name, input keys and coverage notice in the draft. Preview
   on the wiki to check the rendered SVG.

The [publication tests](../../tests/toolforge/newsletter/test_publication.py)
and [archive tests][archive-tests] cover rollover, freezing and interrupted
writes with local fixtures.

[archive-tests]: ../../tests/toolforge/newsletter/test_newsletter_archive.py
