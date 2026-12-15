"""Render empty editorial pages and a January annual data draft.

Annual sections follow the January 2027 draft (revision 96111751).
The draft banner and noteTA-lite call follow the audited October
2026 subpages.
Statistics use supplied annual facts and full missing-data sentences.
"""

# Authored Chinese output deliberately uses full-width punctuation.
# ruff: file-ignore[ambiguous-unicode-character-string]

from __future__ import annotations

import datetime as dt
import re
from operator import itemgetter
from typing import TYPE_CHECKING

import polars as pl

from data.newsletter.figures import (
    CHART_VARIANTS,
    annual_data_through,
    annual_figures,
    distribution_title,
    figure_filename,
)
from data.newsletter.grades import QUALITY_HISTORY_GRADES, annual_quality_rows
from shared.newsletter import (
    DYK_CHARACTER_CATEGORY,
    DYK_GAME_HEADING,
    DYK_GAME_UNCLASSIFIED,
    DYK_OTHER_HEADING,
    DYK_PROJECT_DATABASE_TITLES,
    DYK_PROJECTS,
    DYK_UNCLASSIFIED_HEADING,
    DYK_UNCLASSIFIED_SIMPLIFIED,
    ROOT,
    annual_dyk_category_labels,
)
from updater.services.newsletter_layout import draft_source_link

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from data.newsletter.figures import AnnualFigure
    from shared.newsletter import Issue

_GRADES = {
    "FA": "典范条目",
    "FL": "特色列表",
    "A": "甲级条目",
    "AL": "甲级列表",
    "GA": "优良条目",
    "Bplus": "乙上级条目",
    "FT": "典范话题",
    "GT": "优良话题",
}
_ANNUAL_QUALITY_GROUPS = (
    (("FA", "FL"), "[[PJ:VG/FA|典範內容]]"),
    (("A", "AL"), "[[PJ:VG/A|甲級內容]]"),
    (("GA",), "[[PJ:VG/GA|優良條目]]"),
    (("Bplus",), "[[PJ:VG/BPCA|乙上級條目]]"),
)
_DYK_PROJECT_CATEGORIES = {
    "虚构角色": DYK_CHARACTER_CATEGORY,
    "传记": "companies_and_people",
    "公司": "companies_and_people",
    "音乐": "music",
}
LITERAL_ESCAPES = str.maketrans({
    **{character: f"&#{ord(character)};" for character in "[]{}|\r\n"},
    "<": "&lt;",
    ">": "&gt;",
})
_MONTHS = 12
_FIRST_BAND_END = 2009
_SECOND_BAND_END = 2019
_ICON_GRADES = frozenset({"Bplus", "GA", "A", "AL", "FA", "FL"})
_CREDIT_GRADES = {
    "FA": "典範條目",
    "FL": "特色列表",
    "A": "甲級條目",
    "AL": "甲級列表",
    "GA": "優良條目",
    "Bplus": "乙上級條目",
    "FT": "典範話題",
    "GT": "優良話題",
}
_AWARD_THRESHOLD = 10
_NEWCOMER_BADGE = "{{Badge|N|good}}"


def _literal(value: object) -> str:
    """Escape source text for a wiki table cell or link label.

    Returns:
        Literal text with markup delimiters encoded.
    """
    text = str(value).translate(LITERAL_ESCAPES)
    return re.sub(r"'{2,}", lambda match: "&#39;" * len(match[0]), text)


def _link(title: str, label: str | None = None) -> str:
    """Render a literal title without transclusion or embeds.

    Returns:
        A safe link with an optional literal label.
    """
    target = _literal(title).lstrip(":")
    return f"[[:{target}|{_literal(label)}]]" if label else f"[[:{target}]]"


def _article(title: str, grade: str | None = None) -> str:
    """Mark verified Bplus-or-higher assessments before article links.

    Returns:
        The article link with its known quality icon, if applicable.
    """
    grade = "A" if grade == "AL" else grade
    icon = f"{{{{icon|{grade}}}}}&thinsp;" if grade in _ICON_GRADES else ""
    return icon + _link(title)


def _dated_articles(
    articles: Iterable[str],
    dates: Iterable[str | None],
) -> list[str]:
    """Append known article listing dates for manual draft editing.

    Args:
        articles: Rendered articles in listing-date order.
        dates: Corresponding ISO listing dates, with missing dates null.

    Returns:
        Articles followed by MMDD comments; unknown dates stay unmarked.
    """
    result = []
    for article, date in zip(articles, dates, strict=True):
        comment = f"<!-- {date[5:7]}{date[8:10]} -->" if date else ""
        result.append(article + comment)
    return result


def _count(value: object) -> str:
    """Distinguish an observed integer from missing statistics.

    Returns:
        A formatted integer or a blank missing-data slot.
    """
    return f"{value:,}" if type(value) is int else ""


def _annual_as_of(
    review: Mapping,
    *,
    data_through: str | None = None,
) -> str:
    """Mark the inclusive date covered by incomplete annual statistics.

    Args:
        review: Saved annual facts with an exclusive observation cutoff.
        data_through: Inclusive date for independently dated data.

    Returns:
        An inline date badge or an explicit missing-date placeholder.
    """
    day = annual_data_through(review, data_through=data_through)
    label = (
        f"截至{day.year}年{day.month}月{day.day}日"
        if day is not None
        else "截止日期待補"
    )
    return f"{{{{Badge|{label}}}}}  "


