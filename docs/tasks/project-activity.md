# Project activity and on-wiki reports

Use `/` to follow Chinese Wikipedia's video game project, `/discussions/`
to find talk topics and `/monitor/` to check a report run. These pages
read saved data. Opening them never triggers collection or publication.
[Newsletter drafts](newsletter.md) have a separate editorial workflow.

## Read the dashboard

Every 15 minutes `website-fetch` collects reviews, project alerts,
consistency checks and main-page appearances. The
[website publisher](../../src/runtime/reporting/website.py) requires all
six [live sections](../../src/tasks/website/collect.py) to match one
Chinese project observation before it replaces
`data/parsed/dashboard.json`. Check section timestamps when a source is
late. Traffic has its own daily data date.

- **Project activity** groups reviews, maintenance cases and scheduled
  Main Page appearances. Follow the discussion, decision or blurb link for
  context. [Review sources](../../src/shared/review_sources.py) include
  nomination boards and project categories.
  [Alerts](../../src/tasks/zhwiki/project_alerts.py) combine tags, logs
  and discussions for cases such as deletions, moves, merges and splits.
  Separate requests can share a page or section.
  Project talk has no consistent marker for topic nominations or
  removals. Preserve those discussions in the normal talk feed and
  omit them from the alert collector. The newsletter continues to count
  recognized topics from its own sources.
  An explicit relist notice on a deletion discussion applies to that
  round, including after closure. Its signature does not count as a vote,
  reply or new opening. Date a tag placement from the revision adding
  the current mark, including a restoration when the public parent has
  no such mark. A readable first revision that already contains the
  mark establishes a placement when the parent ID is explicitly zero.
  The history query omits edit summaries. A notability or substub
  template date can guide the search but cannot establish placement.
  For both flags, category membership alone supports listing the page
  without an editor or placement date.
  Check the newest edits across all pages first. Spend the remaining
  body budget on proposals that still need older evidence. A longer
  history can be sampled to locate a verified addition or the first
  revision. Sampling cannot establish uninterrupted presence. Missing
  or restricted evidence leaves the date unknown. Subsequent cycles
  reuse verified results and retry outstanding reads.
