"""Collect recently signed topics on every project-associated talk page.

Topics qualify through an identified comment within the last 30 days.
The project talk page treats level-three headings as individual topics.
Banner edits and template-contained archived DYK votes cannot create
activity. Chinese Wikipedia moves closed community reviews, including
good article nominations, to article talk pages. The move notice links
to the original review source. Current and older peer-review markup
uses the same notice (revisions 95779168, 94856651, 94268618 and
94265815). Project reviews can be closed in place with an archive
wrapper (revision 96137886).
All subject namespaces participate alongside the central project
talk page. Each finding retains its source revision and comment anchor.
"""

from __future__ import annotations

import datetime as dt
import logging
import operator
from functools import partial
from itertools import batched, takewhile
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import mwparserfromhell
import polars as pl
from mwparserfromhell.nodes import Heading
from mwparserfromhell.wikicode import Wikicode
from pywikibot import Page
from pywikibot.exceptions import Error
from pywikibot.site import Namespace

from data.website import read_timestamp, recent_project_closure
from shared.assessment_profiles import assessment_profile
from shared.config import PROJECT_TALK_PAGES
from shared.review_sources import (
    DISCUSSION_TEXT_LIMIT,
    DISCUSSION_VARIANTS,
)
from shared.sources.discussions import (
    DISCUSSION_BATCH_SIZE,
    convert_discussion_texts,
    fallback_discussion_text,
    read_comments,
)
from shared.sources.quarry.revisions import page_info
from shared.sources.revisions import has_revision_cache
from shared.support.titles import page_url
from tasks.zhwiki.review_cache import DISCUSSION_SCHEMA, ReviewCache
from tasks.zhwiki.reviews import (
    _activity,
    _plain_heading,
    _row,
    _section_anchors,
    _signed_comments,
    _url,
    _username,
    archived_project_review,
    archived_review,
    review_move_notices,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOGGER = logging.getLogger(__name__)
_PROJECT_TALK = PROJECT_TALK_PAGES["zhwiki"]
_REQUEST_LIMIT = 4 * len(DISCUSSION_VARIANTS)
_TOPIC_LEVEL = 2
_SUBTOPIC_LEVEL = 3
_ASSESSMENTS = assessment_profile("zhwiki", "电子游戏")


def activity_start(now: dt.datetime) -> dt.datetime:
    """Return the inclusive boundary of the preceding 30 days.

    Args:
        now: Aware collection time.

    Returns:
        The same instant exactly 30 days earlier, independent of month
        length and month-end dates.
    """
    return now - dt.timedelta(days=30)


def _topics(code: Wikicode, talk: str) -> Iterator[Wikicode]:
    """Read discussion sections from the verified talk source.

    Yields:
        Each section with only the activity it owns. On the project
        talk page, each level-two topic ends at its first subtopic.
    """
    project_talk = talk == _PROJECT_TALK
    levels = (
        [_TOPIC_LEVEL, _SUBTOPIC_LEVEL] if project_talk else [_TOPIC_LEVEL]
    )
    for section in code.get_sections(levels=levels, include_lead=False):
        if project_talk and section.nodes[0].level == _TOPIC_LEVEL:
            yield Wikicode(
                list(
                    takewhile(
                        lambda node: (
                            not isinstance(node, Heading)
                            or node.level != _SUBTOPIC_LEVEL
                        ),
                        section.nodes,
                    ),
                ),
            )
        else:
            yield section


def talk_topics(
    text: str,
    *,
    talk: str,
    url: Callable[[str], str],
    include_results: bool = False,
) -> list[dict]:
    """Extract signed topics while omitting closed reviews.

    Args:
        text: Current source wikitext at a verified revision.
        talk: Canonical talk-page title.
        url: URL builder bound to the same wiki client.
        include_results: Return dated reviews for separate retention.

    Returns:
        Topic identities and observed activity. Opening prose remains
        unknown until the same revision's rendered body is acquired.
    """
    code = mwparserfromhell.parse(text)
    anchors = _section_anchors(code)
    result = []
    subject = talk.removeprefix("Talk:") if talk.startswith("Talk:") else None
    for section in _topics(code, talk):
        link = _url(talk, anchors[id(section.nodes[0])], url)
        if boards := review_move_notices(section):
            if (
                include_results
                and len(boards) == 1
                and (
                    decision := archived_review(
                        section, next(iter(boards)), link
                    )
                )
            ):
                result.append(decision)
            continue
        if subject and (
            decision := archived_project_review(section, subject, link)
        ):
            if include_results and decision["closed_at"]:
                result.append(decision)
            continue
        comments = _signed_comments(section)
        opening = min(comments, key=operator.itemgetter(1), default=None)
        if opening is None:
            continue
        activity = _activity(
            section,
            opening[1],
            nominator=opening[0],
            comments=comments,
        )
        latest = max(comments, key=operator.itemgetter(1))
        activity.update(replied_at=latest[1], replied_by=latest[0])
        result.append(
            _row(
                _plain_heading(section),
                "discussion",
                link,
                opening[1],
                activity,
            ),
        )
    return result


def _opening_summary(text: str) -> str | None:
    """Keep opening prose and mark only an omitted continuation.

    Returns:
        Up to two opening sentences or a bounded fragment, if present.
    """
    text = text.strip()
    if not text:
        return None
    endings = [
        index + 1
        for index, character in enumerate(text)
        if character in "。\uff01\uff1f"
    ]
    end = min(
        endings[1]
        if len(endings) > 1
        else endings[0]
        if endings
        else len(text),
        240,
    )
    summary = text[:end].rstrip()
    if end == len(text) or summary.endswith(("…", "...")):
        return summary
    return summary + "…"


def _conversion_prefix(text: str, limit: int = DISCUSSION_TEXT_LIMIT) -> str:
    """Bound an input without splitting a local language choice.

    Returns:
        Visible text retaining complete conversion rules and an ellipsis
        when the source exceeds the parser's input allowance.
    """
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    prefix = text[: limit - 1]
    if (start := prefix.rfind("-{")) > prefix.rfind("}-"):
        prefix = prefix[:start]
    return prefix.rstrip() + "…"


def _convert_batch(site: BaseSite, rows: list[dict], variant: str) -> None:
    """Save paired labels after a complete ordered parser response."""
    pairs = [
        (_conversion_prefix(row["title"]), row["extract"]) for row in rows
    ]
    texts = tuple(
        dict.fromkeys(text for pair in pairs for text in pair if text)
    )
    labels = convert_discussion_texts(site, texts, variant=variant)
    converted = dict(zip(texts, labels, strict=True))
    for row, (title, opening) in zip(rows, pairs, strict=True):
        row["title_variants"] = row.get("title_variants") or {}
        row["extract_variants"] = row.get("extract_variants") or {}
        row["title_variants"][variant] = converted[title]
        row["extract_variants"][variant] = (
            _opening_summary(converted[opening]) if opening else None
        )


def _conversion_batches(
    rows: Iterator[dict], isolated: set[str]
) -> Iterator[tuple[str, list[dict]]]:
    """Group missing conversions, keeping rejected topics separate.

    Yields:
        At most half a request's capacity in topics, with space for
        both the heading and the opening in each language.
    """
    for batch in batched(rows, DISCUSSION_BATCH_SIZE // 2, strict=False):
        for variant in DISCUSSION_VARIANTS:
            groups: dict[str | None, list[dict]] = {}
            for row in batch:
                if (row.get("title_variants") or {}).get(variant):
                    continue
                url = row["review_url"]
                groups.setdefault(url if url in isolated else None, []).append(
                    row
                )
            for group in groups.values():
                yield variant, group


def _convert_topics(
    rows: list[dict],
    *,
    site: BaseSite,
    start: str,
    end: str,
    should_yield: Callable[[], bool] | None,
) -> bool:
    """Complete missing display labels on current visible revisions.

    Returns:
        Whether this pass acquired any complete batches. Missing labels
        stay due, including after parser throttling or a deadline.
    """
    active = (
        row
        for row in rows
        if row["review_type"] == "discussion"
        and start <= row["replied_at"] <= end
        and not all(
            (row.get("title_variants") or {}).get(code)
            for code in DISCUSSION_VARIANTS
        )
    )
    requests = 0
    updated = False
    isolated: set[str] = set()
    for variant, batch in _conversion_batches(active, isolated):
        pending = [batch]
        while pending:
            if requests >= _REQUEST_LIMIT or (should_yield and should_yield()):
                return updated
            requests += 1
            group = pending.pop()
            try:
                _convert_batch(site, group, variant)
            except ValueError:
                if len(group) > 1:
                    middle = len(group) // 2
                    pending.extend((group[middle:], group[:middle]))
                else:
                    isolated.add(group[0]["review_url"])
                    _LOGGER.warning(
                        "Incomplete discussion labels for %s.", variant
                    )
            except OSError, Error:
                _LOGGER.warning("Deferring discussion language conversion.")
                return updated
            else:
                updated = True
    return updated


def _public_topic(row: dict) -> dict:
    """Return saved display variants with a plain default fallback."""
    titles = {
        code: title
        for code, title in (row["title_variants"] or {}).items()
        if title
    }
    extracts = {
        code: (row["extract_variants"] or {}).get(code) for code in titles
    }
    if "zh" not in titles:
        titles["zh"] = (
            fallback_discussion_text(_conversion_prefix(row["title"])) or "…"
        )
        extracts["zh"] = _opening_summary(
            fallback_discussion_text(row["extract"] or "")
        )
    return {
        **row,
        "url": row["review_url"],
        "extract": extracts["zh"],
        "title_variants": titles,
        "extract_variants": extracts,
    }


def _with_subjects(
    public: pl.DataFrame,
    membership: pl.DataFrame,
    site: BaseSite,
) -> pl.DataFrame:
    """Attach each topic's parent identity and project assessment.

    Args:
        public: Parsed topics with canonical talk-page identities.
        membership: Current project assessments for all namespaces.
        site: Wiki namespace rules used to identify each subject page.

    Returns:
        Topics with subject links and matching observed assessments.
    """
    subjects = []
    for talk in public["source_title"].unique().to_list():
        page = Page(site, talk)
        subject = page.toggleTalkPage() if page.isTalkPage() else page
        subjects.append({
            "source_title": talk,
            "subject_title": subject.title(),
            "subject_url": page_url(site, subject.title()),
        })
    identities = pl.DataFrame(
        subjects,
        schema=dict.fromkeys(
            ("source_title", "subject_title", "subject_url"),
            pl.String,
        ),
    )
    metadata = (
        membership
        .select(
            pl.col("full_title").alias("subject_title"),
            *[
                (
                    pl.col(source).cast(pl.String)
                    if source in membership.columns
                    else pl.lit(None, dtype=pl.String)
                ).alias(target)
                for source, target in (
                    ("pa_class", "assessment_class"),
                    ("pa_importance", "assessment_importance"),
                )
            ],
        )
        .unique()
        .unique(subset="subject_title", keep="none")
    )
    return public.join(
        identities,
        on="source_title",
        how="left",
        maintain_order="left",
    ).join(
        metadata,
        on="subject_title",
        how="left",
        maintain_order="left",
    )


def _ordered_topics(public: pl.DataFrame, site: BaseSite) -> pl.DataFrame:
    """Order topics by article grade, nonarticle type and comment time.

    Args:
        public: Topics enriched with subject identities and assessments.
        site: Existing namespace rules for unclassified subject pages.

    Returns:
        Unchanged observations in project grade order. Unclassified main
        namespace subjects join unassessed articles. Nonarticles start
        with set indices, disambiguation pages and drafts, then retain
        the profile's remaining type order. Within a class, newest
        comments lead, followed by stable subject/topic identities.
    """
    main_namespace = {
        title: Page(site, title).namespace() == 0
        for title in public["subject_title"].unique().to_list()
    }
    classification = _ASSESSMENTS.expression(
        "assessment_class",
        "class",
        field="is_article",
        preserve_unknown=False,
    ).fill_null(
        pl.col("subject_title").replace_strict(
            main_namespace,
            default=False,
            return_dtype=pl.Boolean,
        ),
    )
    leading = [
        _ASSESSMENTS.code(value, "class", preserve_unknown=False)
        for value in ("同类索引", "消歧义", "草稿")
    ]
    nonarticles = leading + [
        label.code
        for label in _ASSESSMENTS.labels("class")
        if not label.is_article and label.code not in leading
    ]
    order = (
        pl
        .when(classification)
        .then(
            _ASSESSMENTS.expression(
                "assessment_class",
                "class",
                field="order",
                preserve_unknown=False,
            ).fill_null(_ASSESSMENTS.resolve("Unassessed", "class").order),
        )
        .otherwise(
            _ASSESSMENTS.expression(
                "assessment_class",
                "class",
                preserve_unknown=False,
            ).replace_strict(
                dict(zip(nonarticles, range(len(nonarticles)), strict=True)),
                default=len(nonarticles),
                return_dtype=pl.Int64,
            ),
        )
    )
    return public.sort(
        [
            ~classification,
            order,
            pl.col("replied_at"),
            pl.col("subject_title"),
            pl.col("title"),
            pl.col("review_url"),
        ],
        descending=[False, False, True, False, False, False],
        nulls_last=True,
    )


def _rendered_topics(
    source: str,
    revision: int,
    rows: list[dict],
    *,
    site: BaseSite,
    active_since: dt.datetime | None = None,
) -> list[dict]:
    """Enrich topics only from their revision's rendered comment bodies.

    Args:
        source: Canonical talk-page title supplying the source revision.
        revision: Exact revision checked and parsed by the cache owner.
        rows: Source topic identities, signatures and byte sizes.
        site: Existing read-only wiki client.
        active_since: Optional earliest activity needing rendered text.

    Returns:
        Topics with rendered opening prefixes and verified reply URLs.
        Keep local rules until each language's sentence boundaries can
        be measured.
        Missing or ambiguous comment identities retain unknown values.
        Source failures propagate before the cache or dataset advances.

    Raises:
        ValueError: A rendered comment reports a different revision.
    """
    boundary = (
        active_since.isoformat(timespec="seconds") if active_since else ""
    )
    active = any(
        row["review_type"] == "discussion" and row["replied_at"] >= boundary
        for row in rows
    )
    if not active:
        return [{**row, "extract": None, "replied_url": None} for row in rows]
    comments = read_comments(site, revision)
    identities = {}
    for comment in comments:
        if comment.revision_id != revision:
            message = "Rendered opening revision differs from its source."
            raise ValueError(message)
        key = (_username(comment.author), comment.timestamp)
        identities.setdefault(key, []).append(comment)
    enriched = []
    for original in rows:
        row = {**original, "extract": None, "replied_url": None}
        if row["review_type"] != "discussion":
            enriched.append(row)
            continue
        opening = identities.get((row["nominator"], row["started_at"]), [])
        if len(opening) == 1:
            # Leave room for longer regional wording before summarizing.
            row["extract"] = (
                _conversion_prefix(opening[0].text, DISCUSSION_TEXT_LIMIT // 2)
                or None
            )
        latest = identities.get((row["replied_by"], row["replied_at"]), [])
        if len(latest) == 1:
            row["replied_url"] = _url(
                source,
                latest[0].comment_id,
                partial(page_url, site),
            )
        enriched.append(row)
    return enriched


def _talk_titles(site: BaseSite, membership: pl.DataFrame) -> tuple[str, ...]:
    """Return all normalized talks in the selected project cohort."""
    talks = []
    for title in membership["full_title"].unique().to_list():
        page = Page(site, title)
        talk = page if page.isTalkPage() else page.toggleTalkPage()
        talks.append(talk.title())
    talks.append(Page(site, _PROJECT_TALK).title())
    return tuple(dict.fromkeys(talks))


def _select_talk_heads(
    site: BaseSite,
    membership: pl.DataFrame,
    observed: Mapping[str, int],
) -> dict[str, int]:
    """Select recent heads belonging to the current saved cohort.

    Returns:
        Scoped talk titles with the corresponding observed revisions.
    """
    central = Page(site, _PROJECT_TALK).title()
    members = set(membership["full_title"])
    return {
        title: revision
        for title, revision in observed.items()
        if title == central
        or title in members
        or Page(site, title).toggleTalkPage().title() in members
    }


def _recent_talks(
    site: BaseSite,
    talks: tuple[str, ...],
    boundary: dt.datetime,
) -> dict[str, int | None]:
    """Select recent talks and retain the observed revision IDs.

    Returns:
        Canonical recent talk titles and any verified positive heads.

    Raises:
        ValueError: Source metadata omits a requested observation.
    """
    if has_revision_cache():
        return _active_heads(page_info(site, talks), talks, boundary)
    recent = {}
    for batch in batched(talks, 50, strict=False):
        response = site.simple_request(
            action="query",
            formatversion=2,
            prop="info",
            titles=list(batch),
        ).submit()
        pages = response.get("query", {}).get("pages")
        if "error" in response or not isinstance(pages, list):
            message = "Active discussion source omitted a talk page."
            raise ValueError(message)
        recent.update(_active_heads(pages, batch, boundary))
    return recent


def _active_heads(
    pages: list[dict],
    requested: tuple[str, ...],
    boundary: dt.datetime,
) -> dict[str, int | None]:
    """Filter one complete info result by its touch timestamps.

    Returns:
        Recent source titles and positive heads, when supplied.

    Raises:
        ValueError: A page observation or touch time is missing.
    """
    if len(pages) != len(requested) or {p.get("title") for p in pages} != set(
        requested,
    ):
        message = "Active discussion source omitted a talk page."
        raise ValueError(message)
    recent = {}
    for page in pages:
        if page.get("missing") is True:
            continue
        stamp = read_timestamp(page.get("touched"))
        if stamp is None:
            message = "Active discussion source omitted a touch time."
            raise ValueError(message)
        if stamp >= boundary:
            revision = page.get("lastrevid")
            recent[page["title"]] = (
                revision if type(revision) is int and revision > 0 else None
            )
    return recent


def _recent_archived_reviews(
    site: BaseSite,
    frame: pl.DataFrame,
    now: dt.datetime,
) -> Iterator[dict]:
    """Match archived decisions to the article owning the source.

    Yields:
        Recent review results with their exact talk revision and anchor.
    """
    decisions = frame.filter(pl.col("review_type") != "discussion").unique(
        subset=("source_title", "title", "review_type", "started_at"),
        keep="none",
        maintain_order=True,
    )
    for row in decisions.iter_rows(named=True):
        if not recent_project_closure(row["closed_at"], now):
            continue
        talk = Page(site, row["source_title"])
        if (
            talk.namespace() != Namespace.TALK
            or talk.toggleTalkPage().title() != row["title"]
        ):
            continue
        revision = row["source_revision"]
        anchor = urlsplit(row["review_url"]).fragment
        if not revision or not anchor:
            continue
        permalink = page_url(site, f"Special:PermanentLink/{revision}")
        kind, board = row["review_type"], row["board_kind"]
        yield {
            "title": row["title"],
            "url": page_url(site, row["title"]),
            "review_type": kind,
            "activity_kind": board if board != kind else None,
            "review_url": row["review_url"],
            "source_url": f"{permalink}#{anchor}",
            "started_at": row["started_at"],
            "nominator": row["nominator"],
            "closed_at": row["closed_at"],
            "result": row["result"],
        }


def collect_discussions(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    now: dt.datetime,
    cache_directory: Path | None = None,
    observed: Mapping[str, int] | None = None,
    should_yield: Callable[[], bool] | None = None,
    closed_reviews: list[dict] | None = None,
) -> list[dict]:
    """Collect active topics across all current project namespaces.

    Args:
        site: Existing Chinese Wikipedia source client.
        membership: Complete project subject and talk-page identities.
        now: Actual aware UTC observation time.
        cache_directory: Disposable parser cache root, or none.
        observed: Verified recent talk heads for the complete project.
        should_yield: Leave time to checkpoint before expiry.
        closed_reviews: Destination for recently archived reviews.

    Returns:
        Complete topics active within 30 days, ordered by grade and
        then newest comment, retaining each source revision and
        verified comment URL.
        Unchanged source parses are reused only after a successful
        revision check.

    """
    boundary = activity_start(now)
    recent = (
        _select_talk_heads(site, membership, observed)
        if observed is not None
        else _recent_talks(site, _talk_titles(site, membership), boundary)
    )
    start = boundary.isoformat(timespec="seconds")
    end = now.isoformat(timespec="seconds")
    cache = ReviewCache(
        site,
        cache_directory / "discussion-sources-30d-v4"
        if cache_directory
        else None,
        now,
        should_yield=should_yield,
        convert_discussions=partial(
            _convert_topics,
            site=site,
            start=start,
            end=end,
            should_yield=should_yield,
        ),
    )
    rows = cache.read(
        {
            (talk, "discussion"): partial(
                talk_topics,
                talk=talk,
                url=partial(page_url, site),
                include_results=True,
            )
            for talk in recent
        },
        required=False,
        include_sources=True,
        enrich=partial(_rendered_topics, site=site, active_since=boundary),
        observed={
            title: rev for title, rev in recent.items() if rev is not None
        },
    )
    frame = pl.DataFrame(
        rows,
        schema=DISCUSSION_SCHEMA
        | {"source_title": pl.String, "source_revision": pl.Int64},
    )
    if closed_reviews is not None:
        closed_reviews.extend(_recent_archived_reviews(site, frame, now))
    frame = frame.filter(
        pl.col("review_type") == "discussion",
        pl.col("replied_at").is_between(pl.lit(start), pl.lit(end)),
    )
    public = _ordered_topics(_with_subjects(frame, membership, site), site)
    cache.save()
    return [_public_topic(row) for row in public.to_dicts()]