def _annual_intro(
    review: Mapping,
    sentence: str,
    *,
    partial: bool | None = None,
    data_through: str | None = None,
) -> str:
    """Prefix a figure or list's introduction with its coverage date.

    Args:
        review: Saved annual facts with the shared observation cutoff.
        sentence: Prose immediately preceding the figure or list.
        partial: Override the annual observation's incomplete status.
        data_through: Inclusive date for independently dated data.

    Returns:
        The introduction prefixed by a coverage mark when needed.
    """
    incomplete = not review.get("complete") if partial is None else partial
    return (
        _annual_as_of(review, data_through=data_through) if incomplete else ""
    ) + sentence


def _table(
    headers: tuple[str, ...],
    rows: list[list[str]],
    *,
    style: str = "",
) -> str:
    """Render already escaped cells as a simple sortable data table.

    Args:
        headers: Column labels ready for wikitext rendering.
        rows: Escaped cell values in display order.
        style: Trusted inline CSS for this generated table.

    Returns:
        Complete table wikitext.
    """
    attributes = f' style="{style}"' if style else ""
    lines = [
        '{| class="wikitable sortable"' + attributes,
        *(f'! scope="col" | {header}' for header in headers),
    ]
    for cells in rows:
        lines.append("|-")
        lines.extend("| " + cell if cell else "|" for cell in cells)
    lines.append("|}")
    return "\n".join(lines)


def _banner(issue: Issue, suffix: str) -> str:
    """Reuse the verified draft and Chinese conversion templates.

    Returns:
        The issue-specific draft notice and conversion call.
    """
    return (
        "{{mbox\n"
        "| image=[[File:Schedule (cropped).jpg|50px|link=|"
        "class=notpageimage skin-invert-image|編寫中]]\n"
        f"| text=此為草稿，預定於{issue.year}年{issue.month}月出刊，"
        f"歡迎[[WikiProject talk:電子遊戲/簡訊#{issue.value}|討論]]和編輯。"
        f"{draft_source_link(issue.value, suffix)}\n"
        "}}\n\n{{noteTA-lite|G1=電子遊戲}}\n\n"
    )


def _invitation(issue: Issue) -> str:
    """Open the feature's comment preload with an empty heading.

    Returns:
        A new-section button using the verified newsletter preload.
    """
    url = (
        f"{{{{fullurl:{ROOT}/{issue.value}/專題"
        f"|action=edit&section=new&preload={ROOT}/preload}}}}"
    )
    return (
        "<center>{{Clickable button 2|1=📝&nbsp;新增感想|url="
        + url
        + "|class=mw-ui-progressive"
        + "}}</center>"
    )


def _quality(review: Mapping) -> tuple[str, str]:
    """Render separate quality lists and author-credit table.

    Returns:
        Promotions in listing-date order and the author-credit table.
        Empty article groups are omitted.
    """
    changes = review.get("quality_changes")
    frame = (
        pl
        .DataFrame(
            changes or [],
            schema={
                "date": pl.String,
                "title": pl.String,
                "grade": pl.String,
                "action": pl.String,
                "nominator": pl.String,
                "main_author": pl.Boolean,
                "authors": pl.List(pl.String),
            },
        )
        .filter(pl.col("action") == "added")
        .sort("date", "title", "grade", nulls_last=True)
    )
    groups = {
        row["grade"]: row
        for row in frame
        .unique(["grade", "title"], keep="first", maintain_order=True)
        .group_by("grade")
        .agg(pl.col("title"), pl.col("date"))
        .iter_rows(named=True)
    }
    lines = []
    for grade, label in _GRADES.items():
        if grade not in groups:
            continue
        titles = groups[grade]["title"]
        count = (
            str(len(titles)) if changes is not None and grade != "GT" else ""
        )
        if titles:
            count = str(len(titles))
        icon_grade = "A" if grade == "AL" else grade
        lines.append(
            f"* {{{{icon|{icon_grade}}}}}&thinsp;'''{label}（{count}）'''："
            + "、".join(
                _dated_articles(
                    map(_link, titles),
                    groups[grade]["date"],
                ),
            ),
        )
    return "\n".join(lines), _credits(frame)


