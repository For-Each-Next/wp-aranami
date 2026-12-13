# Newsletter collection

The Chinese newsletter workflow prepares quarterly and annual facts for manual
wiki publication. It reads project snapshots plus retained event, traffic,
registration and award evidence. It saves complete observations before updating
the current draft. The website renders those saved facts for editors.
[Newsletter drafts](../webservice/newsletter.md) explains editorial use.

## Issue lifecycle and cutoffs

`shared.newsletter` owns quarterly identities. Issue `2027-01` is issue 29,
covering October–December 2026, with a separate annual feature for all of 2026.
A bounded reader parses data literals in `Module:VGNL/data`. A negative date
year means cancelled, a missing day means draft, and a concrete day means
published. The saved lifecycle retains confirmed publication dates with the
registry revision. Malformed evidence preserves the previous complete result.
The issue's calendar defines its reporting interval.

Daily acquisition refreshes started unpublished issues, including delayed
issues after quarter end. Once the hourly recognition history is ready and
the DYK fetch has had its turn, the hub can collect the draft while the
dashboard refresh is still running. It reads the latest saved homepage
observations and leaves the dashboard's article introduction cache to its
writer. The October 2026 draft retires on 23 November 2026.
Its retained observations and source layouts remain available to other
consumers. From 1 January 2027, the oldest started unpublished quarterly
issue remains current until publication. April preparation begins at the
January rollover even when the January issue is pending. January's annual
feature becomes eligible on January 1 of the reviewed year.

Published or cancelled captures freeze. For the managed cycle starting with
2027-01, the public archive retains each confirmed issue through the day
before its first publication anniversary. Older generations and dated
observations remain durable. Historical event reads use an exclusive cutoff
capped at the period end. The new-page grade breakdown continues to use
current assessments with their own observation time until publication.

## Project observations

