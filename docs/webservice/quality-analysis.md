# Explore project quality

The dashboard at `/` links its two Chinese project counts to **Project
articles** and **High-quality articles**. Both counts come from one saved
collection. Choose the page for the source wiki first. The interface languages
`en`, `zh-hans` and `zh-hant` change the presentation.

| Page | What it covers |
| --- | --- |
| `/article-list/` | Current Chinese articles and lists across all supported grades, including unassessed pages |
| `/article-list/?all_grades=0` | The same directory starting with `FA`, `FL`, `A`, `AL`, `GA` and `Bplus` selected |
| `/article-list-enwiki/` | English project articles and lists, with Chinese counterparts where recorded |
| `/quality-history/` and `/quality-history-enwiki/` | Current high-quality pages and recorded recognitions and withdrawals for the respective wiki |
| `/badges/` | Wikidata topics and the Wikipedia editions that awarded badges |

Both project directories select mainspace pages and exclude redirects. The
[Chinese selection](../../src/data/articles/quality_analysis.py) requires a
supported article grade. The
[English directory](../../src/webservice/enwiki_articles.py) excludes known
nonarticle classes and groups values outside its grade grid under Unassessed,
retaining raw labels where available. These differences matter when comparing
totals with the [daily assessments](../data/assessments.md).

## Choose columns

Select **Adjust columns** beside the table name to open **Choose columns**.
Drag the handle before a visible field to move it, or use the up and
down buttons to move it one place.
Use **›** to hide the field and **‹** in **Hidden columns** to return
it to the end of **Visible columns**.
At least one field stays visible. **Restore defaults**
restores the original fields and order for that table. Changes apply
immediately and stay in the current browser tab.

Focus or hover over the help icon next to **Main contributors**,
**Weighted contribution** or **Daily views** to check the definition.
The contributor threshold follows the wiki being viewed. Press Escape
to dismiss the explanation.

The Chinese article directory starts with title, quality, importance,
prose length, daily views and main contributors. The English directory
starts with title, quality, prose length, main contributors and the Chinese
counterpart. In the English directory, open **Adjust columns** to show
importance or move the counterpart.
Both contributor tables start with the contributor's name, main article
count, prose length and latest activity. In the Chinese table, use
**Adjust columns** to show size and weighted contribution. The Chinese
table starts sorted by descending weighted contribution.

## Find articles

1.  Enter a title fragment. Use `Mario|Zelda` for either literal fragment.
   Match case, enable regular expressions or distinguish Chinese scripts where
   needed.
2.  Select individual grade and importance cells, whole rows or columns. In the
   Chinese grid a group can select both article and list grades.
3.  Optionally enter a contributor. Names match whole normalized names. Spaces
   and underscores are equivalent and `|` separates alternatives. Choose a
   contribution scope below.
4.  Select **Search**. The overview, article table and contributor list use the
   applied filters before pagination. Select a pie slice, category name
   or year bar to inspect its articles. **Reset** clears the controls.

The Chinese **Quality distribution** and **Creation year** group each
list grade with its corresponding article grade. The Chinese quality and
importance tables count both forms. Their length plots use measured
prose-form articles. Hover or focus the help icon next to either length
heading for that scope. The assessment grid can still filter any grade
separately.

**Prose length** uses the same source rules for articles and lists. Text in
paragraphs, list items, table cells and template arguments can contribute
its full length. Structured text qualifies by carrying a sentence or a
long enough description. Template names do not determine eligibility.
Short notes and dated release information can contribute a capped estimate.
Standalone titles, dates, table headings and citations add no prose.
**Size** measures the original wikitext bytes, including markup and references.

In both directories the article table starts with the largest page ID.
The **#** column numbers rows in the current results. Choose a heading
to order the full selection before paging. Article and contributor names
start in alphabetical order, grades and importance start at the highest
level, dates start with the most recent, and lengths, sizes and daily
views start with the largest value. Select the same heading again to
reverse the order. Missing observations stay last.

**Created** and **Last edited** show UTC times from the saved article
history and current revision. Sorting uses the full timestamp, including
seconds. **Quality assessment date** follows the recorded project
assessment. A separate review milestone can appear in its tooltip.
**Creator** identifies the public author of the first revision when
that revision has no parent. **Last editor** identifies the public author
of the current revision. Registered names link to their user pages on
the source wiki. Anonymous edits use the same anonymous label as main
contributions. A dash marks an unavailable time or name.