def _credits(changes: pl.DataFrame) -> str:
    """Credit nominators and explain explicit authorship differences.

    Returns:
        The reference table with nominators preferred over computed
        authors. Missing nominators fall back directly to known primary
        text contributors; notices require both identities to be known.
    """
    contributions = (
        changes
        .with_columns(
            pl
            .when(pl.col("nominator").is_null())
            .then(pl.col("authors"))
            .otherwise(pl.concat_list("nominator"))
            .alias("editor"),
            pl
            .col("grade")
            .replace_strict(
                {"FA": 0, "FL": 0, "A": 1, "AL": 1, "GA": 2, "Bplus": 3},
                default=4,
            )
            .alias("grade_order"),
        )
        .explode("editor", empty_as_null=True)
        .unique(
            [
                "editor",
                "title",
                "grade",
                "main_author",
                "authors",
                "nominator",
            ],
            keep="first",
            maintain_order=True,
        )
        .group_by("editor")
        .agg(
            pl
            .struct(
                "title",
                "grade",
                "main_author",
                "authors",
                "nominator",
                "date",
            )
            .sort_by("grade_order", "date", "title", nulls_last=True)
            .alias("articles"),
            pl.col("title").n_unique().alias("count"),
            *(
                pl
                .col("title")
                .filter(pl.col("grade") == grade)
                .n_unique()
                .alias(grade)
                for grade in _CREDIT_GRADES
            ),
        )
        .sort(
            "count",
            "FA",
            "GA",
            "Bplus",
            "editor",
            descending=[True, True, True, True, False],
        )
        .with_columns(
            pl
            .struct("count", "FA", "GA", "Bplus")
            .rank("min", descending=True)
            .alias("rank"),
            pl.len().over("count", "FA", "GA", "Bplus").alias("rank_span"),
        )
    )
    rows = []
    previous_rank = None
    for row in contributions.iter_rows(named=True):
        articles = []
        dates = []
        for article in row["articles"]:
            text = _article(article["title"], article["grade"])
            if article["main_author"] is False:
                text += "（非主編）"
            authors = article["authors"]
            if (
                authors
                and article["nominator"]
                and article["nominator"] not in authors
            ):
                text += "{{small|主要文字貢獻者為" + _users(authors) + "。}}"
            articles.append(text)
            dates.append(article["date"])
        editor = (
            _link("User:" + row["editor"], row["editor"])
            if row["editor"]
            else ""
        )
        summary = "、".join(
            f"{row[grade]}篇{label}"
            for grade, label in _CREDIT_GRADES.items()
            if row[grade]
        )
        listing = "\n".join([
            "{{collapsible list| titlestyle = font-weight: normal;",
            f"  | title = {summary}",
            *(f"  | {text}" for text in _dated_articles(articles, dates)),
            "  }}",
        ])
        cells = [editor, listing]
        if row["rank"] != previous_rank:
            attributes = 'style="text-align: center;"'
            if row["rank_span"] > 1:
                attributes += f' rowspan="{row["rank_span"]}"'
            cells.insert(0, f"{attributes} | {row['rank']}")
        rows.append(cells)
        previous_rank = row["rank"]
    return _table(
        ("#", "編者", "條目"),
        rows,
        style=(
            "margin-left: auto; margin-right: auto; "
            "min-width: max(80%, 255px); "
            "width: 864px; max-width: 100%;"
        ),
    ) + (
        "\n注：名單依照總條目數排序；總數相同的，"
        "再先後按照典範、優良、乙上級內容數排列。"
    )


def _users(users: list[str]) -> str:
    """Format prepared contributor names as literal user links.

    Returns:
        A compact comma-separated attribution.
    """
    return "、".join(_link("User:" + user, user) for user in users)


def _dyk_category_line(
    marker: str,
    label: str,
    row: dict | None,
) -> str:
    """Format one DYK group with its own article count.

    Returns:
        A list bullet with grade icons and confirmed appearance dates.
    """
    if row is None:
        return f"{marker} '''{label}（0）'''：（無）"
    text = "、".join(
        _dated_articles(
            map(_article, row["title"], row["grade"], strict=True),
            row["date"],
        ),
    )
    return f"{marker} '''{label}（{len(row['title'])}）'''：{text}"


def _dyk_category_list(
    grouped: pl.DataFrame,
    year: int,
    character_subgroups: list[str],
) -> str:
    """Project category totals and editorial subgroups in draft order.

    Returns:
        The complete DYK list with any unresolved titles last.
    """
    categories = annual_dyk_category_labels(year)
    by_category = {
        (row["category"], row["subcategory"]): row
        for row in grouped.iter_rows(named=True)
    }
    counts = dict(
        grouped
        .group_by("category")
        .agg(pl.col("title").list.len().sum())
        .iter_rows(),
    )
    game_count = sum(
        counts.get(key, 0)
        for key, (marker, _) in categories.items()
        if marker == "**"
    )
    lines = [f"* '''{DYK_GAME_HEADING}（{_count(game_count)}）'''："]
    for key, (marker, label) in categories.items():
        if key != DYK_CHARACTER_CATEGORY:
            lines.append(
                _dyk_category_line(
                    marker, label, by_category.get((key, None))
                ),
            )
            continue
        lines.append(f"* '''{label}（{_count(counts.get(key, 0))}）'''：")
        subgroups = dict.fromkeys((
            *character_subgroups,
            DYK_OTHER_HEADING,
            None,
        ))
        subgroups.pop(DYK_UNCLASSIFIED_SIMPLIFIED, None)
        lines.extend(
            _dyk_category_line(
                "**",
                _literal(subgroup) if subgroup else DYK_UNCLASSIFIED_HEADING,
                by_category.get((key, subgroup)),
            )
            for subgroup in subgroups
        )
    if None in counts:
        lines.append(
            _dyk_category_line(
                "*",
                DYK_UNCLASSIFIED_HEADING,
                by_category[None, None],
            ),
        )
    return "\n".join(lines)


