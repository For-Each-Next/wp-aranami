# Reviewing newsletter drafts

Open `/newsletter/` to inspect drafts for `WikiProject:電子遊戲/簡訊/YYYY-MM`
and its subpages. The interface supports English, Simplified Chinese and
Traditional Chinese. The draft stays in Chinese. The preview generates
wikitext from saved observations and leaves the wiki and archive unchanged.

## Select the evidence

The **Query** [accordion](https://doc.wikimedia.org/codex/latest/components/demos/accordion.html)
starts open in both the native and Vue views. Its **Issue** radio buttons
sit below the group label, side by side where space permits. The current
draft is marked in the choice text. **Data date** and its date input
follow on separate lines at every width when the issue has saved dates
or a date has been requested. Collapsing the panel keeps both selections.
Without JavaScript each form has its own submit button.

1. Choose the publication month under **Issue**. Switching issues clears
   the previous date. From January 2027 the default favors the oldest
   pending managed issue whose quarter has started. A new quarter can
   appear while the preceding issue is still current.
2. Leave the issue undated for the latest draft or choose **Data date**
   for a saved day. **Data as of** includes that UTC day. **Generated**
   shows the observation or capture time. Choose the date explicitly
   when comparing a past draft with a later correction.
3. Use the archive links for recent publications. Check the
   [publication window](../tasks/newsletter.md) if a link expires.

For example, these requests select different views when captures exist.

| Request | Evidence |
| --- | --- |
| `/newsletter/?issue=2027-04` | Latest draft covering January to March |
| `/newsletter/?issue=2027-04&date=2027-02-28` | Quarter through February |
| `/newsletter/?issue=2027-01&date=2026-06-30` | Annual feature only |
| `/newsletter/?issue=2027-01&date=2026-12-31` | Fourth quarter and year |

January has one date picker for both calendars. A date before October
can supply only the annual feature. Use at most one date parameter.
Without `issue`, `date` selects the issue following that quarter and
`feature_date` selects the following January. The latter works only
for January issues.

For an open, incomplete issue, the undated preview includes future
featured articles, featured lists and good articles from the same
28-day schedule as the dashboard's MP group. Use the two-day forecast
for other sections and for older dashboards without that schedule.
List future appearances with observed ones within the issue's quarter.
In `典優內容`, put `预定` before a scheduled date link and the grade
after it. In `古今风云`, place news, anniversaries and homepage
popularity in one list. All three homepage sections put an article on
one line, ordered by its earliest appearance. Group its dates by column,
put each link on the date text and append the Traditional Chinese column
name directly after its dates. Use the dated anniversary page for scheduled
anniversaries.
The linked dates for `動態熱門` open the matching fixed revision of
`Wikipedia:动态热门`.
The preview can show today's confirmed **Recent deaths** from the same
dashboard. The cutoff badge for `古今风云` names the additional day,
as in `截至2026年12月15日，另含12月16日最近逝世`. A current entry needs
a display date within the issue and a permanent revision link. The
stored daily cutoff, statistics and archive are independent of this
preview.
Dated, published, cancelled and completed drafts use only saved issue
evidence.

## Review each destination

Expand the page title above **Copy code** to see the source. The highlighted
view shows markup. Use MediaWiki preview to check template expansion.

The draft banner links back to the chosen issue. The heading anchors
`#newsletter-heading-1` through `#newsletter-heading-5` identify the main
page, announcements, quality content, feature and interview respectively.
The feature keeps `#newsletter-heading-4` even when it is the only draft
available. Each link opens the latest available data for its issue.

- Check the main page's issue number, navigation, dates and totals.
  Compare `/宣告` with the current announcements, homepage appearances,
  new articles and awards. A link such as `12月16日，「最近逝世」欄目`
  should open the matching display revision. Check for `* （暫無）` in
  empty homepage lists. Cutoff and coverage badges precede the
  introduction outside the columns, including on dated previews.
  Check `/特優內容` for dated additions and
  removals. The generator reuses parsed layouts and can preserve the
  current `公告` section. Compare all three pages with the latest wiki
  text to protect newer edits.
- Write the feature and interview in `/專題` and `/訪談`. January combines
  both on `/專題`. Replace example credits, blank introductions and
  placeholders. Check unclassified DYK entries and missing sources.
- Check new articles against the current Chinese Article List by UTC
  creation date through the last completed day. A deleted page disappears
  from the monthly figures and the pie together on the next daily capture.
- Preview the [newsletter charts](../tasks/newsletter.md#draw-the-newsletter-charts)
  on Chinese Wikipedia with `Module:PJ:VG/NL/graph` installed. Check the
  new article pie against the monthly counts and the totals above each
  year's stack. Check the DYK cutoff in the title and the Article List
  date in the source comment. Compare appearances on the left with
  creations on the right. A repeated appearance counts again. Check
  each annual pie's cumulative legend and classification tooltips
  against its own year. Hover and tab through the
  marks in light and dark mode. Check axis contrast, tooltips and
  wrapping on narrow screens. The code contains the chart data.
  No separate figure files or uploads are needed.

**Get explicit maintainer authorization before any live change.** Use
**View page** to compare the target and **Copy code** to copy its whole draft.
If clipboard access fails, the browser selects the source for Ctrl+C or
Command+C. With [aranami-helper](https://aranami.toolforge.org/aranami-helper.user.js)
installed in Tampermonkey, choose **Edit page** to put the selected issue, subpage and
data date's complete draft into the matching Chinese Wikipedia source editor
and open its native diff. The prepared summary attributes the draft's data
date and ends with `[[toolforge:aranami|🌀]]`.

The helper transfers the exact displayed draft, including its displayed line
breaks, in a short-lived, single-use browser ticket. It checks the title, namespace, native full-page
source form, current revision and untouched editor fields. An existing
editor draft, conflict or mismatched target stops the handoff. Review and
merge the changes in the diff before choosing whether to save. The helper
only opens the diff. Without the helper, **Edit page** opens the normal
editor with an attributed summary for manual pasting. Updating
`Module:PJ:VG/NL/data` is a separate editorial action.

## If the preview fails

- A failed issue switch can leave the previous draft visible. Check
  the selected issue and page title before copying. Reload the intended
  URL or use the ordinary form with JavaScript disabled.
- **Draft unavailable** means no usable facts for that selection. Try a
  listed day. HTTP 400 indicates an invalid issue, repeated parameter or
  date outside the period. HTTP 404 can mean a retired or expired issue.
- HTTP 503 indicates a saved-data read failure. An explicit saved date
  may still work if the current observation is damaged. Report the URL,
  issue and date to the maintainer. For missing files, check the
  `newsletter-daily` logs. Browser requests cannot regenerate them.

See the [request handler](../../src/webservice/server.py)
and [copy controls](../../src/webservice/public_html/newsletter.js).