- **In the news candidates** (ITNC) covers nominations that are still
  on the [Chinese board](https://zh.wikipedia.org/wiki/Wikipedia:新闻动态候选).
  The [parser](../../src/tasks/zhwiki/itn_candidates.py) reads a single
  opening `{{ITNc}}`. Match its `article` field to a current nonredirect
  article in the project. `RD=yes` identifies a recent death. An empty
  `{{Status}}` is pending, `{{Status|+}}` indicates acceptance and
  `{{Status|-}}` indicates rejection. A decision remains visible while
  the proposal stays on the board. Ignore examples, replies, removal
  requests, ambiguous sections and unsupported statuses. A missing or
  unrecognized board cannot establish an empty suggestions area.
  Read the month and day from the dated section using the UTC year,
  with December of the previous year during January. The board date
  does not establish when the article was displayed or the discussion
  closed. This evidence never changes newsletter appearances or
  talk-page repair suggestions.
- **Main Page** (MP) lists the project's confirmed display assignments
  for today and the next 28 UTC dates. The featured slot can hold a
  featured article or a featured list. The good article slot is separate.
  Follow **blurb** to the exact revision of the dated assignment. A
  schedule can change before the day of display. Exclude unassigned
  dates, estimates and subjects outside the project. News nominations
  are separate from these assignments.
- Current review cards wait for the [article introduction](../data/caching.md#dashboard-and-parser-checkpoints)
  from the selected public revision. A pending card leaves its nomination
  in project activity and out of the general talk feed. Other completed
  reviews remain available.
- [Review classification](../../src/tasks/zhwiki/reviews.py) also determines
  which entries need a [nomination banner](../webservice/maintenance.md).
  The FAC, FLC and GAN boards also carry FAR, FLRC and GAR discussions.
  An explicit workflow in a board result takes precedence. Otherwise a
  nomination banner identifies a nomination. In its absence, a reassessment
  banner or the corresponding current FA, FL or GA grade indicates a
  reassessment. Only nominations enter the missing-banner check.
- Read the opening or tag date separately from the last check. A month
  or unknown date reflects limited evidence. Recent outcomes remain
  visible on the day of closure and the next six UTC dates. Where a
  signature is missing, the first observed closure can start that window.
  A missing participant total is unknown. A review reply requires a
  signed comment by someone other than the nominator.
- On article talk, an archive wrapper around the whole section
  establishes closure for A-class, B-plus, project peer review and
  rerating requests.
  Read the outcome and signature from the archive's result notice.
  Remove the section from both discussion views even after its review
  request category is removed. A signed closure can appear in project
  activity from the verified talk revision and exact heading. If a
  request is still listed in its category, it can use the first observed
  closure when a closing signature is unavailable. A quoted or nested
  archive cannot close the surrounding review.
- During the talk-page pass, collect signed FAC, FAR, FLC, FLRC, GAN
  and GAR decisions from reviews explicitly moved from their boards.
  For a moved peer review, the archive notice's signature supplies the
  closing time and the review is marked ended. Check the named article
  against the talk page and use the archived section's permanent link.
  Apply the same seven UTC dates to these outcomes. A matching live
  proposal takes precedence. DYK archives can preserve votes and a
  board link without a verified closing time. Keep their previously
  observed board outcomes for the rest of the retention window.
  Leave ambiguous and unsigned archives out of the results and all
  review archives out of recent topics.
- [Discussion collection](../../src/tasks/zhwiki/discussions.py) looks
  back 30 days for signed activity on associated talk pages, including
  `WikiProject talk:电子游戏`. The dashboard prioritizes the last week
  and can include older topics. `/discussions/` groups four weeks by
  latest comment and subject type, excluding matching review threads.
  Each opening comes from the uniquely matching author and UTC timestamp
  in the same revision's rendered comments. A missing or ambiguous match
  leaves the opening blank. The collector converts headings and opening
  prose in batches for `zh`, `zh-cn`, `zh-tw`, `zh-hk`, `zh-mo`, `zh-sg`
  and `zh-my`, preserving mentions and local conversion rules. Keep
  visible external-link labels. For empty `external autonumber` anchors,
  supply the bracketed number normally drawn by the browser. Count
  visible auto-numbered links within each comment, starting at one.
  DiscussionTools supplies individual comments without the page counter.
  Keep any number already present in the rendered text. Hidden elements
  and reference lists supply neither labels nor numbers. Each opening
  shows up to two sentences or 240 characters. The original section and
  comment links stay the same across languages.
- The [popular articles panel](../../src/tasks/website/pageviews.py)
  shows up to 12 project articles from the site's daily top 1,000.
  `website-pageviews` checks hourly. Missing lists permit a search back
  through seven completed UTC days. A valid list with no matches is an
  observed empty result. Every dashboard refresh checks the ranked
  articles against the latest project observation. Publish the ranking
  and its success time together once every public article has a verified
  original introduction. While waiting, retain the last complete ranking
  if its text remains verifiable. Otherwise leave the panel unavailable
  and continue updating the other sections. An edit can change a summary
  without changing the traffic date, ranks or counts.
  For those same titles, show the preceding complete UTC month and year
  independently when they appear in the respective site lists. Match
  the exact normalized title without combining redirects. Use each
  list's measured views and renumber its eligible articles before
  selecting project pages. A missing list or unmatched title establishes
  neither a rank nor a zero. The annual chart starts in the creation
  month recorded for that article in its saved edit timeline.
- **In the news** identifies a recent death only when the appearance
  began in `Template:Itn/Recentdeaths`. The [display collector](../../src/tasks/zhwiki/homepage.py)
  follows the headline, ongoing and recent-deaths templates by revision
  in UTC. Resolve redirects before merging overlapping displays. A move
  between slots during one continuous appearance keeps its first source
  and date. For simultaneous starts prefer headlines, then ongoing news,
  then recent deaths, matching the retained appearance evidence.
  If a subject disappears and reappears on the same UTC day, use the
  first verified start for the dashboard. Prefer an actual appearance
  to an undated carry-in. Retain independent starts in different news
  slots for talk-page checks and newsletter evidence.
  Keep recent deaths in the dashboard and newsletter evidence. They
  do not require an `Article history` entry on the talk page.
- Article cards use the [saved introductions](../data/caching.md#dashboard-and-parser-checkpoints)
  for the selected Chinese variant. The dashboard switches the update time
  and the verified introductions together. When a script is missing, the page
  can convert the original introduction or another verified variant of
  that revision locally. Other sections can show a title and metadata
  while a later collection fills the gap. Restricted introductions
  remain hidden in every section. The website never requests text during
  a page view.

## Check project lists

The [list collector](../../src/tasks/zhwiki/consistency_lists.py)
compares current FA and FL, A and AL, GA and Bplus entries with the
latest project grades by article ID. Exclude nominations and former
entries. A missing source, duplicate identity or unsupported row cannot
establish an empty list. Check the other lists independently.

Offer [a proposed change](../data/storage.md#project-list-proposals)
only for an identified list revision with its actual timestamp.
Missing members can be added in the appropriate current section.
Use the recorded promotion date only when the visible current talk
revision contains unambiguous matching evidence. Otherwise leave the
date for the editor. Extra rows can be removed. When an entry still
belongs on the list but reaches the article through a verified redirect
without a fragment, propose replacing the link target. Spelling and
variant normalization alone do not establish a redirect. The editor
reviews the change in Wikipedia's diff before deciding whether to save.

After checking all four lists, keep the existing findings in order
and append redirect proposals in collection order. This preserves the
first finding used by the [checks overview](../webservice/maintenance.md#find-a-worklist)
for each article's detail link and keeps the same first ten articles
when redirect proposals are the only new findings.

## Locate an automatic report

All [configured destinations](../../src/shared/config.py) are on Chinese
Wikipedia under `WikiProject:电子游戏/`. Append the paths below. The
[Toolforge hub](../../src/runtime/services/refresh.py) uses UTC and
serializes wiki writes. Every 15 minutes `project-refresh` captures both
Chinese and English project data. The first successful observation of
the day supplies the daily snapshot, even after a delay.

### Every 15 minutes

`dyks` updates `新条目推荐` after `page-cache`. Talk categories and
public revisions supply completed Did You Know entries and nominees.
The cumulative chart counts each article once at its earliest known date.
The managed regions are `dyk`, `dykn`, `dyk-chart-x` and `dyk-chart-y`.
For a changed nominee, append a **talk** link to the edit summary when
the retained parse or source text matches the pinned public board
revision and identifies one discussion for the article and outcome.
Save that board revision in the proposal's source provenance.
Use the ordinary article link when the board evidence is missing,
stale or ambiguous. Keep the article and discussion links together
when reducing the summary to 255 UTF-8 bytes with attribution.

`assessment_lists` checks six pages under `认证条目/` at the same
quarter-hour cadence as `dyks`, after `page-cache`. The suffixes are
`Bplus`, `BPAN`, `A`, `AL`, `ACC` and `PPR`. Each list uses its own
`assessment-count` and `assessment-list` regions. The current Chinese
project capture supplies the grades and known talk categories. The
report retains the capture time recorded with the grade inputs. A newly
configured category is read separately until a subsequent capture
includes its confirmed key. Review anchors use public talk text.
Missing current inputs do not fall back to the daily snapshot.

An unchanged page is verified without editing. All six destinations
must be confirmed before the run advances the source time on `/monitor/`.
Each destination keeps its own outcome, so failures do not undo other
confirmed results. The next quarter retries with fresh inputs.

### Daily from 00:00 UTC

The hub checks unfinished daily work again at the top of each hour.

- `assessment_log` compares daily membership, grades, importance and
  renames in `评级/日志`. The first capture establishes a baseline.
  The `assessment-log` region retains 30 days by default.
- `enwp_key_articles` uses both daily snapshots for the same boundary.
  Both pages sit under `数据库报告/`. `英文维基百科重要条目`
  covers Top and High importance. `英文维基百科优质条目` covers FA,
  FL and GA. Its `参评条目` section lists active nominations. The collector
  reads the notice in the captured public talk revision to determine
  [nomination dates](../../src/tasks/enwiki/reviews.py). GAN uses the
  `GA nominee` timestamp. FAC and FLC use the creation date of the
  subpage named in the notice. Entries with unknown dates appear last.
  A successful refresh replaces invalid nomination records even when
  the result is empty. Check each page's `body`, `count_all` and
  per-group counters.
  English edit summaries join the last two items in a group with `and`.
  A shortened group with visible titles ends with `and N more`. If no
  title fits, show the group label and omission count. Keep complete
  article links and the attribution within the 255-byte UTF-8 limit.
- `pexbot` selects pages in `Category:PexBot数据库报告订阅` at or below
  `数据库报告`. A PexBot edit within 24 hours or a successful delegation
  that UTC day prevents another request. **The refresh GET can write
  to the wiki.** A successful stream end confirms delegation only.
  Check the destination history for actual edits.

### Hourly while behind

- `new_pages` screens creations and redirect conversions for
  `新进条目/关键词筛选`. It fills missing dates through yesterday and
  prunes expired records in `new-pages`. The default window begins one
  calendar month before the UTC run date. The `days` option overrides it.
  Keyword evidence includes readable headings, entries and link labels
  before the references and related-links sections. Article-length
  thresholds do not apply to keyword evidence.
- `pageviews` maintains project and task-force rankings in
  `热门条目`. Yesterday becomes eligible at 19:00 UTC. The
  [readiness checks](../../src/tasks/zhwiki/pageviews.py) cover the site
  total, top list and leading articles. Catch-up proceeds in date order,
  one save per day. Inspect the `page_views` region and the
  `<!-- report date YYYY-MM-DD -->` checkpoint if progress stalls.

## Preview or investigate a failed update

Get explicit maintainer authorization before any live change, including
manual reruns and delegated refreshes. The
[one-shot runner](../../src/runtime/scheduling/runner.py) defaults to
live mode and all routines. With configured source access, use
`run_once(tasks="dyks", dry=True)` for a single preview. This still reads
sources. Inspect the summary and linked `.wikitext` files in `dry-run/`.
PexBot previews list proposed actions without contacting its write endpoint.

1. Check the routine, target, observation date and outcome in `/monitor/`
   and `/logs/`. A failed batch can contain successful destinations.
   [Report inputs](../../src/data/runtime/report_inputs.py) must match
   the requested cycle and the latest revision visibility checks.
2. Check the [managed markers](../../src/shared/support/regions.py).
   Each named range needs one ordered pair such as
   `<!-- aranami begin="dyk" -->` and `<!-- aranami end="dyk" -->`.
   Preserve options and text outside the pair.
3. The [publisher](../../src/updater/publisher.py) verifies unchanged
   text or checks the live baseline before a guarded save. On conflict
   or missing confirmation, check the wiki history and let the next
   eligible run fetch fresh inputs. Keep saved proposals and confirmed
   revisions available for comparison.