def _dyk(review: Mapping, year: int) -> str:
    """Apply saved DYK placements before automatic categories.

    Returns:
        Game periods, subject groups and their pending placements.
    """
    records = review.get("dyk")
    if records is None:
        return "本年度新條目推薦名單待補充。"
    if not records:
        return "* （無）"
    frame = (
        pl
        .DataFrame(
            records or [],
            schema={
                "date": pl.String,
                "title": pl.String,
                "is_game": pl.Boolean,
                "contributors": pl.List(pl.String),
                "release_year": pl.Int32,
                "grade": pl.String,
                "projects": pl.List(pl.String),
                "category": pl.String,
                "subcategory": pl.String,
            },
        )
        .sort("date", "title")
        .unique("title", keep="first", maintain_order=True)
    )
    release_year = pl.col("release_year")
    game = (
        pl
        .when(release_year <= _FIRST_BAND_END)
        .then(pl.lit("game_before_2010"))
        .when(release_year <= _SECOND_BAND_END)
        .then(pl.lit("game_2010s"))
        .when(release_year < year)
        .then(pl.lit("game_recent"))
        .when(release_year == year)
        .then(pl.lit("game_current"))
        .otherwise(pl.lit(DYK_GAME_UNCLASSIFIED))
    )
    topic = pl.coalesce([
        pl
        .when(
            pl.any_horizontal([
                pl.col("projects").list.contains(spelling)
                for spelling, label in DYK_PROJECT_DATABASE_TITLES.items()
                if label == project
            ]),
        )
        .then(pl.lit(_DYK_PROJECT_CATEGORIES[project]))
        .otherwise(None)
        for project in DYK_PROJECTS
    ])
    grouped = (
        frame
        .with_columns(
            pl.coalesce(
                pl.col("category"),
                pl.when(pl.col("is_game")).then(game).otherwise(topic),
            ).alias("category"),
            # Older captures could name this pending subgroup.
            pl.col("subcategory").replace(DYK_UNCLASSIFIED_SIMPLIFIED, None),
        )
        .group_by("category", "subcategory")
        .agg(pl.col("title"), pl.col("grade"), pl.col("date"))
    )
    return _dyk_category_list(
        grouped,
        year,
        review.get("dyk_character_subgroups", []),
    )


def _figure_file(issue_year: int, number: int, options: str) -> str:
    """Place the localized filenames in File2.

    Returns:
        One wikitext image with the supplied caption and layout options.
    """
    files = "|".join(
        f"{variant}={figure_filename(issue_year, number, variant)}"
        for variant in CHART_VARIANTS
    )
    return f"{{{{File2|{files}|{options}|class=skin-invert-image}}}}"


def _draft_chart(
    issue_year: int,
    number: int,
    options: str,
    parts: Iterable[str],
) -> str:
    """Keep every replaceable chart on two adjacent source lines.

    Returns:
        The commented File2 call followed by the complete live chart.
    """
    image = _figure_file(issue_year, number, options)
    return f"<!-- {image} -->\n" + " ".join(parts)


def _quality_pie_parts(chart: AnnualFigure) -> tuple[str, ...]:
    """Project one saved quality distribution into the wiki chart.

    Returns:
        Template parts with the original counts, labels and colors.
    """
    labels = [f"{series.label}：{series.counts[0]}" for series in chart.series]
    return (
        "{{Graph:Chart",
        "| type = pie | width = 220 | height = 250",
        f"| title = {chart.title}",
        "| x = " + ", ".join(labels),
        "| y1 = "
        + ", ".join(str(series.counts[0]) for series in chart.series),
        "| colors = " + ", ".join(series.color for series in chart.series),
        "| legend = true | showValues = false",
        "}}",
    )


def _quality_charts(
    review: Mapping,
    year: int,
    current: AnnualFigure | None,
) -> str:
    """Pair the wiki's current quality chart with the previous image.

    Returns:
        Wikitext charts and their coverage introduction.
    """
    records = sorted(
        annual_quality_rows(review, year),
        key=itemgetter("year"),
        reverse=True,
    )
    if not records:
        return ""
    charts = []
    for row in records:
        issue_year = row["year"] + 1
        options = f"350px|center|{distribution_title(row['year'])}"
        if row["year"] == year and current is not None:
            chart = _draft_chart(
                issue_year,
                current.number,
                options,
                _quality_pie_parts(current),
            )
        else:
            chart = _figure_file(issue_year, 3, options)
        charts.append(f"  <div>\n{chart}\n  </div>")
    return (
        _annual_intro(
            review,
            "各年度條目品質分布如下：",
            partial=any(row["provisional"] for row in records),
        )
        + '\n<div style="display: grid; '
        "grid-template-columns: "
        "repeat(auto-fill, minmax(min(100%, 380px), 380px)); "
        "column-gap: 0.2em; margin-left: auto; margin-right: auto; "
        'justify-content: center; max-width: calc(760px + 0.3em);">\n'
        + "\n".join(charts)
        + "\n</div>"
    )


