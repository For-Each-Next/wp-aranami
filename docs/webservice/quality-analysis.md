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
   applied filters before pagination. Select a chart mark to inspect its
   articles. **Reset** clears the controls.

### Add an advanced condition

Open **Set advanced condition**. Build blocks or edit **Query code**. For
example, in the Chinese directory this finds articles created in 2020 with an
English project counterpart assessed as FA or GA.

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

-  **Content distribution** counts selected pages by grade and importance.
  On narrow screens the share appears below the count. **Prose length
  distribution** uses measured pages, including zeros.
  [Length plots](../../src/data/articles/quality_selection.py) show the range,
  quartiles, median and mean. Width shows relative density within a group. The
  scale compresses the tail above 25,000 Chinese units or 12,500 English words.
-  **Creation year** groups articles by first recorded edit and current grade.
  Pages with unknown creation dates still count in the overview.
-  **Article details** show annual edit counts, the earliest measured prose
  length and the last available measurement each year. The right axis shows
  character counts for Chinese articles and word counts for English articles.
  A tick of `8k` means 8,000. Open **Annual values** below the chart to read
  exact edit counts and the last measured prose length for each year.
  A dash marks a missing value. Within the recorded edit history, years
  with no observed edits show zero.
  Chinese grade bands show known banner periods and confirmed absences.
  English details can show the current grade from its supported entry date.
  Chinese daily views require
  [60 complete days](../../src/data/pageviews.py).

## Check contributor credit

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
may appear on an article. **Latest active date** reports the latest public edit
observed for that account anywhere on the source wiki.

## Trace recognition history

On either high-quality page, **Overview** counts all current high-quality
articles and lists, with a separate card for each grade. The Chinese project
includes FA, FL, A, AL, GA and B+. The English project includes FA, FL and GA.
These counts stay the same when you filter either table or change pages.

In **Article list**, enter a title and choose matching options below the
input. You can also filter by grade, listing date or task force. Listing
dates refer to recorded review outcomes. A different banner assessment date
can appear in the project directory.

Filter **Event records** independently by recorded grade, recognition or
withdrawal, and inclusive dates. Clear date bounds to include undated events.
The [annual charts](../../src/data/articles/quality_history.py) use the full
dated history available from retained talk observations. Each article has at
most one active grade at year end. A withdrawal of its latest recognition
clears that grade. New recognitions count the latest grade gained that year and
still held at year end. The latest year ends at the saved observation. Missing
talk records limit historical coverage.

## Compare badges across editions

The [badge table](../../src/webservice/article_badges.py) covers
[configured video game topics](../../src/shared/wiki_badges.py), their
subclasses and instances, and items whose main subject or list subject
qualifies. Select badge types, a language and Chinese project status to find
coverage gaps. A language filter selects topics. For each topic, the count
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