The English directory uses English grades for the article and Chinese
project grades for the swatch beside the Chinese link. For example,
an English **List** can link to a Chinese **BL**. The swatch's label
identifies the Chinese assessment even when two grades share a color.

### Add an advanced condition

Open **Set advanced condition** in either directory. Each numbered accordion
is an alternative. Add filters inside it to require **all** of them (AND).
Choose **Add condition** to start another alternative (OR). Exclude a filter
to negate that test. Empty groups have no effect. Collapsing a group keeps
its filters active.

The field picker groups related filters. As in
[PetScan](https://meta.wikimedia.org/wiki/PetScan/en), enter multiple
category, template or page names one per line. Each list accepts a match
on **any** line. To require two categories, add two category filters in
the same group. Set the wiki, article or talk page and category depth
where applicable. Dates use UTC. Author filters can specify a role.

**Query code** remains available for hand-written expressions. After
validation the editor restores groups when the expression fits the form.
More deeply nested logic stays editable as code without changing its meaning.
For example, in the Chinese directory this finds articles created in 2020
with an English project counterpart assessed as FA or GA.

```text
created("2020-01-01..2020-12-31") & class({"FA", "GA"}, site="en")
```

Use **Check query** to inspect title matches and suggestions. Review **Follow
redirects** and **Auto-fix Chinese titles**, then choose **Set condition** and
**Search**.

| Conditions | How to use them |
| --- | --- |
| `created`, `last_edit`, `author` | Search saved directory evidence. Dates and ranges are inclusive in UTC. Use `..` with either end open. Try `author("Alice", role="significant")`. |
| `class`, `imp`, `wp`, `has_wiki` | The directory wiki and its Video games project are the defaults for assessments. Use `wp("Software", site="en", class="B")` for a named project or `has_wiki("zh")` for a Chinese counterpart. |
| `cat`, `tl`, `link`, `backlink` | Test a category, template, outgoing link or incoming link. Add `on="talk"` for talk pages. Category depth ranges from 0 to 5. |

The [parser](../../src/shared/article_query.py) accepts up to 2,048 UTF-8 bytes
and 24 conditions. Operators bind in the order `~` (NOT), `&` (AND), `|` (OR).
Parentheses group conditions. Wiki conditions use a separately
[sampled index](../../src/data/articles/query_index.py). Check the sample time
and unknown count. Only confirmed matches appear. For example,
`~has_wiki("en")` requires confirmed absence. An unchecked counterpart stays
unknown even under negation.

## Read the overview

Use the detail control on **Total articles** to inspect
[category and PageAssessments differences](../../src/data/articles/assessment_comparison.py).
Talk categories map to subject IDs. The comparison shows pages present in only
one source and conflicting grades, including multiple category grades. Check
both source times before deciding whether to investigate a page.

The remaining cards count available contributor information, assessment dates
and prose lengths. Open a card to see missing pages and recorded lookup status.
A pending scan, a failed parse and a completed scan with no confirmed date have
different implications. Follow a revision diff or permanent link where
provided. The card timestamp identifies the project observation. Background
work can fill gaps later.

On the Chinese Wikipedia directory, each card can also show the signed net
change between the last two confirmed, adjacent 15-minute publications of
the same preset. The change describes that preset throughout the visit.
Interactive filters update the main card counts. A measured zero appears as
zero. The change is omitted until a comparable previous publication exists.
The same information appears in all three interface languages in native HTML
and Vue.

-  **Content distribution** counts selected pages by grade and importance.
  Each chart legend keeps the category, count and length plot together
  in a fixed order. Select a category to open its article list with
  **Adjust columns**. On narrow screens the share appears below the count.
  **Prose length distribution** uses measured pages, including zeros.
  [Length plots](../../src/data/articles/quality_selection.py) show the range,
  quartiles, median and mean. Move the pointer over a violin plot to read
  lengths and marker values. The plot keeps the article list closed.
  Width shows relative density within a group. The
  scale compresses the tail above 25,000 Chinese units or 12,500 English words.
-  **Creation year** groups articles by first recorded edit and current grade.
  Pages with unknown creation dates still count in the overview.
  The English chart and its legend end with Stub, List and Unassessed
  when all three grades are present.
-  Each page of the article list includes **Article details**. The link
  beside a title appears when the directory has an edit time, activity,
  a length or a contributor observation. A measured zero counts. The
  separate contributor link requires saved attribution.
  Opening the details loads a chart of annual edit counts, the earliest prose
  length and the last available measurement each year. The right axis shows
  character counts for Chinese articles and word counts for English articles.
  A tick of `8k` means 8,000. Chart tooltips show exact counts.
  Within the recorded edit history, years with no observed edits show zero.
  Chinese grade bands show known banner periods and confirmed absences.
  A dot marks a captured automatic grade. Historical D and Substub
  codes count as Start and Stub. An unrecognized literal class counts
  as explicit Unassessed.
  English details can show the current grade from its supported entry date.
-  The **Daily views** column in the Chinese directory shows the rounded mean
  for [measured days](../../src/data/pageviews.py) in the latest 60-day window.
  A recorded zero counts toward the average. Days without data are skipped.
  The table shows a dash when there are no usable measurements and sorts
  these entries last in both directions.

## Check contributor credit

The table shows the contributions and activity of video game editors.
It helps editors, especially newcomers, find someone to ask for help.

The analyzed revision is the saved current article revision. Read the
[measurement and replay rules](../data/assessments.md#measure-surviving-contributions)
before comparing editors. **Share** uses assigned bytes after reference
exclusions. **Attributed source** includes references, so dividing that column
by article size gives a different measure.

| Contribution scope | Requirement |
| --- | --- |
| Main contributions | More than 33% of assigned bytes and at least 500 Chinese prose units or 250 English words |
| Significant contributions | At least 10% of assigned bytes |
| Articles edited | Any recorded public edit, including minor edits and text later removed |

Select **Only articles created by this contributor** to require a match
with the recorded creator. Public edit histories can be incomplete.
Missing contributor evidence differs from a measured revision where
nobody qualifies.

The contributor list counts each qualifying page once per registered main
contributor. Coauthors can each receive credit. Prose and byte totals include
measured significant contributions within the selection. An anonymous editor
may appear on an article. Surviving work from a revision with a hidden editor
stays in the article totals and carries no editor count or named contribution.
**Latest active date** reports the latest public edit observed for that account
anywhere on the source wiki.

In the Chinese directory, **Weighted contribution** multiplies the
editor's surviving prose in thousands on each selected article by its current
[grade weight](../data/assessments.md#measure-surviving-contributions)
and adds the results. The directory opens with the highest scores first.
Use **Choose columns** to show either **Weighted contribution** or
**Edit count**. Sorting uses the full totals across the selection before
paging. The same article and
contribution period filters apply as for prose. A dash means no
measured prose was available.

**Edit count** shows public edits through the saved revision of each
selected article, including minor edits and edits later reverted.
**Articles edited** counts the selected pages with at least one such
edit from the editor. A lower bound marks incomplete history coverage.

In the contributor list, the Chinese interfaces show prose in 萬 or 万,
for example 45.28萬字. The English interface uses k. Source size uses
kB. The English project counts words and the Chinese project counts
characters.

Open the information button next to a contributor's name to see their
project-wide profile. The Chinese project profile lists significant
contributions in descending order of weighted contribution per article.
It uses only that editor's surviving prose on each article. The main
article count opens a separate list for the current selection. In both
project directories, **Prose length** and **Size** in these contribution
tables measure the editor's work still present in each article. The help
icons beside those fields in **Choose columns** explain the measurements.

In the Chinese directory, enable **Significant contributions** in
**Choose columns** to count selected articles on which the editor
contributed at least 10% of assigned bytes. Open the count for the
matching articles. When a contribution period is applied, the count
requires surviving work from that period and the article list shows
the matching prose and source bytes.

### Filter contributions by date

In either project directory, apply the article search first. Under
**Contributors**, expand **Filters**, enter a **Contribution period** and
choose **Filter**. Both dates are inclusive in UTC. Leave either date
blank for an open end. **Reset form** empties both date fields and
restores **Any time**. Select **Filter** to apply those inputs.
The article table, charts and overview stay in place.

The period refers to the edit that introduced content still present in
the analyzed revision. Restored text keeps its original date. Main and
significant contributor thresholds still use the whole revision. Each
main article counts once if the contributor has surviving content from
the period on that page. Open the count to see those pages. With a
period applied, the table displays and sorts each page by the editor's
surviving prose and source bytes from that period. Applying an empty
date range includes the editor's surviving work from all dates.
**Article details** always shows the full article.

The contributor list sums work from the selected dates across every
selected page where the editor made a significant contribution. These
totals can include work on pages outside the main article count. The
account profile and latest active date keep their wider scope.

Old observations without origin dates remain in the unrestricted list.
When dates are applied, a notice identifies incomplete coverage while
the regular analysis fills in the missing evidence.

### Filter by recent activity

Under **Contribution period**, choose **Recent activity** and select
**Filter**. **Any time** includes contributors without a known latest
edit. Choose 1, 7, 30, 90 or 365 days, or enter a nonnegative whole
number. Zero means today in UTC. One includes today and yesterday.
The limit uses the editor's last public edit anywhere on that wiki.
You can combine it with a contribution period. **Reset form** restores
the default inputs for both controls.

## Trace recognition history

On either high-quality page, **Overview** counts all current high-quality
articles and lists, with a separate card for each grade. The Chinese project
includes FA, FL, A, AL, GA and B+. The English project includes FA, FL and GA.
These counts stay the same when you filter either table or change pages.

In **Article list**, enter a title and choose matching options below the
input. You can also filter by grade, listing date or task force. Listing
dates refer to recorded review outcomes. A different banner assessment date
can appear in the project directory.

Each history table has its own **Adjust columns** button. The current list starts
with article, grade, importance, listing date and task forces. On the
English page it also shows the Chinese counterpart. Select **Notes** to
see article annotations. Event records show article, grade, action, date
and notes by default so a change in grade keeps its explanation.
Filtering, sorting event records and changing pages preserve the selected
columns and their order in both tables.

On the English history page, **Article list** uses the same Chinese
assessment swatch as the English project directory. The saved Chinese
title and grade must come from the same counterpart record for that
English page. A missing or unrecognized Chinese grade leaves the title
link alone. A missing counterpart leaves the cell empty.

Filter **Event records** independently by recorded grade, recognition or
withdrawal, and inclusive dates. Clear date bounds to include undated events.
The [history charts](../../src/data/articles/quality_history.py) on both
editions use all dated events in retained talk observations, independently
of the two table filters. Each article has at most one active grade.
Withdrawing its latest recognition clears that grade.

The quality history line shows the number of articles at each grade at
the end of March, June, September and December. An unfinished quarter
ends at the saved observation. Show one year label per year. Only completed
December 31 observations with a positive count have a marker, keyboard
focus and a tooltip. Use all quarters for the scale and legend so a grade
held only during the year remains visible. Older annual snapshots keep
their annual chart until the next projection replaces them.

The new recognitions columns count the last grade gained that year and
still held at year end. The latest year ends at the saved observation.
Missing talk records limit historical coverage.

## Compare badges across editions

The [badge table](../../src/webservice/article_badges.py) covers
[configured video game topics](../../src/shared/wiki_badges.py), their
subclasses and instances, and items whose main subject or list subject
qualifies. Badge types, Chinese article assessments and language editions
each start fully checked. Each heading sits above its inline choices.
With scripting, the buttons below each group select all, clear or invert
only those choices. Apply the filters to update the results. Clearing any
group yields no matches. Selecting every option leaves the group unrestricted
and preserves topics with zero foreign badges in the default view.

The badge table starts with the topic, the number of matching editions
and their links. Enable **QID** under **Adjust columns** to open a topic on
Wikidata. Changing the columns leaves any unfinished filter choices intact.

A language filter selects topics. For each topic, the count
includes every non-Chinese edition with a matching badge on a nonredirect
sitelink, once per edition. The Chinese swatch uses the project's assessment.
**No project banner** identifies a verified page outside the project. **No
article** means no eligible Chinese link was retained.

## Diagnose stale results

Requests read saved data. Chinese
[page preparation](../../src/webservice/quality_pages.py) builds two presets
per interface language. The English directory joins saved evidence to the
selected project observation and can use the last complete daily capture before
a live cycle is available. If a detail link expires, reload the directory and
repeat the search. If evidence remains missing, check the
[refresh workflow](../refresh.md) and
[revision mirror](../data/project-revision-mirror.md). Live changes require
explicit maintainer authorization.