def _grade_shares(current: Mapping | None, previous: Mapping | None) -> str:
    """Compare stub, Start and C shares across two distributions.

    Returns:
        Paired article and list shares when their totals are known.
    """

    def shares(counts: Mapping) -> tuple[float, float, float]:
        """Combine the article and list grades for each share.

        Returns:
            Percentages of the same observed total.
        """
        total = sum(counts.values())
        return (
            (counts["stub"] + counts["sl"]) / total * 100,
            (counts["start"] + counts["list"]) / total * 100,
            (counts["c"] + counts["cl"]) / total * 100,
        )

    def comparison(after: float, before: float) -> str:
        """Describe observed shares and year-on-year direction.

        Returns:
            The change in percentage points to one decimal place.
        """
        change = round(after - before, 1)
        if change == 0:
            return "與去年持平"
        direction = "上升" if change > 0 else "下降"
        return f"較去年{direction}{abs(change):.1f}個百分點"

    if not current or not any(current.values()):
        return "小作品級、初級和丙級內容的占比資料待補充。"
    stub, start, c = shares(current)
    pair = f"初級、丙級內容分別占{start:.1f}%和{c:.1f}%"
    if not previous or not any(previous.values()):
        return f"小作品級內容占{stub:.1f}%，{pair}。去年占比資料待補充。"
    old_stub, old_start, old_c = shares(previous)
    start_change = comparison(start, old_start)
    c_change = comparison(c, old_c)
    changes = (
        f"均{start_change}"
        if start_change == c_change
        else f"前者{start_change}，後者{c_change}"
    )
    return (
        f"小作品級內容占{stub:.1f}%，{comparison(stub, old_stub)}。"
        f"{pair}，{changes}。"
    )


def _assessment_prose(review: Mapping, year: int) -> str:
    """Report grade shares and the change in B-class content.

    Returns:
        Observed comparisons and complete missing-data sentences.
    """
    records = {
        row["year"]: row["counts"]
        for row in review.get("quality_statistics") or []
    }
    current, previous = records.get(year), records.get(year - 1)
    lead = "條目質量方面，" + _grade_shares(current, previous)
    if not current:
        known = (
            f"去年年末共有{_count(previous['b'] + previous['bl'])}篇。"
            if previous
            else ""
        )
        return lead + "乙級內容今年的數量待補充。" + known
    total = current["b"] + current["bl"]
    if not previous:
        return lead + f"乙級內容共{_count(total)}篇，去年數量待補充。"
    before = previous["b"] + previous["bl"]
    if total == before:
        return lead + f"乙級內容共{_count(total)}篇，與去年年末持平。"
    direction = "增至" if total > before else "減至"
    return (
        f"{lead}乙級內容由去年年末的{_count(before)}篇"
        f"{direction}{_count(total)}篇。"
    )


def _article_growth_prose(
    review: Mapping,
    year: int,
    current: int | None,
    previous: int | None,
) -> str:
    """Describe observed article totals and their year-on-year change.

    Args:
        review: Saved annual observations and actual collection dates.
        year: Calendar year being reviewed.
        current: Observed article total, or none when unavailable.
        previous: Previous year-end total, or none when unavailable.

    Returns:
        Natural growth prose with explicit missing-data sentences.
    """
    delta = (
        current - previous
        if type(current) is int and type(previous) is int
        else None
    )
    start = dt.date(year, 1, 1)
    year_days = (dt.date(year + 1, 1, 1) - start).days
    data_through = (
        str(review["overview_observed_at"])[:10]
        if review.get("overview_observed_at")
        else None
    )
    boundary = annual_data_through(review, data_through=data_through)
    elapsed_days = (
        min(year_days, max(0, (boundary - start).days + 1))
        if boundary is not None
        else 0
    )
    days = year_days if review.get("complete") else elapsed_days or None
    timing = f"截至{year}年年末" if review.get("complete") else "本年度統計中"
    if current is None:
        introduction = "本年度條目總數與增長統計待補充。"
        if previous is not None:
            introduction += f"去年年末共有{_count(previous)}篇條目。"
    elif previous is None:
        introduction = (
            f"{timing}，電子遊戲專題共有{_count(current)}篇條目。"
            "去年年末的條目總數與本年度增長統計待補充。"
        )
    elif delta == 0:
        introduction = (
            f"{timing}，電子遊戲專題共有{_count(current)}篇條目，"
            f"與去年年末的{_count(previous)}篇持平"
            + (
                "，日均淨增長為0.00篇。"
                if days is not None
                else "。日均增長統計待補充。"
            )
        )
    else:
        direction = "增長" if delta > 0 else "減少"
        introduction = (
            f"{timing}，電子遊戲專題共有{_count(current)}篇條目，"
            f"較去年年末的{_count(previous)}篇淨{direction}"
            f"{_count(abs(delta))}篇"
            + (
                f"，日均淨{direction}{abs(delta) / days:.2f}篇。"
                if days is not None
                else "。日均增長統計待補充。"
            )
        )
    return _annual_intro(review, introduction, data_through=data_through)


def _annual_ranking(
    rows: list[str] | None,
    *,
    introduction: str,
    missing: str,
    empty: str,
    marker: str = "",
) -> str:
    """Render rankings while preserving unavailable observations.

    Args:
        rows: Rendered ranking entries, or none when unavailable.
        introduction: Prose introducing an observed nonempty ranking.
        missing: Complete sentence for unavailable observations.
        empty: Complete sentence for an observed empty ranking.
        marker: Inline coverage mark prefixed to the list introduction.

    Returns:
        Ranking columns or the corresponding missing-data sentence.
    """
    if rows is None:
        return missing
    return (
        marker
        + (introduction if rows else empty)
        + "\n{{div col|colwidth=25em}}\n"
        + ("\n".join(rows) if rows else "* （無）")
        + "\n{{div col end}}"
    )