Daily collection uses the committed project dataset. Files name the completed
day; the exact-boundary reader accepts the following capture date. Legacy
assessment readers instead accept the completed date, so pre-cutover lookup
explicitly translates boundary minus one. Post-cutover reads require a
validated snapshot for the exact boundary.
[Storage](../data/storage.md#retained-historical-evidence) covers recovery.

Snapshot differences measure observed membership and assessment changes.
Article creation, promotion dates and revision counts have their own sources.
Annual endpoints use the capture from January 1 of the following year when
available. Membership observation times remain separate from register reads
and draft preparation times.

## Sources that remain independent

| Newsletter fact | Evidence |
|---|---|
| Stock counts, classes, importance | Committed project population at the selected boundary |
| Overview DYK and good-topic totals | Dated revisions of the project DYK and good-topic registers |
| Curated new-article counts | Register and year archive, restricted to completed dates within the issue |
| Quality/DYK/reviews | Exact talk histories, nomination/archive sources and durable milestones |
| Homepage appearances | Shared durable appearance evidence and saved homepage observations |
| Authorship | Retained listing-revision token attribution and explicit source roles |
| Popularity | Durable detailed daily Pageviews and exact calendar periods |
| Revision counts | Replica aggregation of available edits in the half-open year for pages with an eligible WikiProject class |
| Awards | Verified dated scoring source observations |

Retain article history, milestones and authorship across all required years.
Record nomination and main authorship as separate roles. Preserve explicit
non-main-author claims, all contributor token/share statistics and tied leading
authors. Fill DYK contributor fields from explicit evidence in supported
nomination records.

Hourly article acquisition reads Article history, including Bplus promotions,
and associated redirects. SQL checks the current talk revision against the
durable archive; unchanged revisions reuse retained evidence across month
boundaries and parser/alias changes. Routine updates trust archived facts and
preserve their original extraction contract. A changed SQL revision or missing
archived evidence requires source text and new processing. The archive retains
earlier revisions and successful batches across interruptions. Promotion dates
require dated history evidence and remain unknown when it is missing.

The new-article register can receive corrections after a quarter ends, so read
it at actual acquisition time for delayed drafts. Match exact titles, then
canonical titles/page IDs across moves, and join the selected assessments.
Keep registration and grade timestamps separate. Counts reconcile to
registered articles. Use grade observations for the selected historical
boundary and display missing grades as unassessed.

The main overview uses the October 2026 issue's seven rows. For the cumulative
DYK count, read the published total from the managed history region on the
project DYK register, including the older markers in revision 94673149. For
good topics, count distinct topic subpages transcluded under
`专题优良级话题` on the project topics page, as in revision 91798272. Read each
register at the exclusive boundary for the overview and again at the quarter
start for its delta. An absent or unsupported register supplies no count.

## Annual calculations

Annual quality cohorts count each article once at its surviving grade at that
year's boundary, using actual promotion and removal evidence through that
boundary. Dated counts require known dates. Current or exact-boundary grades
can gate the final year's cohort. Older years use their own evidence.
Keep FA/FL, A/AL, GA and Bplus distinctions in source facts.

Annual revision rankings use the current Video games WikiProject class from
PageAssessments. The replica query counts revisions for nonredirect pages in
the main namespace with a class listed under the project's article and list
grades. Eligibility applies before ordering the revision counts.
[WikiProject class definitions](https://zh.wikipedia.org/wiki/Template:WikiProject_Video_games/class/doc#条目页面)

DYK cumulative statistics count first appearances.
Completed quarter points and a separate current point extend an evidenced
historical baseline; December 31 appears once. Game-year classification uses
supported article categories at the cutoff, then verified infobox dates.
Unclassified subjects remain unclassified. Dated games precede observed
fictional-character, biography/company and exact `音乐` project memberships;
those current memberships retain independent timestamps.

Annual traffic starts January 1 and ends on the last supported completed date.
`data.pageviews` supplies measured daily rows and explicit
coverage; its annual calculation requires actual observations across the period.
Missing pages/days keep total coverage unknown while measured ranking entries
remain available. A formal period supersedes a retained historical period once
the formal coverage is complete.
Monthly winners from historical HOT/HOT-v2 reports must have exact calendar
intervals and retain their source revision. The temporary importer checks the
first four UTC days after month end for delayed publication and writes the
normal `data.newsletter.popularity` store. Readers use the saved periods once
accepted.

Annual ACG awards include all positive gains and mark every first-year scorer
with `N`; quarterly awards retain fifth-place ties and their ten-point newcomer
threshold. Community honors, feature prose and interview answers stay editorial.

## Persistence and reuse

`tasks.zhwiki.newsletter.refresh` coordinates acquisition;
its `collection` module prepares facts. `data.newsletter.observations` and
`data.newsletter.archive` persist them. `data.newsletter.schema` validates
reads. Updater renders wikitext and webservice presents it.

Saved files use flat names under `data/parsed/`.

| Record | File |
|---|---|
| Captured source facts | `newsletter--observations--<day>--observation-<time>.json` |
| Quarterly draft | `newsletter-drafts--<issue>--<day>--observation.json` |
| January annual feature | `newsletter-drafts--<issue>--annual-feature--<day>--metadata.json` |

Every retained date is a self-contained JSON observation with digest, actual
capture time and validated inline facts. Render it directly from those facts.
Changes to the collection contract make the active draft due for a new read.
Atomic catalogs index available dates and keep gaps unavailable.
Archive failure prevents replacing the current presentation. Annual and
quarterly availability are independent.

The current draft preview adds forecasts for the next two UTC dates from
saved featured, good and anniversary schedules and DYK queue estimates.
Confirmed homepage history and dated draft archives retain observed facts.

Revision readers check current ownership and visibility before parsing verified
local text. Retain article history, milestones, authorship and newsletter
archives while reports need their saved facts.

## Verified sources and wiki projection

Newsletter preparation selects figure providers based on each issue's
coverage. Historical evidence and structured observations use the same
provider interface. Calculations and rendering consume the saved facts.
Before retiring a historical input, verify coverage for its periods and
compare the rendered issues.

Keep wiki-specific interpretation in source owners. The established reference
contracts include VGNL data revision 93292299/module 92339407;
January annual feature 91016278; October quality draft 93279502;
Memo documentation 93779044; Piechart module 91397381; and Graph modules
95346885/95350043/95358684. Re-audit current source, docs, aliases and emitted
markup before changing these template contracts.

Retain the January feature's four ordered level-four data sections,
`內容評審`, `新章推薦`, `条目报告`, `榮譽表彰`. Use the current renderer for
all retained dates, explicit inline cutoff notices, native graph/pie contracts,
source-linked dates and blank editorial scaffolds. Unknown annual figures
render as complete placeholder sentences.

Annual features can require evidence predating the daily series. Preserve
original hashes and unknown fields for the periods still in use.

PageAssessments project titles are script-sensitive. Topic collection queries
an explicit vocabulary (`音乐` and `音樂`, `传记` and `傳記`, `虚构角色` and
`虛構角色`, plus `公司`) and preserves those raw database spellings through
acquisition. Annual preparation maps the listed spellings to canonical report
labels and removes duplicate memberships. Existing saved traditional labels
render under their corresponding topic.

January collection also reads the current issue's `專題` revision. Within
`新章推薦`, a subject listed in one recognized category uses that placement
before the game-year and subject-project rules. Match the links to observed
DYK titles. Preserve manual `角色與元素` subgroups in wiki order and collect
character and setting titles without a subgroup under its own `待分類`
when subgroups are present. An entry under the top-level `待分類` remains
eligible for automatic classification. Subjects with no usable placement or
automatic category go there. Counts, dates, and quality icons come from the
collected DYK observations.

Collection reads editorial placements at capture time, including for
unpublished drafts refreshed after the reporting period closes. Save each
accepted placement and the source revision with the annual review so archived
captures can render from their own observations.

Daily regeneration computes counts from refreshed metadata and prepared tables.
Reuse parsed layout metadata and bootstrap a missing layout once from the
established issue format. The Pageviews pass prepares
`data/parsed/newsletter-traffic.json` after 19:00 UTC. Newsletter collection
selects eligible saved annual and monthly values.
