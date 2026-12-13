"""Read English video-game assessments and their Chinese Wikidata links.

These batched, read-only queries share the existing Replica adapter and
return typed Polars frames for the English key-article report service.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl
from pywikibot.site import Namespace
from sqlalchemy import (
    Integer,
    String,
    and_,
    case,
    cast,
    column,
    func,
    literal,
    or_,
    select,
    table,
)

from shared.sources.quarry import Replica, tables

if TYPE_CHECKING:
    from collections.abc import Sequence

LABEL_LANG_PRIORITY = (
    "zh-tw",
    "zh-cn",
    "zh-hk",
    "zh-sg",
    "zh-my",
    "zh-mo",
    "zh-hant",
    "zh-hans",
    "zh",
    "yue",
)
_BATCH_SIZE = 500
_EN_SCHEMA = {
    "page_id": pl.Int64,
    "en_title": pl.String,
    "qid": pl.String,
    "en_defaultsort": pl.String,
    "en_displaytitle": pl.String,
    "en_class": pl.String,
    "en_importance": pl.String,
    "en_reviews": pl.String,
}
REVIEW_CATEGORIES = {
    "Wikipedia_featured_article_candidates": "FAC",
    "Wikipedia_featured_list_candidates": "FLC",
    "Good_article_nominees": "GAN",
    "Good_article_reassessment_nominees": "GAR",
    "Wikipedia_featured_article_review_candidates": "FAR",
    "Wikipedia_featured_list_removal_candidates": "FLRC",
}
_TALK_SCHEMA = {
    "page_id": pl.Int64,
    "talk_page_id": pl.Int64,
    "oldid": pl.Int64,
}
_SITELINK_SCHEMA = {"item_id": pl.Int64, "zh_title": pl.String}
_LABEL_SCHEMA = {"item_id": pl.Int64, "lang": pl.String, "label": pl.String}
_EN_COUNTERPART_SCHEMA = {
    "page_id": pl.Int64,
    "english_title": pl.String,
    "english_grade": pl.String,
}
_ZH_SCHEMA = {
    "zh_title": pl.String,
    "zh_is_redirect": pl.Int64,
    "zh_class": pl.String,
    "zh_importance": pl.String,
}
_TERM_TYPE = table(
    "wbt_type",
    column("wby_id", Integer),
    column("wby_name", tables.BinaryDecoder(45)),
)


def _project_title(
    replica: Replica,
    candidates: Sequence[str],
    keyword: str,
) -> str:
    """Find a preferred assessment project, then a substring match.

    Args:
        replica: Site replica providing assessment projects.
        candidates: Exact project names in preference order.
        keyword: Fallback literal substring of the project title.

    Returns:
        The first matching project title.

    Raises:
        ValueError: If no assessment project matches.
    """
    project = tables.PageAssessmentsProjects.__table__.c
    title = project.pap_project_title
    exact = replica.query(
        select(title.label("project_title"))
        .where(title.in_(candidates))
        .order_by(
            case(
                *(
                    (title == candidate, rank)
                    for rank, candidate in enumerate(candidates)
                ),
                else_=len(candidates),
            ),
        )
        .limit(1),
        schema_overrides={"project_title": pl.String},
    ).collect()
    if not exact.is_empty():
        return str(exact.item(0, "project_title"))
    fallback = replica.query(
        select(title.label("project_title"))
        .where(cast(title, String).contains(keyword, autoescape=True))
        .group_by(title)
        .order_by(func.count().desc(), title)
        .limit(1),
        schema_overrides={"project_title": pl.String},
    ).collect()
    if not fallback.is_empty():
        return str(fallback.item(0, "project_title"))
    message = f"No video-game assessment project found on {replica.project}."
    raise ValueError(message)


def fetch_en_key_pages(members: pl.DataFrame | None = None) -> pl.DataFrame:
    """Read important or quality English video-game articles.

    Returns:
        Stable page IDs, titles, item IDs, display/sort values,
        and assessments.
    """
    replica = Replica("enwiki")
    title = (
        _project_title(replica, ("Video games",), "Video")
        if members is None
        else None
    )
    page = tables.Page.__table__
    assessment = tables.PageAssessments.__table__
    project = tables.PageAssessmentsProjects.__table__
    item = tables.PageProps.__table__.alias("item")
    sort = tables.PageProps.__table__.alias("sort")
    display = tables.PageProps.__table__.alias("display")
    talk = tables.Page.__table__.alias("review_talk")
    links, category = tables.Categorylinks, tables.Linktarget
    reviews = (
        select(
            talk.c.page_title.label("review_title"),
            func.group_concat(
                case(
                    REVIEW_CATEGORIES,
                    value=category.lt_title,
                ).distinct(),
            ).label("en_reviews"),
        )
        .select_from(category)
        .join(links, links.cl_target_id == category.lt_id)
        .join(talk, talk.c.page_id == links.cl_from)
        .where(
            category.lt_namespace == Namespace.CATEGORY,
            category.lt_title.in_(tuple(REVIEW_CATEGORIES)),
            talk.c.page_namespace == 1,
        )
        .group_by(talk.c.page_title)
        .subquery("current_reviews")
    )
    relation = page
    if members is None:
        relation = relation.join(
            assessment,
            assessment.c.pa_page_id == page.c.page_id,
        ).join(project, project.c.pap_project_id == assessment.c.pa_project_id)
    elif members.is_empty():
        return pl.DataFrame(schema=_EN_SCHEMA)
    relation = (
        relation
        .join(
            item,
            and_(
                item.c.pp_page == page.c.page_id,
                item.c.pp_propname == "wikibase_item",
            ),
        )
        .outerjoin(
            sort,
            and_(
                sort.c.pp_page == page.c.page_id,
                sort.c.pp_propname == "defaultsort",
            ),
        )
        .outerjoin(
            display,
            and_(
                display.c.pp_page == page.c.page_id,
                display.c.pp_propname == "displaytitle",
            ),
        )
    )
    relation = relation.outerjoin(
        reviews,
        reviews.c.review_title == page.c.page_title,
    )
    statement = (
        select(
            page.c.page_id,
            page.c.page_title.label("en_title"),
            item.c.pp_value.label("qid"),
            sort.c.pp_value.label("en_defaultsort"),
            display.c.pp_value.label("en_displaytitle"),
            (
                assessment.c.pa_class if members is None else literal(None)
            ).label("en_class"),
            (
                assessment.c.pa_importance
                if members is None
                else literal(None)
            ).label("en_importance"),
            reviews.c.en_reviews,
        )
        .select_from(relation)
        .where(
            page.c.page_namespace == 0,
            page.c.page_is_redirect == 0,
            and_(
                project.c.pap_project_title == title,
                or_(
                    assessment.c.pa_importance.in_(("Top", "High")),
                    assessment.c.pa_class.in_(("FA", "FL", "GA")),
                    reviews.c.en_reviews.is_not(None),
                ),
            )
            if members is None
            else page.c.page_id.in_(members["page_id"].to_list()),
        )
    )
    result = replica.query(statement, schema_overrides=_EN_SCHEMA).collect()
    if members is None:
        return result
    return (
        result
        .drop("en_title", "en_class", "en_importance")
        .join(
            members.select(
                "page_id",
                pl.col("page_title").alias("en_title"),
                pl.col("pa_class").alias("en_class"),
                pl.col("pa_importance").alias("en_importance"),
            ),
            on="page_id",
            how="inner",
            validate="1:1",
        )
        .filter(
            pl.col("en_importance").is_in(["Top", "High"])
            | pl.col("en_class").is_in(["FA", "FL", "GA"])
            | pl.col("en_reviews").is_not_null(),
        )
        .select(*_EN_SCHEMA)
    )


def fetch_en_talk_revisions(page_ids: Sequence[int]) -> pl.DataFrame:
    """Read corresponding English talk-page IDs and latest revisions.

    Args:
        page_ids: Stable English article identifiers in the report.

    Returns:
        Article IDs with nullable talk-page and revision identifiers.
        Articles without talk pages remain present.
    """
    identifiers = sorted(set(page_ids))
    if not identifiers:
        return pl.DataFrame(schema=_TALK_SCHEMA)
    replica = Replica("enwiki")
    page = tables.Page.__table__
    talk = page.alias("talk")
    frames = [
        replica.query(
            select(
                page.c.page_id,
                talk.c.page_id.label("talk_page_id"),
                talk.c.page_latest.label("oldid"),
            )
            .select_from(
                page.outerjoin(
                    talk,
                    and_(
                        talk.c.page_namespace == 1,
                        talk.c.page_title == page.c.page_title,
                    ),
                ),
            )
            .where(
                page.c.page_namespace == 0,
                page.c.page_id.in_(
                    identifiers[offset : offset + _BATCH_SIZE],
                ),
            )
            .order_by(page.c.page_id),
            schema_overrides=_TALK_SCHEMA,
        ).collect()
        for offset in range(0, len(identifiers), _BATCH_SIZE)
    ]
    return pl.concat(frames)


def fetch_wikidata_sitelinks(item_ids: Sequence[int]) -> pl.DataFrame:
    """Read Chinese Wikipedia sitelinks for item IDs in bounded batches.

    Args:
        item_ids: Numeric IDs, including removed report items.

    Returns:
        Unique item IDs and Chinese display titles in ``zh_title``.
    """
    replica = Replica("wikidatawiki")
    items = sorted(set(item_ids))
    link = tables.WbItemsPerSite.__table__.c
    frames = [
        replica.query(
            select(
                link.ips_item_id.label("item_id"),
                link.ips_site_page.label("zh_title"),
            )
            .where(
                link.ips_site_id == "zhwiki",
                link.ips_item_id.in_(items[offset : offset + _BATCH_SIZE]),
            )
            .order_by(link.ips_item_id),
            schema_overrides=_SITELINK_SCHEMA,
        ).collect()
        for offset in range(0, len(items), _BATCH_SIZE)
    ]
    if not frames:
        return pl.DataFrame(schema=_SITELINK_SCHEMA)
    return (
        pl
        .concat(frames)
        .with_columns(
            pl.col("zh_title").str.replace_all("_", " ", literal=True),
        )
        .unique("item_id", keep="first", maintain_order=True)
    )


def fetch_wikidata_labels(item_ids: Sequence[int]) -> pl.DataFrame:
    """Read the first available preferred-language label for each item.

    Args:
        item_ids: Numeric Wikidata item identifiers.

    Returns:
        Item IDs and labels selected using ``LABEL_LANG_PRIORITY``.
    """
    replica = Replica.wikidata_terms()
    items = sorted(set(item_ids))
    item = tables.WbtItemTerms.__table__
    term = tables.WbtTermInLang.__table__
    language = tables.WbtTextInLang.__table__
    value = tables.WbtText.__table__
    relation = (
        item
        .join(term, item.c.wbit_term_in_lang_id == term.c.wbtl_id)
        .join(language, term.c.wbtl_text_in_lang_id == language.c.wbxl_id)
        .join(value, language.c.wbxl_text_id == value.c.wbx_id)
        .join(_TERM_TYPE, term.c.wbtl_type_id == _TERM_TYPE.c.wby_id)
    )
    frames = [
        replica.query(
            select(
                item.c.wbit_item_id.label("item_id"),
                language.c.wbxl_language.label("lang"),
                value.c.wbx_text.label("label"),
            )
            .select_from(relation)
            .where(
                _TERM_TYPE.c.wby_name == "label",
                language.c.wbxl_language.in_(LABEL_LANG_PRIORITY),
                item.c.wbit_item_id.in_(items[offset : offset + _BATCH_SIZE]),
            ),
            schema_overrides=_LABEL_SCHEMA,
        ).collect()
        for offset in range(0, len(items), _BATCH_SIZE)
    ]
    if not frames:
        return pl.DataFrame(schema={"item_id": pl.Int64, "label": pl.String})
    return (
        pl
        .concat(frames)
        .with_columns(
            pl
            .col("lang")
            .replace_strict(
                {
                    language: rank
                    for rank, language in enumerate(LABEL_LANG_PRIORITY)
                },
                default=len(LABEL_LANG_PRIORITY),
                return_dtype=pl.Int64,
            )
            .alias("rank"),
        )
        .sort("item_id", "rank", maintain_order=True)
        .unique("item_id", keep="first", maintain_order=True)
        .select("item_id", "label")
    )


def fetch_zh_page_states(zh_titles: Sequence[str]) -> pl.DataFrame:
    """Read Chinese article redirects and video-game assessments.

    Args:
        zh_titles: Chinese page titles in display form.

    Returns:
        Unique titles, redirect flags, classes, and importance values.
    """
    titles = sorted({title.replace(" ", "_") for title in zh_titles})
    if not titles:
        return pl.DataFrame(schema=_ZH_SCHEMA)
    replica = Replica("zhwiki")
    title = _project_title(replica, ("电子游戏",), "电子游戏")
    page = tables.Page.__table__
    assessment = tables.PageAssessments.__table__
    project = tables.PageAssessmentsProjects.__table__
    assessed = (
        select(
            assessment.c.pa_page_id,
            assessment.c.pa_class,
            assessment.c.pa_importance,
        )
        .select_from(
            assessment.join(
                project,
                project.c.pap_project_id == assessment.c.pa_project_id,
            ),
        )
        .where(project.c.pap_project_title == title)
        .subquery("video_games")
    )
    frames = [
        replica.query(
            select(
                page.c.page_title.label("zh_title"),
                page.c.page_is_redirect.label("zh_is_redirect"),
                assessed.c.pa_class.label("zh_class"),
                assessed.c.pa_importance.label("zh_importance"),
            )
            .select_from(
                page.outerjoin(
                    assessed,
                    assessed.c.pa_page_id == page.c.page_id,
                ),
            )
            .where(
                page.c.page_namespace == 0,
                page.c.page_title.in_(titles[offset : offset + _BATCH_SIZE]),
            ),
            schema_overrides=_ZH_SCHEMA,
        ).collect()
        for offset in range(0, len(titles), _BATCH_SIZE)
    ]
    return (
        pl
        .concat(frames)
        .with_columns(
            pl.col("zh_title").str.replace_all("_", " ", literal=True),
        )
        .unique("zh_title", keep="first", maintain_order=True)
    )


def english_counterparts(page_ids: list[int]) -> pl.DataFrame:
    """Read English sitelinks and their Video games assessments.

    Returns:
        Chinese page IDs with English titles and available grades.
    """
    links = english_sitelinks(page_ids)
    if links.is_empty():
        return pl.DataFrame(schema=_EN_COUNTERPART_SCHEMA)
    grades = _english_counterpart_grades(links["english_title"].to_list())
    return links.join(
        grades,
        on="english_title",
        how="left",
        validate="m:1",
    ).select(list(_EN_COUNTERPART_SCHEMA))


def _page_items(wiki: str, page_ids: Sequence[int]) -> pl.DataFrame:
    """Resolve subject page IDs on one replica to numeric Wikidata IDs.

    Returns:
        Source page IDs and their observed item IDs.
    """
    props = tables.PageProps
    return (
        Replica(wiki)
        .query(
            select(
                props.pp_page.label("page_id"),
                props.pp_value.label("qid"),
            ).where(
                props.pp_page.in_(page_ids),
                props.pp_propname == "wikibase_item",
            ),
            schema_overrides={"page_id": pl.Int64, "qid": pl.String},
        )
        .collect()
        .with_columns(
            pl
            .col("qid")
            .str.extract(r"^Q([1-9][0-9]*)$")
            .cast(pl.Int64)
            .alias("item_id"),
        )
        .drop_nulls("item_id")
        .select("page_id", "item_id")
    )


def chinese_counterparts(page_ids: list[int]) -> pl.DataFrame:
    """Find Chinese mainspace counterparts and their project grades.

    Returns:
        English page IDs with the canonical Chinese title and nullable
        Chinese Video games assessment for each nonredirect article.
    """
    links = chinese_sitelinks(page_ids)
    states = fetch_zh_page_states(links["zh_title"].to_list())
    return links.join(
        states.filter(pl.col("zh_is_redirect") == 0),
        on="zh_title",
        validate="m:1",
    ).select("page_id", "zh_title", "zh_class")


def chinese_sitelinks(page_ids: list[int]) -> pl.DataFrame:
    """Join English subject IDs through Wikidata to Chinese sitelinks.

    Returns:
        English page IDs and recorded Chinese sitelink display titles.
    """
    if not page_ids:
        return pl.DataFrame(
            schema={"page_id": pl.Int64, "zh_title": pl.String}
        )
    items = _page_items("enwiki", page_ids)
    links = fetch_wikidata_sitelinks(items["item_id"].to_list())
    return items.join(links, on="item_id", validate="m:1").select(
        "page_id", "zh_title"
    )


def english_sitelinks(page_ids: list[int]) -> pl.DataFrame:
    """Join Chinese subject IDs through Wikidata to English sitelinks.

    Returns:
        Chinese page IDs and exact English sitelink titles.
    """
    schema = {"page_id": pl.Int64, "english_title": pl.String}
    if not page_ids:
        return pl.DataFrame(schema=schema)
    items = _page_items("zhwiki", page_ids)
    if items.is_empty():
        return pl.DataFrame(schema=schema)
    site = tables.WbItemsPerSite
    links = (
        Replica("wikidatawiki")
        .query(
            select(
                site.ips_item_id.label("item_id"),
                site.ips_site_page.label("english_title"),
            ).where(
                site.ips_item_id.in_(items["item_id"].to_list()),
                site.ips_site_id == "enwiki",
            ),
            schema_overrides={"item_id": pl.Int64, "english_title": pl.String},
        )
        .collect()
    )
    links = links.with_columns(
        pl.col("english_title").str.replace_all(" ", "_", literal=True),
    )
    return items.join(
        links,
        on="item_id",
        how="inner",
        validate="m:1",
    ).select(
        "page_id",
        "english_title",
    )


def _english_counterpart_grades(titles: list[str]) -> pl.DataFrame:
    """Return the English Video games grade for each assessed title.

    Returns:
        Titles with their current project assessment.
    """
    page, assessment = tables.Page, tables.PageAssessments
    project = tables.PageAssessmentsProjects
    return (
        Replica("enwiki")
        .query(
            select(
                page.page_title.label("english_title"),
                assessment.pa_class.label("english_grade"),
            )
            .select_from(page)
            .join(assessment, assessment.pa_page_id == page.page_id)
            .join(project, project.pap_project_id == assessment.pa_project_id)
            .where(
                page.page_namespace == Namespace.MAIN,
                page.page_title.in_(titles),
                project.pap_project_title == "Video games",
            ),
            schema_overrides={
                "english_title": pl.String,
                "english_grade": pl.String,
            },
        )
        .collect()
    )