def _article_report(  # ruff: ignore[too-many-locals]
    review: Mapping,
    year: int,
    distribution: AnnualFigure | None,
) -> str:
    """Render annual reference prose and measured popularity rankings.

    Returns:
        Formula, quality charts, monthly winners, and two top-25 lists.
        Incomplete observations retain their measured date intervals.
    """
    current = (review.get("overview") or {}).get("total")
    previous = (review.get("previous_overview") or {}).get("total")
    records = review.get("quality_statistics") or []
    if previous is None:
        baseline = next((r for r in records if r["year"] == year - 1), None)
        if baseline:
            previous = sum(baseline["counts"].values())
    days = (dt.date(year + 1, 1, 1) - dt.date(year, 1, 1)).days
    parts = [
        _article_growth_prose(review, year, current, previous),
        _assessment_prose(review, year),
        _quality_charts(review, year, distribution),
        _annual_intro(
            review,
            "以下是各月瀏覽量最高的條目：",
        ),
    ]
    months = {r["month"]: r for r in review.get("monthly_popularity") or []}
    monthly = []
    for month in range(1, _MONTHS + 1):
        row = months.get(month)
        text = (
            _link(row["title"])
            + f"<small>（日均{row['views'] / row['days']:,.0f}次浏览）</small>"
            if row
            else "本月資料待補充。"
        )
        label = f"{month}月"
        if row and row.get("revision_id"):
            label = _link(
                f"Special:PermaLink/{row['revision_id']}#月瀏覽量",
                label,
            )
        monthly.append(f"* {label}：{text}")
    parts.append(
        "{{div col|colwidth=25em}}\n"
        + "\n".join(monthly)
        + "\n{{div col end}}",
    )
    popularity = review.get("annual_popularity")
    if popularity and not (
        popularity["start"] == f"{year}-01-01"
        and popularity["start"] <= popularity["end"] <= f"{year}-12-31"
    ):
        popularity = None
    period_label = f"{year}年"
    count = popularity.get("article_count") if popularity else current
    total = popularity.get("total_views") if popularity else None
    interval_days = (
        (
            dt.date.fromisoformat(popularity["end"])
            - dt.date.fromisoformat(popularity["start"])
        ).days
        + 1
        if popularity
        else days
    )
    if type(count) is int and type(total) is int:
        popularity_prose = (
            f"{period_label}，专题{count / 10000:.2f}万篇条目的总浏览量为"
            f"{total / 10000:,.0f}万，"
            f"日均总浏览量为{total / interval_days / 10000:.1f}万。"
        )
    elif type(total) is int:
        popularity_prose = (
            f"{period_label}，專題總瀏覽量為{total / 10000:,.0f}萬，"
            f"日均總瀏覽量為{total / interval_days / 10000:.1f}萬。"
            "參與統計的條目數待補充。"
        )
    elif type(count) is int:
        popularity_prose = ""
    else:
        popularity_prose = "本年度瀏覽量統計待補充。"
    if popularity_prose:
        parts.append(popularity_prose)
    parts.append(  # ruff: ignore[repeated-append]
        _annual_ranking(
            [
                f"# {_link(row['title'])}：{row['views']:,}次浏览"
                f"<small>（日均{row['views'] / interval_days:,.0f}次）</small>"
                for row in popularity["items"][:25]
            ]
            if popularity is not None
            else None,
            introduction=(
                f"以下列出{year}年瀏覽量前25名；"
                "前200名可參見"
                "[[WikiProject:电子游戏/热门条目#年瀏覽量|熱門條目頁]]："
            ),
            missing="本年度瀏覽量排行待補充。",
            empty="本年度沒有可列出的瀏覽量排行紀錄。",
            marker=(
                _annual_as_of(review, data_through=popularity["end"])
                if popularity and popularity.get("provisional")
                else ""
            ),
        ),
    )
    parts.append(
        _annual_ranking(
            [
                f"# {_link(row['title'])}：{row['revisions']:,}笔修订"
                for row in review["revision_ranking"][:25]
            ]
            if review.get("revision_ranking") is not None
            else None,
            introduction="以下列出本年度修訂筆數前25名的條目：",
            missing="本年度修訂次數排行待補充。",
            empty="本年度沒有可列出的修訂次數紀錄。",
            marker=_annual_as_of(review) if not review.get("complete") else "",
        ),
    )
    return "\n\n".join(part for part in parts if part)


def _awards(review: Mapping) -> str:
    """List every supplied annual score and verified newcomer marker.

    Returns:
        Blank manual honors followed by the ACG score list.
    """
    newcomers = set(review.get("newcomers") or [])
    awards = review.get("awards")
    if awards is None:
        summary = "本年度ACG專題獎得分統計待補充。"
    else:
        summary = f"年内共有{len(awards)}名编辑获得ACG专题奖得分。"
        if awards and review.get("newcomers") is None:
            summary += "首次得分者與首次獲獎人數待補充。"
        elif awards:
            first_awards = sum(
                row["total"] >= _AWARD_THRESHOLD
                for row in awards
                if row["user"] in newcomers
            )
            summary += (
                f"其中{len(newcomers)}名編者首次得分，"
                f"{first_awards}名首次達到10分。"
            )
    introduction = "ACG專題獎年度得分名單如下"
    if awards and newcomers:
        introduction += f"，首次得分者以{_NEWCOMER_BADGE}標記"
    lines = [
        "社群表彰：",
        "本年度社群表彰資料待補充。",
        "",
        summary,
        "",
        _annual_intro(review, introduction + "："),
        "{{div col|colwidth=25em}}",
    ]
    for row in review.get("awards") or []:
        marker = _NEWCOMER_BADGE if row["user"] in newcomers else ""
        gained = (
            f"共得{_count(row['gained'])}分"
            if type(row.get("gained")) is int
            else "本年度得分待補充。"
        )
        total = (
            f"<small>（累計分數{_count(row['total'])}分）</small>"
            if type(row.get("total")) is int
            else "；累計分數待補充。"
        )
        lines.append(
            f"# {_link('User:' + row['user'], row['user'])}："
            + gained
            + total
            + marker,
        )
    if not awards:
        lines.append("年度得分名單待補充。" if awards is None else "* （無）")
    lines.append("{{div col end}}")
    return "\n".join(lines)


