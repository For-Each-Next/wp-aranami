# Assessment profiles

Assessment values belong to a specific wiki and project. A page can have
different class and importance in another project. PageAssessments database
output is the source standard; stored `pa_class` and `pa_importance` retain their
original strings. Consumers resolve display codes from the selected profile.

`shared.assessment_profiles.assessment_profile(wiki, project)` selects an exact
project definition, then the site default, then lossless observed values. JSON
files under `src/shared/profiles/assessments/` contain the audited definitions.
The Chinese and English site defaults follow their local grading guides.
[Chinese page assessment](https://zh.wikipedia.org/wiki/Wikipedia:页面评级) and
[English content assessment](https://en.wikipedia.org/wiki/Wikipedia:Content_assessment#Grades)

Use `class_label` and `importance_label` for exact raw lookup. Use `resolve`
and `code` for reads that accept declared aliases or `expression` for the
same mapping in Polars. Unknown labels remain unchanged and unclassified.
Null stays null. An explicit project profile supplies the full vocabulary.

## Video games on zhwiki

The `zhwiki-video-games:1` profile separates each value's database label, code,
long name and short name. For example:

| Database value | Code | Long name | Short name |
|---|---|---|---|
| 典范 | FA | 典范级 | 典范 |
| 特色列表 | FL | 特色列表级 | 特表 |
| 甲 | A | 甲级 | 甲 |
| 甲级列表 | AL | 甲级列表级 | 甲表 |
| 优良 | GA | 优良级 | 优良 |
| 乙上 | Bplus | 乙上级 | 乙上 |
| 乙 | B | 乙级 | 乙 |
| 乙级列表 | BL | 乙级列表级 | 乙表 |
| 丙 | C | 丙级 | 丙 |
| 丙级列表 | CL | 丙级列表级 | 丙表 |
| 初 | Start | 初级 | 初 |
| 列表 | List | 列表级 | 列表 |
| 小作品 | Stub | 小作品级 | 小级 |
| 小列表 | SL | 小列表级 | 小表 |
| 未评 | Unassessed | 未评级 | 未评 |

The table defines the complete **article-type grade** vocabulary and its order.
`消歧义` and `同类索引` are non-article types even in namespace 0. The other
observed non-article labels are `草稿`, `文件`, `分类`, `模板`, `主题`, `专题`,
`重定向` and `非条目`. Each observation retains namespace, assessment type
and actual redirect status separately.

The importance profile contains `极高`, `高`, `中`, `低`, `未知`, `不适用`,
with corresponding codes `Top`, `High`, `Mid`, `Low`, `Unknown`, `NA`.
Long names add `重要度`; short names retain the raw labels. Unknown observations
remain null and are distinct from the observed label `未知`.

The declared vocabulary and order apply to every capture, including grades
with zero observed rows.

`/api/config` exposes structured profile records for consumers. An unaudited
taskforce uses its site default. Sites without an audited profile use
observed-only declarations. Chinese site defaults include grades such as 丁
and 小小作品. English empty class is recorded as an empty string and displayed
as unassessed. Unrecognized project values such as `YStart` remain unchanged.

## Storage and display

`encode_assessments(frame, profile=...)` applies the chosen source declaration
to class/importance columns before writing Parquet Enum. It appends every
extra raw label to the declaration. `decode_assessments` restores
String columns at the reader boundary. Decode independently encoded tables
before joins. Null, empty string and each explicit label remain distinct.
Unscoped or derived report tables use their observed labels. Raw source
tables select their wiki/project definition explicitly.

Daily manifests retain the profile identity and actual stored Enum declarations,
including extras. When a Parquet reader returns String columns, the reader
restores the saved Enum declarations before checking integrity. Older generic
report tables retain their original declarations and labels.

Display codes, long/short names, ordering and colors come from the selected
profile. `color` defines the grade's audited default; named `color_variants`
preserve established chart styles where they differ. `profile.color(...)` and
Polars `expression(..., field="color")` use the same metadata. Unverified
colors remain null.

Keep article/list grades in factual aggregations when a newsletter groups A/AL
or B/BL for display. Use the event's own source evidence for an article's
creation, promotion or deletion. The saved-data guide defines snapshot identity,
dates and observation semantics. [Saved data](storage.md)

## Literal assessment history

The rating-history collector reads explicit Video games classes and the verified
page-header banner-shell inheritance rule. A nonblank project class takes
precedence; missing or blank values may inherit one literal header shell class.
The shell can wrap the project banner or appear separately in the header.
Only the effective value of shell parameter `1` supplies nested banners.
If multiple active Video games banners yield valid classes, use the highest
class in the project profile. A project banner with neither class is
unassessed. Use the recorded class declaration for history. Ambiguous,
dynamic and unsupported evidence remains unknown when no class can be
resolved, including automatic classifications that require present-day state.

The contract is pinned to Video games banner/class revisions
[92848131](https://zh.wikipedia.org/w/index.php?oldid=92848131) and
[92848137](https://zh.wikipedia.org/w/index.php?oldid=92848137), WPBannerMeta
[91444890](https://zh.wikipedia.org/w/index.php?oldid=91444890), banner shell
[95284439](https://zh.wikipedia.org/w/index.php?oldid=95284439), and PJBSClass
modules [95173400](https://zh.wikipedia.org/w/index.php?oldid=95173400) and
[95173398](https://zh.wikipedia.org/w/index.php?oldid=95173398).

Parquet retains exact talk heads, parser identities, completed ranges and
resumable parent cursors. Reconsider an unsupported head when the talk head,
class or parser changes. Transient request failures and budget deferrals remain
retryable. The article revision at or before a proved assessment supplies the
recorded cutoff for the B-Class date.
