# Use Aranami

Open [Aranami](https://aranami.toolforge.org/) to follow WikiProject
Video games on Chinese Wikipedia. The site reads saved observations.
Reloading a page requests the latest available view. It does not start a
collection or publish an edit. Obtain explicit maintainer authorization
before making any live changes.

## Follow reviews and discussions

1. On **Dashboard**, check the update time for the section you are reading.
   Sections can cover different dates. A partial update can leave earlier
   observations visible. A preparation notice means there is no usable
   dashboard snapshot yet.
2. Under **Article reviews**, follow the review link to the source
   discussion. Look for the opening and latest comment times, participation
   counts and any recorded outcome. An ended vote can still lack a result.
3. **Active discussions** highlights recent topics from the past seven
   days. Open **Recent discussions** (`/discussions/`) for the past 28
   days. In **Contents**, choose a week under **Article discussions**
   or a page type under **Non-article discussions**. Select a time to
   see the exact date and available author. The **Last comment** link
   opens the comment itself.
   “New” means opened within 48 hours. An active topic has a comment in the
   past seven days, at least three participants and at least ten comments.
4. Check the dates in **Main-page highlights**. **Popular articles**
   below it skips articles already shown there and lists daily results
   alongside any rankings for the previous month and year. Select a
   view count to explore traffic over time or a site rank
   to open the ranking for that period. **Project activity** links to
   relevant discussions and events.
   See [project activity and on-wiki reports](tasks/project-activity.md)
   for the contributing sources and destinations.

Use the language menu to switch between English, 简体中文 and 繁體中文.
The choice is remembered. Wiki titles and source text can remain in their
original language. On narrow screens, open **Contents** beside the wordmark.
With the keyboard, use **Skip to content**, or open a navigation menu and
use the arrow keys, Home, End and Escape.

Hover over a heading or use Tab to reveal its **#** link on the left.
On touch screens the link stays visible. Select it to jump to the section
and copy a Toolforge wikilink without the language choice. The **#** by the
page title copies a link to the whole page. If clipboard access fails,
copy the selected text manually.

## Find an article or a translation opportunity

Open **Article lists** or follow an article count on the dashboard.

| Goal | Steps |
| --- | --- |
| Find a Chinese project article | Choose **Project articles** (`/article-list/`). Select grade and importance cells, narrow the title or contributor search, then open the article details to inspect saved assessment and revision evidence. |
| Find an English counterpart | Choose **English Wikipedia articles** (`/article-list-enwiki/`). Filter the English project and look in the Chinese title column for a saved match. |
| Trace a recognition | Use **High-quality articles** (`/quality-history/`) or **High-quality English Wikipedia articles** (`/quality-history-enwiki/`). Search the current list separately from recorded additions and removals. A page can appear more than once in the event history. |
| Find a topic missing in Chinese | Choose **Cross-language badges** (`/badges/`). Select badge types, a language and the missing Chinese article status. Apply filters, then follow the Wikidata QID or an edition link. An existing article without a project banner has its own status. |

On the badge page, an edition filter selects topics with a qualifying
badge in a chosen edition. The count and links cover all qualifying
non-Chinese editions for those topics. For search syntax, measurement
coverage and contributor definitions, see the
[article and quality guide](webservice/quality-analysis.md).

## Review proposed work

- In **Tools → Maintenance tag checks** (`/checks/`), open a repair
  summary and verify its evidence. A prepared repair can open a Wikipedia
  diff through the optional userscript. See
  [maintenance review](webservice/maintenance.md) for manual alternatives
  and expired proposals.
- In **Tools → Newsletter drafts** (`/newsletter/`), choose an issue or
  archive link and a saved data date. Check the coverage and generation
  time before copying a draft. Compare it with the linked destination.
  **Copy code** includes the data for the wiki chart module.
  See the [newsletter guide](webservice/newsletter.md).
- In **Tools → English Wikipedia newsletter**, open the
  [Chinese translations](#read-the-english-project-newsletter).

## Investigate a report

1. Follow **Operational status** in the footer to `/monitor/`.
   **Update status** shows report targets, results and scheduled checks.
   Follow a destination link to read the on-wiki report or select the
   status to inspect the latest recorded run.
2. For a particular attempt, open **Run history** and select a result
   from the last seven days in UTC. Check **Publication results** per
   destination. A completed run may have needed no edits. An unconfirmed
   save needs verification against the destination history before anyone
   retries it.
3. Under **Recorded actions**, follow a linked Parquet file to
   `/data/`. Check the source observation time, capture dates, schema and
   stored rows. A missing time or a null value is unknown. A file link can
   disappear when the saved capture is no longer available.
4. Choose **View run logs** to keep the run ID and UTC date, or open
   **Run logs** (`/logs/`) to search by date and keyword. Expand **Run ID**
   for an exact invocation. Use the archive below the results for whole
   activity or diagnostic segments. A truncated preview shows recent
   matches only. Selecting a filename opens the text and **Download**
   saves that segment.

If a section stays unavailable, record the page URL, language, UTC time
and any run ID. **About Aranami** (`/about/`) provides the source,
maintainer contact and [credits](webservice/branding.md). The
[web reference](webservice/frontend.md) covers saved data, request limits
and response formats.

## Read the English project newsletter

Open [English Wikipedia newsletter](https://aranami.toolforge.org/newsletter-enwiki/) under **Tools**.
Select a month to read the issue in Chinese or a title on its row to go
straight to that section. For example, [July 2008](https://aranami.toolforge.org/newsletter-enwiki/20080709/)
includes [writing about reception](https://aranami.toolforge.org/newsletter-enwiki/20080709/#feature).
Use **Previous** or **Next** to move between issues. **Index** returns
to the current issue's row in the archive.
The original links beside each title lead to English Wikipedia. The issue
pages identify the AI translation, original contributors and license.
These historical accounts reflect project practice at the time of writing.