def _quality_history_parts(chart: AnnualFigure) -> list[str]:
    """Project prepared yearly cohorts into a wiki stacked bar chart.

    Returns:
        The chart title, integer axes and original grade series.
    """
    positive = tuple(series for series in chart.series if any(series.counts))
    displayed = positive or chart.series[:1]
    legend = "true" if positive else "false"
    peak = max(
        sum(value or 0 for value in values)
        for values in zip(
            *(series.counts for series in displayed),
            strict=True,
        )
    )
    limit = max(50, (peak + 9) // 10 * 10)
    parts = [
        "{{Graph:Chart",
        f"| title = {chart.title}",
        "| type = stackedrect | width = 600 | height = 300",
        "| xType = string | x = " + ", ".join(map(str, chart.axis)),
    ]
    for index, series in enumerate(displayed, start=1):
        counts = ", ".join(
            "null" if count is None else str(count) for count in series.counts
        )
        parts.append(f"| y{index} = {counts} | y{index}Title = {series.label}")
    parts.extend((
        "| colors = " + ", ".join(series.color for series in displayed),
        f"| legend = {legend} | interactive = true | animate = true",
        "| xAxisAngle = -30 | xAxisTitle = 年份",
        (
            "| yAxisTitle = 入選篇數 | yType = integer "
            f"| yAxisMin = 0 | yAxisMax = {limit} | yGrid = true"
        ),
        "}}",
    ))
    return parts


def _milestone_charts(
    review: Mapping,
    issue_year: int,
    figures: Mapping[int, AnnualFigure],
) -> tuple[str, str]:
    """Render milestone graphs with commented PNG alternatives.

    Returns:
        Wikitext for both milestone figures and their coverage notices.
    """
    quality = ""
    if chart := figures.get(1):
        quality = (
            _annual_intro(review, "歷年高品質條目入選數量如下：")
            + '\n<div class="center" '
            'style="max-width: 100%; overflow-x: auto; text-align: center;">\n'
            + _draft_chart(
                issue_year,
                chart.number,
                f"600px|center|{chart.title}",
                _quality_history_parts(chart),
            )
            + "\n</div>"
        )
    chart = figures.get(2)
    if chart is None:
        return quality, "尚未取得累計新條目推薦數量的完整歷史資料。"
    caption = _annual_intro(
        review,
        chart.title,
        partial=not review.get("complete") or chart.data_through is not None,
        data_through=chart.data_through,
    )
    series = chart.series[0]
    frame = (
        "{{Image frame | align = right | width = 400",
        "| content = {{Graph:Chart | type = area | width = 400 | height = 250",
        "| xType = date | x = " + ", ".join(map(str, chart.axis)),
        "| y1 = " + ", ".join(map(str, series.counts)),
        f"| colors = {series.color} | xAxisTitle = 日期 | yAxisTitle = 條目數",
        "}}",
        f"| caption = {caption}",
        "}}",
    )
    return quality, _draft_chart(
        issue_year,
        chart.number,
        f"thumb|right|upright=1.4|{caption}",
        frame,
    )


def _quality_summary(review: Mapping, year: int) -> str:
    """Summarize annual quality cohorts and their measured change.

    Returns:
        Linked positive quality groups or full-sentence placeholders.
        Comparisons require both yearly totals to be observed.
    """
    history = review.get("quality_year_ends")
    counts = next(
        (row["grades"] for row in history or [] if row["year"] == year),
        None,
    )
    previous = next(
        (
            sum(row["grades"][grade] for grade in QUALITY_HISTORY_GRADES)
            for row in history or []
            if row["year"] == year - 1
        ),
        None,
    )
    if history == []:
        counts = dict.fromkeys(QUALITY_HISTORY_GRADES, 0)
        previous = 0
    total = (
        sum(counts[grade] for grade in QUALITY_HISTORY_GRADES)
        if counts is not None
        else None
    )
    changes = review.get("quality_changes")
    if history is None and changes is not None:
        observation = (
            pl
            .from_dicts(
                changes,
                schema={
                    "title": pl.String,
                    "grade": pl.String,
                    "action": pl.String,
                },
            )
            .filter(
                (pl.col("action") == "added")
                & pl.col("grade").is_in(QUALITY_HISTORY_GRADES),
            )
            .select(
                pl.col("title").n_unique().alias("total"),
                *(
                    pl
                    .col("title")
                    .filter(pl.col("grade") == grade)
                    .n_unique()
                    .alias(grade)
                    for grade in QUALITY_HISTORY_GRADES
                ),
            )
            .row(0, named=True)
        )
        total = observation.pop("total")
        counts = observation
    if counts is None or total is None:
        return _annual_intro(
            review,
            f"{year}年度高品質條目的總數及各級內容數量待補充。",
        )
    groups = (
        (sum(counts[grade] for grade in grades), label)
        for grades, label in _ANNUAL_QUALITY_GROUPS
    )
    details = "、".join(
        label + _count(count) + "篇" for count, label in groups if count
    )
    summary = f"{year}年度，專題共誕生或升格高品質條目{_count(total)}篇"
    if details:
        summary += "，其中" + details
    if previous is not None:
        difference = total - previous
        if difference:
            direction = "增加" if difference > 0 else "減少"
            summary += (
                f"，總數較去年{_count(previous)}篇{direction}"
                f"{_count(abs(difference))}篇"
            )
        else:
            summary += f"，總數與去年{_count(previous)}篇持平"
    return _annual_intro(review, summary + "。")


def _dyk_summary(review: Mapping, year: int) -> str:
    """Keep the annual reference's numerical DYK introduction.

    Returns:
        Distinct annual DYK counts without invented prior observations.
    """
    rows = review.get("dyk")
    summary = "[[WikiProject:电子游戏/认证条目/DYK|新條目推薦]]方面，"
    if rows is None:
        summary += f"{year}年的首頁展示統計待補充。"
    else:
        count = (
            pl
            .from_dicts(rows, schema={"title": pl.String})
            .select(pl.col("title").n_unique())
            .item()
        )
        summary += f"{year}年有{count}篇条目登上首页展示。"
    previous = review.get("previous_dyk_count")
    summary += (
        f"去年共有{_count(previous)}篇條目登上首頁展示。"
        if type(previous) is int
        else "去年的首頁展示統計待補充。"
    )
    return summary + (
        "\n\n" + _annual_intro(review, "本年度新條目推薦名單如下：")
        if rows is not None
        else ""
    )


def _annual(issue: Issue, review: Mapping) -> str:
    """Build the annual reference layout with blank editorial prose.

    Returns:
        Annual wikitext without introductions or editor comments.
    """
    year = issue.year - 1
    figures = annual_figures(review, year)
    quality_chart, dyk_chart = _milestone_charts(review, issue.year, figures)
    quality_list, author_table = _quality(review)
    if quality_list:
        quality_list = (
            _annual_intro(review, "新入選或晉級條目如下：")
            + "\n"
            + quality_list
        )
    elif review.get("quality_changes") is not None:
        quality_list = "本年度名單未收錄新增的高品質條目。"
    else:
        quality_list = "本年度高品質條目的具體名單待補充。"
    quality_section = "\n\n".join(
        part
        for part in (
            _quality_summary(review, year),
            quality_chart,
            quality_list,
            _annual_intro(review, "主要貢獻者如下：") + "\n" + author_table,
        )
        if part
    )
    sections = [
        _invitation(issue),
        (
            f"== 專題報導兼訪談：{year}年年終回顧 ==\n\n"
            "{{WikiProject:電子遊戲/簡訊/年终回顾导航模板}}\n"
            ": {{small|数据总结：[[:User:Example|Example]]}}"
        ),
        "=== 引言 ===",
        "==== 內容評審 ====\n\n" + quality_section,
        "==== 新章推薦 ====\n\n"
        + dyk_chart
        + "\n\n"
        + _dyk_summary(review, year)
        + "\n\n"
        + _dyk(review, year),
        "==== 条目报告 ====\n\n"
        + _article_report(review, year, figures.get(3)),
        "==== 榮譽表彰 ====\n\n" + _awards(review),
        _invitation(issue),
        (
            "[[Category:電子遊戲專題簡訊報導]]\n"
            "[[Category:電子遊戲專題簡訊訪談]]"
        ),
    ]
    return _banner(issue, "專題") + "\n\n".join(sections)


def render_editorial(issue: Issue, facts: Mapping) -> dict[str, str]:
    """Prepare editorial templates or January's annual feature.

    Args:
        issue: Validated publication month.
        facts: Prepared issue facts with an optional annual observation.

    Returns:
        Wikitext by suffix; January has no separate interview page.
    """
    if issue.month == 1:
        return {
            "專題": render_annual_feature(
                issue,
                facts.get("year_review") or {},
            ),
        }
    return {
        suffix: _banner(issue, suffix)
        + f"== {heading}：待定 ==\n\n<!-- 在此編寫{heading}。 -->\n\n"
        + f"[[Category:電子遊戲專題簡訊{category}]]"
        for suffix, heading, category in (
            ("專題", "專題報導", "報導"),
            ("訪談", "訪談", "訪談"),
        )
    }


def render_annual_feature(issue: Issue, year_review: Mapping) -> str:
    """Render January's annual page independently of quarterly drafts.

    Args:
        issue: January publication reviewing the preceding year.
        year_review: Saved annual observations supplied by the runtime.

    Returns:
        Complete original feature wikitext ready for daily capture.

    Raises:
        ValueError: The publication is not a January issue.
    """
    if issue.month != 1:
        message = "Annual features require a January issue."
        raise ValueError(message)
    return _annual(issue, year_review)
