"""Collect Chinese Wikipedia project activity from shared revisions."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import partial
from hashlib import sha256
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit

import polars as pl
from pywikibot import Page
from pywikibot.page import BaseLink
from pywikibot.site import Namespace
from pywikibot.tools import first_upper

from data.alert_metadata import AlertEvidence, AlertMetadata, tag_parser
from data.website import (
    PROJECT_ALERT_TAG_PLACEMENT_KINDS,
    read_timestamp,
    recent_project_closure,
    valid_report_data,
)
from shared.alert_sources import (
    ARTICLE_FLAGS,
    SPLIT_CATEGORY,
    SUBJECT_CATEGORIES,
    SUBSTUB_CATEGORY,
    TALK_CATEGORIES,
)
from shared.review_sources import (
    FILE_LOG_PREFIX,
    ITN_CANDIDATES,
    MERGE_REQUESTS,
    deletion_log_title,
)
from shared.sources.quarry.projects import (
    category_members,
    category_observations,
    pages_with_prefix,
    previous_titles,
)
from shared.sources.wiki import read_current_page_ids, read_current_pages
from shared.support.titles import page_url
from tasks.zhwiki.afc import parse_afc
from tasks.zhwiki.alert_evidence import (
    match_alert_discussion,
    parse_alerts,
)
from tasks.zhwiki.alert_history import ActiveTag, find_tag_openings
from tasks.zhwiki.deletion_discussions import (
    observe_deletion_log,
)
from tasks.zhwiki.deletion_log_sources import deletion_log_titles
from tasks.zhwiki.itn_candidates import parse_itn_candidates
from tasks.zhwiki.merge_requests import parse_merge_board
from tasks.zhwiki.project_alert_submissions import (
    SUBMISSION_BOARDS,
    match_llmprod_submission,
    parse_llmprod,
    parse_submissions,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from pywikibot.site import BaseSite

    from data.alert_metadata import DeletionDiscussion, TagRevision
    from data.website import ProjectAlert, ProjectAlertReport
    from shared.sources.revisions import RevisionContent
    from shared.sources.wiki import SourcePage

_LOGGER = logging.getLogger(__name__)
_SPLIT_MONTH = r"^自[0-9]{4}年[0-9]{1,2}月需要拆分的条目$"
_TALK_KINDS = frozenset(TALK_CATEGORIES.values())
_DELETION_KINDS = frozenset({"afd", "rfd", "ffd", "cfd", "tfd", "mfd"})
_DELETION_NAMESPACES = {
    Namespace.MAIN: "afd",
    Namespace.TEMPLATE: "tfd",
    Namespace.CATEGORY: "cfd",
}
_LOCAL_DISCUSSION_KINDS = _TALK_KINDS | {"merge", "split"}
_ACTIVE_TEMPLATE_KINDS = frozenset({"afc", "llmprod"})
_ARCHIVE = re.compile(
    r"^(?:archives?|存[档檔]|归档|歸檔|讨论存档|討論存檔|[12][0-9]{3}年?)",
    re.IGNORECASE,
)
_ARCHIVE_SAMPLE = 16
_DAY_LENGTH = len("2026-11-29")
_DRAFT_NAMESPACE = 118
_REDIRECT = re.compile(
    r"^\s*#\s*(?:redirect|重定向|重新[導导]向)\b",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True, slots=True)
class _Subject:
    """An exact project identity from the current cohort."""

    page_id: int
    namespace: int
    database_title: str
    talk_id: int | None
    redirect: bool

    def page(self, site: BaseSite) -> Page:
        """Build a local subject with its original namespace.

        Returns:
            The subject, retaining titles that look like interwiki
            links.
        """
        return _page(site, self.database_title, self.namespace)

    def talk(self, site: BaseSite) -> Page | None:
        """Find the associated local talk title without a live lookup.

        Returns:
            The talk page where the namespace has an associated one.
        """
        if self.namespace < 0:
            return None
        return _page(site, self.database_title, self.namespace | 1)


@dataclass(frozen=True, slots=True)
class _Marked:
    """A category candidate with optional direct tag evidence."""

    subject: _Subject
    kind: str
    tag: ActiveTag | None


@dataclass(frozen=True, slots=True)
class _Discussion:
    """A matched request and the revision that records its opening."""

    evidence: AlertEvidence
    revision_id: int
    tag_placement: bool = False


def _page(site: BaseSite, title: str, namespace: int) -> Page:
    """Preserve the local namespace even with a colon prefix.

    Returns:
        A local project subject or talk page.
    """
    return Page(BaseLink(title.replace("_", " "), namespace, site))


def _subjects(site: BaseSite, membership: pl.DataFrame) -> dict[str, _Subject]:
    """Index the project by current canonical title.

    Returns:
        Exact project identities by their full source titles.
    """
    frame = membership
    if "page_is_redirect" not in frame.columns:
        frame = frame.with_columns(
            pl.lit(value=False).alias("page_is_redirect")
        )
    members = [
        _Subject(page_id, namespace, title, talk_id, bool(redirect))
        for page_id, namespace, title, talk_id, redirect in frame.select(
            "page_id",
            "page_namespace",
            "page_title",
            "talk_page_id",
            "page_is_redirect",
        ).iter_rows()
    ]
    if "full_title" in frame.columns:
        titles = frame["full_title"]
    else:
        titles = [member.page(site).title() for member in members]
    return dict(zip(titles, members, strict=True))


def _category_marks(site: BaseSite, membership: pl.DataFrame) -> pl.DataFrame:
    """Match category marks to project subject and talk pages.

    Returns:
        Each project subject and kind with its earliest category-link
        hint.
    """
    split_months = category_members(
        site,
        SPLIT_CATEGORY,
        namespace=Namespace.CATEGORY,
    ).filter(pl.col("page_title").str.contains(_SPLIT_MONTH))["page_title"]
    substub_categories = category_members(
        site, SUBSTUB_CATEGORY, namespace=Namespace.CATEGORY
    )["page_title"]
    subject_categories = (
        dict.fromkeys(substub_categories, "substub")
        | SUBJECT_CATEGORIES
        | dict.fromkeys(split_months, "split")
    )
    categories = subject_categories | TALK_CATEGORIES
    observed = category_observations(
        site,
        categories,
        include_link_update=True,
    ).select("page_id", "name", "link_updated_at")
    subjects = membership.select("page_id", "page_namespace", "talk_page_id")
    marked_subjects = observed.filter(
        pl.col("name").is_in(list(subject_categories)),
    ).with_columns(pl.col("page_id").alias("marked_page_id"))
    marked_talks = (
        observed
        .filter(
            pl.col("name").is_in(list(TALK_CATEGORIES)),
        )
        .with_columns(pl.col("page_id").alias("marked_page_id"))
        .rename({"page_id": "talk_page_id"})
    )
    return (
        pl
        .concat(
            (
                subjects.join(marked_subjects, on="page_id"),
                subjects.filter(pl.col("page_namespace") % 2 == 0).join(
                    marked_talks,
                    on="talk_page_id",
                ),
            ),
            how="diagonal",
        )
        .with_columns(pl.col("name").replace_strict(categories).alias("kind"))
        .sort("link_updated_at", nulls_last=True)
        .unique(subset=("page_id", "kind", "marked_page_id"), keep="first")
        .sort("page_id", "kind", "link_updated_at", nulls_last=True)
        .select("page_id", "kind", "marked_page_id", "link_updated_at")
    )


def _parse_tag(page: Page, text: str, kind: str) -> tuple[AlertEvidence, ...]:
    """Read direct current or historical templates for one workflow.

    Returns:
        Each readable active mark for the chosen workflow.
    """
    if kind == "afc":
        evidence = parse_afc(page, text)
    elif kind == "llmprod":
        evidence = parse_llmprod(text)
    else:
        return parse_alerts(
            page, text, _DELETION_KINDS if kind == "deletion" else (kind,)
        )
    return (evidence,) if evidence is not None else ()


def _tag_evidence(
    facts: AlertMetadata,
    page: Page,
    revision: RevisionContent,
    kind: str,
) -> tuple[AlertEvidence, ...]:
    """Return the direct tag evidence at this exact source revision."""
    title = page.title()
    return facts.evidence(
        revision,
        tag_parser(kind),
        lambda: {title: _parse_tag(page, revision.text, kind)},
    ).get(title, ())


def _deletion_kind(
    subject: _Subject,
    *,
    marked: str | None = None,
    redirect: bool = False,
) -> str:
    """Read the workflow from the exact nominated page identity.

    Returns:
        A deletion kind suitable for the shared page-deletion logs.
    """
    if redirect or subject.redirect:
        return "rfd"
    if marked in {"cfd", "tfd", "mfd", "ffd"}:
        return marked
    return _DELETION_NAMESPACES.get(subject.namespace, "mfd")


def _read_marked(
    site: BaseSite,
    marks: pl.DataFrame,
    subjects: Iterable[_Subject],
    facts: AlertMetadata,
) -> tuple[list[_Marked], dict[str, SourcePage]]:
    """Preload marked pages and their talks, then read the tags.

    Returns:
        Alert candidates and current readable source pages by title.
    """
    by_id = {item.page_id: item for item in subjects}
    marks = marks.filter(
        ~pl.col("kind").is_in(list(ARTICLE_FLAGS))
        | pl.col("page_id").is_in([
            item.page_id
            for item in by_id.values()
            if item.namespace == Namespace.MAIN and not item.redirect
        ])
    )
    candidates = []
    identifiers = list(
        dict.fromkeys([
            *marks["marked_page_id"],
            *(
                by_id[page_id].talk_id
                for page_id in marks.filter(
                    pl.col("kind").is_in(list(_LOCAL_DISCUSSION_KINDS))
                )["page_id"]
                if by_id[page_id].talk_id is not None
            ),
        ])
    )
    loaded = read_current_page_ids(site, identifiers) if identifiers else []
    content = {
        item.revision.page_id: item.revision
        for item in loaded
        if item.revision is not None
    }
    specialized = {
        page_id
        for page_id, kind, _, _ in marks.iter_rows()
        if kind in _DELETION_KINDS
    }
    seen = set()
    for page_id, category, source_id, link_update in marks.iter_rows():
        subject = by_id[page_id]
        revision = content.get(source_id)
        kind = category
        if category == "deletion" and page_id in specialized:
            continue
        if category in _DELETION_KINDS or category == "deletion":
            redirect = bool(
                _REDIRECT.search(revision.text)
                if revision
                else category == "rfd"
            )
            kind = _deletion_kind(subject, marked=category, redirect=redirect)
        if (page_id, kind, source_id) in seen:
            continue
        seen.add((page_id, kind, source_id))
        if kind == "llmprod" and subject.namespace != Namespace.MAIN:
            continue
        if kind == "afc" and (
            subject.redirect
            or subject.namespace not in {Namespace.USER, _DRAFT_NAMESPACE}
        ):
            continue
        tags = (
            _tag_evidence(facts, Page(site, revision.title), revision, kind)
            if revision is not None
            else ()
        )
        if not tags and revision is not None and category == "deletion":
            tags = _tag_evidence(
                facts, Page(site, revision.title), revision, "deletion"
            )
        if tags:
            page = Page(site, revision.title)
            candidates.extend(
                _Marked(
                    subject,
                    tag.kind,
                    ActiveTag(page, tag, revision, link_update),
                )
                for tag in tags
            )
        elif revision is None or kind not in _ACTIVE_TEMPLATE_KINDS:
            candidates.append(_Marked(subject, kind, None))
    return candidates, {item.title: item for item in loaded}


def _load_titles(
    site: BaseSite,
    sources: dict[str, SourcePage],
    titles: Iterable[str],
) -> None:
    """Batch current sources by requested title."""
    keys = [title for title in dict.fromkeys(titles) if title not in sources]
    if keys:
        sources.update(zip(keys, read_current_pages(site, keys), strict=True))


def _tagged_dates(marked: Iterable[_Marked]) -> set[tuple[dt.date, bool]]:
    """Read daily log hints from direct deletion tags.

    Returns:
        UTC dates and whether to check a file-deletion log.
    """
    return {
        (day, item.kind == "ffd")
        for item in marked
        if (day := _tagged_day(item)) is not None
    }


def _tagged_day(item: _Marked) -> dt.date | None:
    """Read the dated nomination tag's actual indicated daily log.

    Returns:
        The exact date when the direct template supplies a day.
    """
    if item.kind not in _DELETION_KINDS or item.tag is None:
        return None
    evidence = item.tag.evidence
    if evidence.started_at is not None:
        return evidence.started_at.date()
    if evidence.started_on and len(evidence.started_on) == _DAY_LENGTH:
        return dt.date.fromisoformat(evidence.started_on)
    return None


def _base_row(site: BaseSite, subject: _Subject, kind: str) -> ProjectAlert:
    """Initialize a public case from its stable project identity.

    Returns:
        A row with its subject and no unverified optional fields.
    """
    page = subject.page(site)
    return {
        "page_id": subject.page_id,
        "kind": kind,
        "title": page.title(),
        "url": page.full_url(),
        "discussion_url": None,
    }


def _source_url(site: BaseSite, revision_id: int) -> str:
    """Link to the immutable source revision.

    Returns:
        A public permalink on the configured wiki.
    """
    return page_url(site, f"Special:PermanentLink/{revision_id}")


def _section_url(site: BaseSite, title: str) -> str:
    """Construct an actual fragment after the canonical page URL.

    Returns:
        The linked page and, when present, its encoded section anchor.
    """
    base, separator, anchor = title.partition("#")
    return (
        page_url(site, base)
        + separator
        + quote(anchor.replace(" ", "_"), safe="")
    )


def _row_evidence(
    site: BaseSite,
    row: ProjectAlert,
    evidence: AlertEvidence,
    source_revision_id: int,
) -> None:
    """Attach source-visible details to one already identified case."""
    if evidence.started_at is not None:
        row["started_at"] = evidence.started_at.astimezone(dt.UTC).isoformat(
            timespec="seconds",
        )
    elif evidence.started_on:
        row["started_on"] = evidence.started_on
    if evidence.nominator:
        row["nominator"] = evidence.nominator
    if evidence.reason:
        row["reason"] = evidence.reason
    if evidence.targets:
        row["targets"] = [
            {
                "title": title,
                "url": _section_url(site, title),
                "direction": evidence.direction or "with",
            }
            for title in dict.fromkeys(evidence.targets)
        ]
    if evidence.participant_count is not None:
        row["participant_count"] = evidence.participant_count
    row["source_revision_id"] = source_revision_id
    row["source_url"] = _source_url(site, source_revision_id)
    if evidence.closed_at is not None and evidence.result is not None:
        row["closed_at"] = evidence.closed_at.isoformat(timespec="seconds")
        row["result"] = evidence.result
        if evidence.section:
            row["source_url"] += "#" + quote(evidence.section, safe="")


def _board_rows(
    site: BaseSite,
    subjects: Mapping[str, _Subject],
    matches: Mapping[str, tuple[AlertEvidence, ...]],
    source: SourcePage,
) -> Iterable[ProjectAlert]:
    """Build project cases from current central requests.

    Yields:
        One case for each matched project identity and discussion.
    """
    if source.revision is None:
        return
    for title, entries in matches.items():
        for evidence in entries:
            row = _base_row(site, subjects[title], evidence.kind)
            row["discussion_url"] = _section_url(
                site,
                evidence.discussion_title or source.title,
            )
            row["discussion_kind"] = "discussion"
            _row_evidence(site, row, evidence, source.revision.revision_id)
            yield row


def _deletion_rows(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    sources: Mapping[str, SourcePage],
    titles: Iterable[str],
    subjects: Mapping[str, _Subject],
    *,
    facts: AlertMetadata,
    tagged: Mapping[str, set[str]],
    aliases: Mapping[str, Mapping[str, _Subject]],
    previous: Mapping[str, dict[tuple[str, str], ProjectAlert]],
    now: dt.datetime,
) -> tuple[list[ProjectAlert], list[ProjectAlert], dict[str, frozenset[str]]]:
    """Preserve exact cases on the original shared daily log.

    Returns:
        Active rows, retained results and titles with no live round.
    """
    rows = []
    closed = {}
    results = {
        (row["page_id"], row["discussion_url"]): row
        for cases in previous.values()
        for row in cases.values()
        if row.get("result") is not None
    }
    for title in titles:
        historical = aliases.get(title, {})
        known = {**subjects, **historical} if historical else subjects
        saved = previous.get(title, {})
        matches, known_closed = observe_deletion_log(
            site,
            sources[title],
            titles=known.keys() | {name for name, _ in saved},
            facts=facts,
        )
        if known_closed:
            closed[title] = frozenset(
                known[name].page(site).title()
                for name in known_closed.keys() - matches.keys()
                if name in known
            )
        for subject_title, discussions in (
            *matches.items(),
            *known_closed.items(),
        ):
            subject = known.get(subject_title)
            current = (
                _deletion_base(site, subject, title, tagged)
                if subject
                else None
            )
            for discussion in discussions:
                prior = saved.get((subject_title, discussion.discussion_url))
                if discussion.result is not None:
                    _retain_deletion_result(
                        results, current, prior, discussion, now
                    )
                else:
                    if prior is not None and _deletion_same_opening(
                        prior, discussion
                    ):
                        identity = prior["page_id"], discussion.discussion_url
                        results.pop(identity, None)
                    if current is not None:
                        rows.append(_deletion_evidence(current, discussion))
    return rows, list(results.values()), closed


def _deletion_base(
    site: BaseSite,
    subject: _Subject,
    log: str,
    tagged: Mapping[str, set[str]],
) -> ProjectAlert:
    """Classify a daily-log case against current subject evidence.

    Returns:
        The row identity with the appropriate deletion workflow.
    """
    marks = tagged.get(subject.page(site).title(), set()) - {"ffd"}
    kind = (
        "ffd"
        if log.startswith(FILE_LOG_PREFIX)
        else _deletion_kind(
            subject,
            marked=next(iter(marks)) if len(marks) == 1 else None,
            redirect="rfd" in marks,
        )
    )
    return _base_row(site, subject, kind)


def _deletion_evidence(
    base: ProjectAlert, discussion: DeletionDiscussion
) -> ProjectAlert:
    """Attach the current original section and its participation facts.

    Returns:
        A detached project case with revision-pinned evidence.
    """
    row: ProjectAlert = {
        **base,
        "discussion_kind": "discussion",
        "discussion_url": discussion.discussion_url,
        "source_revision_id": discussion.source_revision_id,
        "source_url": discussion.source_url,
        "nominator": discussion.nominator or base.get("nominator"),
        "started_at": discussion.started_at or base.get("started_at"),
        "participant_count": discussion.participant_count,
        "delete_count": discussion.delete_count,
        "keep_count": discussion.keep_count,
    }
    if discussion.relisted:
        row["relisted"] = True
    else:
        row.pop("relisted", None)
    if discussion.started_at is not None:
        row.pop("started_on", None)
        if row.pop("opening_kind", None) == "tag":
            row["nominator"] = discussion.nominator
    return row


def _deletion_same_opening(
    prior: ProjectAlert, discussion: DeletionDiscussion
) -> bool:
    """Check the opening evidence for a repeated section.

    Returns:
        Whether the opening and proposer match the saved case.
    """
    return prior.get("opening_kind") == "tag" or all(
        saved is None or current is None or saved == current
        for saved, current in (
            (
                read_timestamp(prior.get("started_at")),
                read_timestamp(discussion.started_at),
            ),
            (prior.get("nominator"), discussion.nominator),
        )
    )


def _retain_deletion_result(
    results: dict[tuple[int, str | None], ProjectAlert],
    current: ProjectAlert | None,
    prior: ProjectAlert | None,
    discussion: DeletionDiscussion,
    now: dt.datetime,
) -> None:
    """Update the retained result from the checked closing section."""
    if prior is not None and not _deletion_same_opening(prior, discussion):
        prior = None
    base = prior or current
    if base is None or discussion.result is None:
        return

    identity = base["page_id"], discussion.discussion_url
    previous = prior or {}
    closed = discussion.closed_at or previous.get("closed_at")
    observed = previous.get("closed_observed_at") or (
        now.isoformat(timespec="seconds") if prior is not None else None
    )
    row = _deletion_evidence(base, discussion)
    opened = read_timestamp(row["started_at"])
    ended = read_timestamp(closed or observed)
    if not recent_project_closure(closed or observed, now) or (
        opened is not None and ended is not None and ended < opened
    ):
        results.pop(identity, None)
        return
    row["result"] = discussion.result
    if closed is not None:
        row["closed_at"] = closed
        row.pop("closed_observed_at", None)
    elif observed is not None:
        row["closed_observed_at"] = observed
    results[identity] = row


def _previous_deletion_logs(
    previous: dict, now: dt.datetime
) -> dict[str, dict[tuple[str, str], ProjectAlert]]:
    """Recover log hosts for saved active and recent closed cases.

    Returns:
        Dated log titles and the exact saved cases within each one.
    """
    logs = defaultdict(dict)
    for row in [*previous.get("items", []), *previous.get("closed_items", [])]:
        if row["kind"] not in _DELETION_KINDS or not row.get("discussion_url"):
            continue
        stamp = row.get("closed_at") or row.get("closed_observed_at")
        if stamp and not recent_project_closure(stamp, now):
            continue
        url = row["discussion_url"]
        parts = urlsplit(url)
        title = unquote(parts.path.removeprefix("/wiki/")).replace("_", " ")
        _, separator, day = title.rpartition("/記錄/")
        if not separator or not parts.fragment:
            continue
        try:
            date = dt.date.fromisoformat(day.replace("/", "-"))
        except ValueError:
            continue
        if date <= now.date() and title == deletion_log_title(
            date, files=row["kind"] == "ffd"
        ):
            logs[title][row["title"], url] = row
    return dict(logs)


def _deletion_aliases(
    site: BaseSite,
    subjects: Mapping[str, _Subject],
    marked: list[_Marked],
    facts: AlertMetadata,
) -> dict[str, dict[str, _Subject]]:
    """Match only verified old titles of the exact marked page and log.

    Returns:
        Date-specific former titles that are unambiguous project
        subjects.
    """
    exact = [
        (item, day)
        for item in marked
        if (day := _tagged_day(item)) is not None
    ]
    oldest: dict[int, dt.date] = {}
    heads = {}
    for item, day in exact:
        page_id = item.subject.page_id
        oldest[page_id] = min(oldest.get(page_id, day), day)
        if item.tag and item.tag.current.page_id == page_id:
            heads[page_id] = item.tag.current
    aliases = _moved_titles(site, facts, heads, oldest)
    per_log: dict[str, dict[str, set[_Subject]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for item, day in exact:
        log_title = deletion_log_title(day, files=item.kind == "ffd")
        for name in aliases.get(item.subject.page_id, ()):
            if name not in subjects:
                per_log[log_title][name].add(item.subject)
    return {
        log: {
            name: next(iter(owners))
            for name, owners in names.items()
            if len(owners) == 1
        }
        for log, names in per_log.items()
    }


def _moved_titles(
    site: BaseSite,
    facts: AlertMetadata,
    heads: dict[int, RevisionContent],
    oldest: dict[int, dt.date],
) -> dict[int, tuple[str, ...]]:
    """Return former titles, batching new checks."""
    aliases = {}
    keys = {
        page_id: facts.observation(head, f"moves:1:{oldest[page_id]}")
        for page_id, head in heads.items()
    }
    for page_id, key in keys.items():
        if (saved := facts.saved_titles(heads[page_id], key)) is not None:
            aliases[page_id] = saved
    pending = {key: day for key, day in oldest.items() if key not in aliases}
    if pending:
        fresh = previous_titles(site, pending)
        for page_id in pending:
            aliases[page_id] = fresh.get(page_id, ())
            if page_id in keys:
                facts.titles(
                    heads[page_id],
                    keys[page_id],
                    partial(fresh.get, page_id, ()),
                )
    return aliases


def _merge_rows(
    site: BaseSite,
    sources: dict[str, SourcePage],
    subjects: Mapping[str, _Subject],
    facts: AlertMetadata,
) -> Iterable[ProjectAlert]:
    """Follow linked merge topics to the signed original proposal.

    Yields:
        Central merge cases enriched with their verified hosted threads.
    """
    board = sources[MERGE_REQUESTS]
    if board.revision is None or board.redirect:
        return
    observed = facts.evidence(
        board.revision,
        "merge:1",
        partial(parse_merge_board, site, board, include_closed=True),
    )
    matches = {
        title: rows for title, rows in observed.items() if title in subjects
    }
    hosted = {
        location.split("#", 1)[0]
        for entries in matches.values()
        for item in entries
        if item.closed_at is None
        and (location := item.discussion_title)
        and "#" in location
        and location.split("#", 1)[0] != board.title
    }
    _load_titles(site, sources, sorted(hosted))
    for title, entries in matches.items():
        identities = _shared_merge_cases(entries)
        for item in entries:
            row = _base_row(site, subjects[title], item.kind)
            row["discussion_url"] = _section_url(
                site, item.discussion_title or board.title
            )
            row["discussion_kind"] = "discussion"
            opening = (
                _merge_original(site, subjects[title], sources, item, facts)
                if item.closed_at is None
                else None
            )
            if opening is None:
                opening = _Discussion(item, board.revision.revision_id)
            _row_evidence(site, row, opening.evidence, opening.revision_id)
            if item in identities:
                row["case_id"] = identities[item]
            yield row


def _shared_merge_cases(
    entries: tuple[AlertEvidence, ...],
) -> dict[AlertEvidence, str]:
    """Give separately signed merge requests sharing an anchor a key.

    Returns:
        A stable identity based on the original filing and its targets.
    """
    by_section: dict[str, dict[AlertEvidence, str]] = defaultdict(dict)
    for item in entries:
        if not (item.discussion_title and item.started_at and item.nominator):
            continue
        signature = (
            item.started_at.isoformat(),
            item.nominator,
            item.direction,
            tuple(sorted(set(item.targets))),
        )
        by_section[item.discussion_title][item] = sha256(
            repr(signature).encode(),
        ).hexdigest()
    return {
        item: key
        for group in by_section.values()
        if len(set(group.values())) > 1
        for item, key in group.items()
    }


def _merge_original(
    site: BaseSite,
    subject: _Subject,
    sources: Mapping[str, SourcePage],
    entry: AlertEvidence,
    facts: AlertMetadata,
) -> _Discussion | None:
    """Verify the opening of an explicitly linked merge topic.

    Returns:
        An opening at or before central filing, if the topic matches.
    """
    if not entry.discussion_title or "#" not in entry.discussion_title:
        return None
    title = entry.discussion_title.split("#", 1)[0]
    source = sources.get(title)
    if (
        source is None
        or source.redirect
        or source.revision is None
        or title == MERGE_REQUESTS
    ):
        return None
    query = replace(
        entry,
        started_at=None,
        started_on=None,
        nominator=None,
        section=None,
    )
    evidence = _discussion_match(
        facts, query, subject.page(site), source.revision
    )
    if (
        evidence is None
        or evidence.started_at is None
        or (
            entry.started_at is not None
            and evidence.started_at > entry.started_at
        )
    ):
        return None
    return _Discussion(
        replace(
            evidence,
            targets=evidence.targets or entry.targets,
            direction=evidence.direction or entry.direction,
            reason=evidence.reason or entry.reason,
        ),
        source.revision.revision_id,
    )


def _central_rows(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    sources: dict[str, SourcePage],
    subjects: Mapping[str, _Subject],
    marked: list[_Marked],
    now: dt.datetime,
    *,
    facts: AlertMetadata,
    previous_deletions: Mapping[str, dict[tuple[str, str], ProjectAlert]],
) -> tuple[list[ProjectAlert], list[ProjectAlert], dict[str, frozenset[str]]]:
    """Read central boards independently of tag coverage.

    Returns:
        Active cases, recorded results and closed daily log titles.
    """
    daily_logs = sorted(
        set(deletion_log_titles(site, now, _tagged_dates(marked), facts=facts))
        | previous_deletions.keys()
    )
    boards = (*daily_logs, MERGE_REQUESTS, *SUBMISSION_BOARDS.values())
    _load_titles(site, sources, boards)
    tagged = defaultdict(set)
    for item in marked:
        if item.kind in _DELETION_KINDS:
            tagged[item.subject.page(site).title()].add(item.kind)
    aliases = _deletion_aliases(site, subjects, marked, facts)
    rows, results, closed = _deletion_rows(
        site,
        sources,
        daily_logs,
        subjects,
        facts=facts,
        tagged=tagged,
        aliases=aliases,
        previous=previous_deletions,
        now=now,
    )
    for row in _merge_rows(site, sources, subjects, facts):
        (results if row.get("closed_at") else rows).append(row)
    ai_tags = {
        item.subject.page(site).title(): item.tag.evidence
        for item in marked
        if item.kind == "llmprod" and item.tag is not None
    }
    for kind, title in SUBMISSION_BOARDS.items():
        board = sources[title]
        eligible = ai_tags.keys() if kind == "llmprod" else subjects.keys()
        if board.revision is None or board.redirect or not eligible:
            continue
        observed = facts.evidence(
            board.revision,
            f"submission:1:{kind}",
            partial(parse_submissions, site, kind, board),
        )
        matches = {
            name: rows for name, rows in observed.items() if name in eligible
        }
        if kind == "llmprod":
            matches = {
                subject: match_llmprod_submission(entries, ai_tags[subject])
                for subject, entries in matches.items()
            }
        rows.extend(_board_rows(site, subjects, matches, board))
    return rows, results, closed


def _discussion_titles(site: BaseSite, item: _Marked) -> tuple[str, ...]:
    """Find possible local discussion titles.

    Returns:
        Explicit locations first, then the subject and counterpart
        talks.
    """
    if item.tag is None or item.kind not in _LOCAL_DISCUSSION_KINDS:
        return ()
    evidence = item.tag.evidence
    named = []
    if evidence.discussion_title:
        named.append(evidence.discussion_title.split("#", 1)[0])
    talk = item.subject.talk(site)
    if talk is not None:
        named.append(talk.title())
    if item.subject.namespace == _DRAFT_NAMESPACE and item.kind in {
        "merge",
        "split",
    }:
        named.append(
            _page(site, item.subject.database_title, Namespace.TALK).title()
        )
    for target in evidence.targets:
        page = Page(site, target.split("#", 1)[0])
        talk = page if page.isTalkPage() else page.toggleTalkPage()
        if talk is not None:
            named.append(talk.title())
    return tuple(dict.fromkeys(named))


def _discussion_match(
    facts: AlertMetadata,
    query: AlertEvidence,
    subject: Page,
    revision: RevisionContent,
) -> AlertEvidence | None:
    """Return the discussion under the same subject and proposal."""
    title = subject.title()
    dependency = sha256(repr((title, query)).encode()).hexdigest()

    def parse() -> dict[str, tuple[AlertEvidence, ...]]:
        """Return the matched topic or a confirmed empty result."""
        result = match_alert_discussion(
            query, subject, Page(subject.site, revision.title), revision.text
        )
        return {title: (result,)} if result is not None else {}

    rows = facts.evidence(revision, f"discussion:1:{dependency}", parse)
    return rows[title][0] if title in rows else None


def _local_match(
    site: BaseSite,
    item: _Marked,
    sources: Mapping[str, SourcePage],
    titles: Iterable[str],
    facts: AlertMetadata,
) -> _Discussion | None:
    """Verify the actual local topic under a selected discussion page.

    Returns:
        The only independently matched topic, with its observed source.
    """
    if item.tag is None:
        return None
    resolved = {}
    for title in titles:
        source = sources.get(title)
        if source is None or source.redirect or source.revision is None:
            continue
        result = _discussion_match(
            facts, item.tag.evidence, item.subject.page(site), source.revision
        )
        if result is not None and result.discussion_title:
            resolved[result.discussion_title] = _Discussion(
                result,
                source.revision.revision_id,
            )
    if len(resolved) == 1:
        return next(iter(resolved.values()))
    explicit = item.tag.evidence.discussion_title
    return resolved.get(explicit)


def _archive_titles(site: BaseSite, title: str) -> list[str]:
    """Return bounded archive titles under an exact talk page."""
    prefix = title + "/"
    pages = pages_with_prefix(site, prefix, recent_limit=_ARCHIVE_SAMPLE)
    return [
        name
        for name in pages["full_title"]
        if _ARCHIVE.match(name.removeprefix(prefix))
    ]


def _archives(
    site: BaseSite,
    titles: Iterable[str],
    sources: Mapping[str, SourcePage],
    facts: AlertMetadata,
) -> dict[str, tuple[str, ...]]:
    """Select a bounded set of actual archive subpages under each talk.

    Returns:
        Existing archive titles only, with no guessed discussion links.
    """
    found = {}
    for title in dict.fromkeys(titles):
        page = Page(site, title)
        if not page.isTalkPage():
            continue
        head = sources[title].revision
        found[title] = (
            facts.titles(
                head,
                facts.observation(head, f"archives:1:{title}"),
                partial(_archive_titles, site, title),
            )
            if head is not None
            else tuple(_archive_titles(site, title))
        )
    return found


def _local_discussions(
    site: BaseSite,
    marked: list[_Marked],
    sources: dict[str, SourcePage],
    facts: AlertMetadata,
) -> dict[int, _Discussion]:
    """Match batched current and archived talk topics.

    Returns:
        Verified local discussion evidence by tagged candidate position.
    """
    titles = [_discussion_titles(site, item) for item in marked]
    _load_titles(site, sources, (title for group in titles for title in group))
    found = {}
    unresolved = {}
    for index, (item, group) in enumerate(zip(marked, titles, strict=True)):
        discussion = _local_match(site, item, sources, group, facts)
        if discussion is not None:
            found[index] = discussion
        elif group and item.kind in {"merge", "split", "move"}:
            unresolved[index] = group
    archives = _archives(
        site,
        (title for group in unresolved.values() for title in group),
        sources,
        facts,
    )
    _load_titles(
        site,
        sources,
        (title for group in archives.values() for title in group),
    )
    for index, group in unresolved.items():
        candidates = [
            name for title in group for name in archives.get(title, ())
        ]
        discussion = _local_match(
            site, marked[index], sources, candidates, facts
        )
        if discussion is not None:
            found[index] = discussion
    return found


def _tag_opening(
    tag: ActiveTag,
    edit: TagRevision | None,
) -> _Discussion:
    """Use edit metadata where it supports the same current proposal.

    Returns:
        Current template fields with coherent verified opening evidence.
    """
    evidence = tag.evidence
    if evidence.kind in ARTICLE_FLAGS:
        evidence = replace(evidence, started_at=None, started_on=None)
    if edit is None:
        return _Discussion(evidence, tag.current.revision_id)
    same_instant = evidence.started_at is None or (
        abs(evidence.started_at - edit.timestamp) <= dt.timedelta(minutes=2)
    )
    same_date = evidence.started_on is None or (
        edit.timestamp.date().isoformat().startswith(evidence.started_on)
    )
    same_author = (
        evidence.nominator is None or edit.author == evidence.nominator
    )
    if not (same_instant and same_date and same_author):
        return _Discussion(evidence, tag.current.revision_id)
    return _Discussion(
        replace(
            evidence,
            started_at=evidence.started_at or edit.timestamp,
            started_on=None,
            nominator=evidence.nominator or edit.author,
        ),
        edit.revision_id,
        tag_placement=True,
    )


def _local_opening(
    tag: _Discussion,
    discussion: _Discussion | None,
    *,
    recorded: AlertEvidence,
) -> _Discussion:
    """Keep the date and byline of the actual proposal.

    Returns:
        A signed earlier proposal or the independently evidenced active
        tag.
    """
    if discussion is None:
        return tag
    original, local = tag.evidence, discussion.evidence
    if local.started_at is None or (
        recorded.nominator and local.nominator != recorded.nominator
    ):
        return tag
    merge_or_split = original.kind in {"merge", "split"}
    if (
        merge_or_split
        and original.started_at
        and local.started_at > original.started_at
    ):
        return tag
    if original.started_on:
        local_date = local.started_at.date().isoformat()[
            : len(original.started_on)
        ]
        link = unquote(recorded.discussion_title or "").replace(" ", "_")
        venue = unquote(local.discussion_title or "").replace(" ", "_")
        earlier_linked = (
            merge_or_split
            and local_date < original.started_on
            and local.nominator
            and "#" in link
            and link == venue
        )
        if local_date != original.started_on and not earlier_linked:
            return tag
    return _Discussion(
        replace(
            local,
            targets=local.targets or original.targets,
            direction=local.direction or original.direction,
            reason=local.reason or original.reason,
        ),
        discussion.revision_id,
    )


def _tag_row(
    site: BaseSite,
    item: _Marked,
    discussion: _Discussion | None,
    edit: TagRevision | None,
) -> ProjectAlert:
    """Build a tagged case from its verified evidence.

    Returns:
        A single current tagged case with its supported fields.
    """
    row = _base_row(site, item.subject, item.kind)
    if item.tag is not None:
        if (
            item.kind == "split"
            and item.tag.current.page_id == item.subject.page_id
            and (section := item.tag.evidence.section)
        ):
            row["url"] = _section_url(site, f"{row['title']}#{section}")
        local = discussion.evidence if discussion is not None else None
        if local is not None:
            row["discussion_url"] = _section_url(site, local.discussion_title)
            row["discussion_kind"] = "discussion"
        elif item.kind == "afc":
            row["discussion_url"] = row["url"]
            row["discussion_kind"] = "discussion"
        elif item.kind in _TALK_KINDS and item.tag.evidence.section:
            section = item.tag.evidence.discussion_title
            if section:
                row["discussion_url"] = _section_url(site, section)
                row["discussion_kind"] = "discussion"
        opening = _local_opening(
            _tag_opening(item.tag, edit),
            discussion,
            recorded=item.tag.evidence,
        )
        _row_evidence(site, row, opening.evidence, opening.revision_id)
        if opening.tag_placement:
            row["opening_kind"] = "tag"
    if row["discussion_url"] is None and item.kind in _LOCAL_DISCUSSION_KINDS:
        talk = item.subject.talk(site)
        if talk is not None and item.subject.talk_id is not None:
            row["discussion_url"] = talk.full_url()
            row["discussion_kind"] = "talk"
    return row


def _tag_rows(
    site: BaseSite,
    marked: list[_Marked],
    sources: dict[str, SourcePage],
    central: list[ProjectAlert],
    facts: AlertMetadata,
) -> list[ProjectAlert]:
    """Collect discussion and tag history for tagged cases.

    Returns:
        Live tag cases with comparable scope to the central
        observations.
    """
    missing_openings = {
        (row["page_id"], row["kind"])
        for row in central
        if not _opening_date(row) or not row.get("nominator")
    }
    complete_central = {
        (row["page_id"], row["kind"]) for row in central
    } - missing_openings
    discussions = _local_discussions(site, marked, sources, facts)
    pending = {
        index: item.tag
        for index, item in enumerate(marked)
        if item.tag is not None
        and item.kind != "afc"
        and (
            item.kind in PROJECT_ALERT_TAG_PLACEMENT_KINDS
            or (
                (item.subject.page_id, item.kind) not in complete_central
                and not (
                    item.tag.evidence.started_at
                    and item.tag.evidence.nominator
                )
            )
        )
    }
    history = find_tag_openings(
        site,
        list(pending.values()),
        partial(_tag_evidence, facts),
        facts=facts,
    )
    edits = {
        index: history[position]
        for position, index in enumerate(pending)
        if position in history
    }
    rows = [
        _tag_row(site, item, discussions.get(index), edits.get(index))
        for index, item in enumerate(marked)
    ]
    for index, edit in edits.items():
        if marked[index].kind in PROJECT_ALERT_TAG_PLACEMENT_KINDS:
            rows[index]["tag_placement"] = {
                "timestamp": edit.timestamp.astimezone(dt.UTC).isoformat(
                    timespec="seconds"
                ),
                "editor": edit.author,
                "revision_id": edit.revision_id,
            }
    return rows


def _target_titles(row: ProjectAlert) -> set[tuple[str, str]]:
    """Compare related page titles without their fragments.

    Returns:
        The comparable title and direction of each target.
    """
    return {
        (target["title"].split("#", 1)[0], target["direction"])
        for target in row.get("targets") or []
    }


def _opening_date(row: ProjectAlert) -> str | None:
    """Read the best recorded date.

    Returns:
        The strongest recorded opening date, if available.
    """
    return row.get("started_at") or row.get("started_on")


def _agree(primary: ProjectAlert, other: ProjectAlert) -> bool:
    """Check compatible dates, named subjects, and counterpart links.

    Returns:
        Whether observations can describe the same workflow.
    """
    primary_targets, other_targets = (
        _target_titles(primary),
        _target_titles(other),
    )
    if primary_targets and other_targets and primary_targets != other_targets:
        return False
    first, second = primary.get("nominator"), other.get("nominator")
    if first and second and first != second:
        return False
    earlier, later = _opening_date(primary), _opening_date(other)
    return (
        not earlier
        or not later
        or (earlier.startswith(later) or later.startswith(earlier))
    )


def _retain_tag_placement(primary: ProjectAlert, donor: ProjectAlert) -> None:
    """Keep the earliest verified placement for a matched proposal."""
    if placement := donor.get("tag_placement"):
        previous = primary.get("tag_placement")
        if previous is None or placement["timestamp"] < previous["timestamp"]:
            primary["tag_placement"] = placement


def _attach_matching_tag(
    row: ProjectAlert, candidates: list[ProjectAlert]
) -> None:
    """Match a verified tag to one proposal by venue and targets."""
    if "tag_placement" not in row:
        return
    targets = _target_titles(row)
    matches = []
    for candidate in candidates:
        other_targets = _target_titles(candidate)
        same_section = (
            row.get("discussion_kind")
            == candidate.get("discussion_kind")
            == "discussion"
            and row["discussion_url"] == candidate["discussion_url"]
        )
        if (targets and targets == other_targets) or (
            same_section and not (targets and other_targets)
        ):
            matches.append(candidate)
    if len(matches) == 1:
        _retain_tag_placement(matches[0], row)


def _supplement(primary: ProjectAlert, donor: ProjectAlert) -> None:
    """Fill missing fields from compatible evidence."""
    if not _agree(primary, donor):
        _attach_matching_tag(donor, [primary])
        return
    _retain_tag_placement(primary, donor)
    if not primary.get("targets") and donor.get("targets"):
        primary["targets"] = donor["targets"]
    if not primary.get("reason") and donor.get("reason"):
        primary["reason"] = donor["reason"]
    if _opening_date(primary) is None and _opening_date(donor) is not None:
        for field in (
            "started_at",
            "started_on",
            "opening_kind",
            "source_revision_id",
            "source_url",
        ):
            if field in donor:
                primary[field] = donor[field]
    if (
        not primary.get("nominator")
        and donor.get("nominator")
        and (
            not donor.get("opening_kind")
            or primary.get("opening_kind") == "tag"
        )
    ):
        primary["nominator"] = donor["nominator"]


def _add_local_case(bucket: list[ProjectAlert], row: ProjectAlert) -> None:
    """Attach a compatible tag or retain a separate verified venue."""
    if not bucket:
        bucket.append(row)
        return
    exact = [
        item
        for item in bucket
        if item["discussion_url"] == row["discussion_url"]
    ]
    verified = row.get("discussion_kind") == "discussion"
    if (
        not exact
        and len(bucket) == 1
        and bucket[0].get("discussion_kind") != "discussion"
    ):
        if verified:
            _supplement(row, bucket[0])
            bucket[0] = row
        else:
            _supplement(bucket[0], row)
        return
    candidates = exact or bucket
    comparable_venues = bool(exact) or not verified
    compatible = [item for item in candidates if _agree(item, row)]
    if not comparable_venues:
        compatible = [
            item
            for item in compatible
            if row["kind"] == "merge"
            and _opening_date(item)
            and _opening_date(row)
        ]
    if len(compatible) == 1:
        _supplement(compatible[0], row)
    elif not compatible:
        if comparable_venues:
            _attach_matching_tag(row, candidates)
        else:
            bucket.append(row)


def _coalesce(
    central: list[ProjectAlert],
    local: list[ProjectAlert],
) -> list[ProjectAlert]:
    """Coalesce repeated observations of the same request.

    Returns:
        Current cases sorted by workflow, subject and actual venue.
    """
    cases: dict[tuple[int, str], list[ProjectAlert]] = defaultdict(list)
    seen = set()
    for row in central:
        subject = row["page_id"], row["kind"]
        identity = subject, row["discussion_url"], row.get("case_id")
        if identity not in seen:
            seen.add(identity)
            cases[subject].append(row)
    for row in local:
        _add_local_case(cases[row["page_id"], row["kind"]], row)
    return sorted(
        (row for bucket in cases.values() for row in bucket),
        key=lambda row: (
            row["kind"],
            row["title"],
            row["page_id"],
            row["discussion_url"] or "",
            row.get("case_id") or "",
        ),
    )


def _board_case_key(row: ProjectAlert) -> tuple[object, ...]:
    """Identify cases that may share an anchor.

    Returns:
        The subject, location, signature and proposed directions.
    """
    return (
        row["page_id"],
        row["kind"],
        row["discussion_url"],
        row.get("started_at"),
        row.get("nominator"),
        frozenset(
            (target["url"], target["direction"])
            for target in row.get("targets") or ()
        ),
    )


def _recent_alert_results(
    items: list[ProjectAlert],
    results: list[ProjectAlert],
    previous: dict,
    now: dt.datetime,
) -> list[ProjectAlert]:
    """Keep verified board results after they leave the original list.

    Returns:
        The recent results, accounting for reopened cases.
    """
    current = {_board_case_key(row) for row in items}
    observed = {_board_case_key(row): row for row in results}
    for row in previous.get("items", []):
        if row.get("tag_placement") and (
            result := observed.get(_board_case_key(row))
        ):
            _retain_tag_placement(result, row)
    for row in previous.get("closed_items", []):
        if row["kind"] not in _DELETION_KINDS:
            key = _board_case_key(row)
            if key not in current:
                observed.setdefault(key, row)
    return [
        row
        for row in observed.values()
        if recent_project_closure(
            row.get("closed_at") or row.get("closed_observed_at"), now
        )
    ]


def _news_candidates(
    site: BaseSite,
    subjects: Mapping[str, _Subject],
    now: dt.datetime,
) -> list[ProjectAlert] | None:
    """Read current nominations separately from the other alert boards.

    Returns:
        Dated nominations of current articles, or none when the public
        board revision or its structure cannot be verified.
    """
    if not subjects:
        return []
    try:
        (board,) = read_current_pages(site, [ITN_CANDIDATES])
        revision = board.revision
        if (
            board.redirect
            or board.title != ITN_CANDIDATES
            or board.namespace != Namespace.PROJECT
            or revision is None
            or revision.title != ITN_CANDIDATES
        ):
            return None
        nominations = parse_itn_candidates(revision.text, today=now.date())
    except Exception as error:  # ruff: ignore[blind-except] - One independent board may be unavailable.
        _LOGGER.warning(
            "ITN candidates unavailable (%s).", type(error).__name__
        )
        return None
    rows = []
    for entry in nominations:
        subject = subjects.get(first_upper(entry.title))
        if (
            subject is None
            or subject.namespace != Namespace.MAIN
            or subject.redirect
        ):
            continue
        row = _base_row(site, subject, "itnc")
        row["started_on"] = entry.date.isoformat()
        row["candidate_status"] = entry.status
        row["recent_death"] = entry.recent_death
        row["discussion_kind"] = "discussion"
        row["discussion_url"] = _section_url(
            site, f"{board.title}#{entry.heading}"
        )
        row["source_revision_id"] = revision.revision_id
        row["source_url"] = _section_url(
            site,
            f"Special:PermanentLink/{revision.revision_id}#{entry.heading}",
        )
        rows.append(row)
    return (
        rows
        if valid_report_data("project_alerts", {"items": rows}, 1)
        else None
    )


def collect_alerts(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    now: dt.datetime | None = None,
    previous: dict | None = None,
    metadata_path: Path | None = None,
) -> ProjectAlertReport:
    """Read active project cases and recent decisions.

    Args:
        site: Chinese Wikipedia source client and replica identity.
        membership: Current project subjects and their associated talk
        pages.
        now: Aware observation clock used to select current deletion
        logs.
        previous: Last complete report with earlier case identities.
        metadata_path: Retained parser facts, or none for memory only.

    Returns:
        Complete active cases and optional recent closed cases.
    """
    clock = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    previous = previous or {}
    facts = AlertMetadata(site.dbName(), metadata_path, observed_at=clock)
    prior_deletions = _previous_deletion_logs(previous, clock)
    subjects = {} if membership.is_empty() else _subjects(site, membership)
    if not subjects and not prior_deletions:
        facts.save()
        retained = _recent_alert_results([], [], previous, clock)
        return (
            {"items": [], "closed_items": retained}
            if retained
            else {"items": []}
        )
    marked, sources = (
        _read_marked(
            site, _category_marks(site, membership), subjects.values(), facts
        )
        if subjects
        else ([], {})
    )
    central, results, closed = _central_rows(
        site,
        sources,
        subjects,
        marked,
        clock,
        previous_deletions=prior_deletions,
        facts=facts,
    )
    marked = [
        item
        for item in marked
        if (day := _tagged_day(item)) is None
        or item.subject.page(site).title()
        not in closed.get(
            deletion_log_title(day, files=item.kind == "ffd"),
            (),
        )
    ]
    local = _tag_rows(site, marked, sources, central, facts)
    nominations = _news_candidates(site, subjects, clock)
    items = _coalesce([*central, *(nominations or [])], local)
    report: ProjectAlertReport = {"items": items}
    if nominations is None:
        report["itnc_unavailable"] = True
    retained = _recent_alert_results(items, results, previous, clock)
    if retained:
        report["closed_items"] = retained
    facts.save()
    return report
