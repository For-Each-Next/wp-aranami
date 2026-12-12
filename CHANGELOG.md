# Changelog

## 2026.1212.5

- Collect article creator evidence early in the scheduled refresh so named
  creator searches can use it even when a later source operation times out.
- Track public edit history coverage and retries independently of attribution.
  Show incomplete coverage when searching for participating editors.
- Show full project totals and significant contributions in contributor
  profiles. Main contribution links follow the current selection.

## 2026.1212.4

- Import project revisions from deployed snapshot field names. Keep history
  collection independent of the shared operational status lock.

## 2026.1212.3

- Retain complete public revision histories for Chinese and English Video
  Games project articles and their talk pages. Read exact source from the
  Toolforge mirror and resume history collection from committed checkpoints.

## 2026.1212.2

- Give the Project articles filters an outline and add an independent option
  to limit a named contributor’s results to articles they created.
- Extend the last-comment tooltip and dotted underline across the relative
  time and action. The action label links to the comment.

## 2026.1212.1

- Filter high-quality event records by multiple grades and results and an
  inclusive date range. Search updates the table in place with a progress bar.
  Annual quality charts use a single stroke per line.
- Use divider separation for Project articles filters and remove the overview
  guide. Choose main, significant or any public contributions from one group.
- Archive verified current article text by revision, attribute new Chinese
  revisions locally with WikiWho, and refresh contributors' latest public edit
  times hourly.

## 2026.1212.0

- Put the Project articles filters in one accordion and select all ratings and
  importance levels by default. Separate alternative titles or contributor
  names with `|`.
- Let contributor searches include any public edit. When WikiWho cannot
  attribute the current revision, save public revision text and calculate
  attribution locally with WikiWho.

## 2026.1211.1

- Refresh the full daily Pageviews history for each report batch so annual and
  other rankings include Wikimedia's corrections to earlier dates.

## 2026.1211.0

- Show the original nomination date on closed project activity entries.
- Show the verified template placement date and editor for notability flags
  and for split, merge and move proposals.
- Link only the last-comment label in review and discussion cards, and identify
  Aranami as a tool for the Chinese Wikipedia Video games project.

## 2026.1210.2

- Refresh the project dashboard with section update times, readable review
  metadata and main-page dates, and aligned reading columns.
- Order project activity by the Chinese project workflow, group page deletion
  discussions, and include notability and substub flags.
- Use interwiki references in Wikimedia page link tooltips throughout Aranami.

## 2026.1210.1

- Keep Project articles current during slow talk revision scans. Save the
  latest verified article cohort first and reserve a minute for publication.

## 2026.1203.14

- Match table headers throughout Aranami to the Project articles directory.
  Sort the English article directory and high-quality event history in place.
  Nearby pages preload in the selected order, and Back and Forward restore
  the table selection.

## 2026.1203.13

- Keep the first page jump in place as soon as a native table loads, and
  update linked chart filters when paging the English Wikipedia directory.

## 2026.1203.11

- Page through tables and worklists in place. The browser preloads up to
  200 results on each side of the visible page and reuses them on nearby jumps.
- Filter cross-language badges by Chinese Wikipedia status, including
  article and list grades, missing project banners and missing articles.
  Edition codes are always visible and follow the saved language speaker estimates.

## 2026.1203.10

- Open article and contributor details from ellipsis icons in the English
  Wikipedia directory. Article details include the talk page and saved
  revision. Contributor profiles show their articles and attributed words.

## 2026.1203.9

- Show the Stub-Class and Start-Class icons beside Chinese titles in the
  cross-language badge report. The Selection rules link beside the timestamp
  explains how Wikidata topics, badges and language editions are selected.
- Arrange the Project articles title and contributor filters in two rows,
  each with its own matching options.

## 2026.1203.8

- Remove the quality-by-importance table from English Wikipedia articles.
  The article directory uses shorter column headings and omits the last edit
  time. Chinese title links show a swatch when their project grade has a color.

## 2026.1203.7

- Collect the English project directory at the start of each article refresh
  so a slow talk revision query cannot prevent its observations from updating.

## 2026.1203.6

- Move English Wikipedia project articles to `/article-list-enwiki/`. The
  article table now includes main contributors, prose word counts and Chinese
  counterparts with their own project grades. Filter either title, contributor,
  assessment or counterpart status and explore the selected cohort's charts.

## 2026.1203.5

- Filter Cross-language badges by several Wikipedia editions and badge types.
  Each topic counts and links each non-Chinese edition with a selected badge
  once, even when that edition carries several badges.

## 2026.1203.4

- Filter Project articles by creation time, last edit time, and main or
  significant contributor in the Advanced filter editor. UTC date and time
  ranges can be combined with existing wiki conditions.

## 2026.1203.3

- Add English Wikipedia articles to the Article lists menu. Browse the
  Video games project's daily snapshot by title, quality and importance,
  with links to the English articles, talk pages and latest saved revisions.

## 2026.1203.1

- Move Project articles, High-quality articles and Cross-language badges into
  the Article lists menu immediately before Tools.
- Give Cross-language badges its own `/badges/` page and remove the link from
  the Project articles introduction.

## 2026.1203.0

- Refresh daily newsletter drafts from saved project and homepage data while
  the hourly dashboard refresh is still running.

## 2026.1202.3

- Compare recognized articles and lists across Wikipedia editions from the
  Project articles page using saved Wikidata badges.
- Show the suggested wikitext on maintenance check cards and let reviewers
  expand the source comparison or open the editor for manual changes.

## 2026.1202.2

- Use the current Project articles heading when rendering older saved pages.

## 2026.1202.1

- Group Project articles, quality history, maintenance checks and newsletter
  drafts under one Tools dropdown.

## 2026.1202.0

- Keep Pageviews fetch progress in article batches to avoid rewriting shared
  status during individual article requests.

## 2026.1201.0

- Reserve worker capacity for due wiki reports while Pageviews and the
  dashboard refresh run. Start the assessment log from the midnight
  snapshot as soon as it is ready.
- Bound the wait for active hub workers during source promotion or shutdown.

## 2026.1130.3

- Keep confirmed project activity results visible for seven UTC days, with
  gray closure dates and links to the recorded decisions.

## 2026.1130.2

- Count edits in the annual newsletter ranking only for nonredirect pages in
  the Video games WikiProject's article and list classes.

## 2026.1130.1

- Preserve wiki editors' category placements in the January newsletter's
  recommended article list and group unresolved titles under `待分類`.
- Include cumulative DYK and good-topic totals in the main newsletter
  overview when their wiki registers provide the counts.

## 2026.1130.0

- Initial release with WikiProject reports, consistency checks, newsletter
  drafts, and a read-only Toolforge dashboard.
