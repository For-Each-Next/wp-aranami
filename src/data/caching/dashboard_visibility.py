"""Recheck saved dashboard evidence after a revision restriction."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from hashlib import sha256
from itertools import batched
from typing import TYPE_CHECKING
from urllib.parse import unquote

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data import project_base
from data.articles import revision_timeline
from data.caching.extracts import ExtractCache
from data.paths import storage_path
from data.project_revision_database import CONFIG_PATH
from data.revision_invalidations import restriction_identity
from data.revisions import RevisionStore
from data.website import (
    APPEARANCE_SECTIONS,
    read_timestamp,
    scheduled_revision,
)
from shared.review_sources import PROJECT_CATEGORIES
from shared.support.files import (
    atomic_json,
    encode_json,
    exclusive_file_lock,
    file_identity,
    read_json_object,
)

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterator
    from pathlib import Path

_PATH = "cache/zhwiki-dashboard-visibility.json"
_LOGGER = logging.getLogger(__name__)
_MAX_BYTES = 1024 * 1024
_LEADS = ("extract", "extract_zh", "extract_hant", "extract_tw", "extract_hk")
_KEEP, _CLEAR, _DROP = "0", "1", "2"
_REPORTS = {
    key: name for name, keys in APPEARANCE_SECTIONS.items() for key in keys
} | {"upcoming": "recognized", "featured_schedule": "recognized"}


def dependencies(runtime: Path) -> tuple[Path, ...]:
    """Return the files that determine dynamic dashboard visibility."""
    return (
        runtime / "data/revisions/restricted-epoch",
        runtime / CONFIG_PATH,
        runtime / _PATH,
    )


def _groups(snapshot: dict) -> Iterator[tuple[str, str, list[dict]]]:
    """Yield sensitive row lists in stable projection order."""
    for section, keys in (
        ("homepage", sorted(snapshot["homepage"])),
        ("homepage_forecasts", sorted(snapshot.get("homepage_forecasts", {}))),
        ("pageviews", ("items",)),
        ("reviews", ("items", "closed_items", "discussions")),
        ("project_alerts", ("items", "closed_items")),
    ):
        for key in keys:
            if rows := (snapshot.get(section) or {}).get(key):
                yield section, key, rows


@dataclass(frozen=True, slots=True)
class _Evidence:
    """Keep article text separate from the activity it illustrates."""

    lead: int | None = None
    activity: int | None = None
    tag: int | None = None
    tag_opening: bool = False


def _review_source(row: dict, talk: int | None) -> int | None:
    """Return the signed decision's revision or the active talk head."""
    if "source_revision" in row:
        return row["source_revision"] or 0
    if isinstance(url := row.get("source_url"), str):
        match = re.search(r"/Special:PermanentLink/([0-9]+)", unquote(url))
        if match:
            return int(match[1])
    if row.get("review_type") in PROJECT_CATEGORIES:
        return talk or 0
    return None


def _creation_months(
    runtime: Path, cards: list[dict], members: pl.DataFrame
) -> None:
    """Attach annual chart starts only for verified current articles."""
    for card in cards:
        card.pop("creation_month", None)
    titles = [
        card["title"]
        for card in cards
        if card.get("yearly") and card["extract_zh"]
    ]
    if not titles:
        return
    pages = members.filter(
        pl.col("full_title").is_in(titles),
        (pl.col("page_deleted") & 1) == 0,
        pl.col("page_is_redirect") == 0,
    ).select("full_title", "page_id", head="page_revision")
    try:
        history = revision_timeline.edit_years(
            runtime, pages.select("page_id", "head")
        )
    except OSError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning("Annual traffic chart start dates unavailable.")
        return
    months = dict(
        history
        .group_by("page_id")
        .agg(pl.col("first_edit").min().dt.to_string("%Y-%m"))
        .join(pages, on="page_id")
        .select("full_title", "first_edit")
        .iter_rows()
    )
    for card in cards:
        month = months.get(card["title"])
        if month and month[:4] <= card["yearly"]["date"]:
            card["creation_month"] = month


def _saved_cards(
    runtime: Path,
    rows: list[dict],
    observed: dt.datetime,
    members: pl.DataFrame,
    *,
    ranking: bool,
) -> list[dict]:
    """Return introductions for the selected public heads only."""
    root = runtime / "data/parsed"
    extracts = ExtractCache(
        root / "article-extracts",
        observed,
        lambda *_: None,
        membership=members,
    )
    if ranking:
        extracts.use_ranking(root / "pageview-extracts")
    cards = extracts.cached(rows)
    if ranking:
        _creation_months(runtime, cards, members)
    return cards


def ranking_cards(
    runtime: Path, snapshot: dict, *, cycle: dt.datetime, observed: dt.datetime
) -> list[dict] | None:
    """Bind today's selected traffic rows to this dashboard's articles.

    Returns:
        Complete cards, or none while an original is unverified.
        Restricted and redirected heads retain public metrics only.

    Raises:
        ValueError: The project selection changed during assembly.
    """
    rows = snapshot["pageviews"]["items"]
    if not rows:
        return []
    selected = project_base.project_members(
        "zhwiki", "电子游戏", cycle=cycle, runtime=runtime
    )
    if selected is None or selected[0] != observed:
        message = "Dashboard ranking requires the same project observation."
        raise ValueError(message)
    members = _subjects(snapshot, selected[1])
    cards = _saved_cards(runtime, rows, observed, members, ranking=True)
    missing = {row["title"] for row in cards if not row["extract_zh"]}
    if missing:
        withheld = members.filter(
            ((pl.col("page_deleted") & 1) != 0)
            | (pl.col("page_is_redirect") == 1)
        )
        if missing.difference(withheld["full_title"]):
            return None
    return cards


def _subjects(snapshot: dict, members: pl.DataFrame) -> pl.DataFrame:
    """Return only the named mainspace subjects with unique titles."""
    titles = {
        row.get("subject_title") if key == "discussions" else row["title"]
        for _, key, rows in _groups(snapshot)
        for row in rows
    }
    return (
        members
        .filter(pl.col("page_namespace") == 0)
        .with_columns(
            full_title=pl.col("page_title").str.replace_all("_", " ")
        )
        .filter(pl.col("full_title").is_in(list(titles)))
        .unique(subset="full_title", keep="none")
    )


def _current(snapshot: dict, section: str, key: str) -> bool:
    """Check a live section before deriving its article or talk head.

    Returns:
        Whether the data follows the selected dashboard observation.
    """
    report = snapshot["reports"][_REPORTS.get(key, section)]
    return (
        section != "pageviews"
        and key != "closed_items"
        and not report["failed"]
        and read_timestamp(report["last_success_at"])
        == read_timestamp(snapshot["updated_at"])
    )


def _activity_source(
    section: str, key: str, row: dict, talk: int | None
) -> int | None:
    """Return the saved revision underlying an activity row."""
    if section == "reviews":
        return _review_source(row, talk)
    if key == "news":
        return row.get("source_revision")
    if key == "featured_schedule":
        return scheduled_revision(row) or 0
    return None


def _evidence(
    runtime: Path,
    snapshot: dict,
    selected: tuple[dt.datetime, pl.DataFrame] | None,
) -> Iterator[_Evidence]:
    """Yield revision dependencies, using zero for unverified text."""
    articles, talks = {}, {}
    if selected and selected[0] != read_timestamp(snapshot["updated_at"]):
        selected = None
    if selected is not None:
        observed = selected[0]
        members = _subjects(snapshot, selected[1])
        articles = dict(
            members
            .filter(pl.col("page_is_redirect") == 0)
            .select("full_title", "page_revision")
            .iter_rows()
        )
        talks = dict(members.select("full_title", "talk_revision").iter_rows())
    for section, key, rows in _groups(snapshot):
        if section == "project_alerts":
            for row in rows:
                source = row.get("source_revision_id")
                tag = (row.get("tag_placement") or {}).get("revision_id")
                yield _Evidence(
                    activity=source,
                    tag=tag,
                    tag_opening=row.get("opening_kind") == "tag",
                )
            continue
        current = _current(snapshot, section, key)
        talk_heads = talks if current else {}
        if key == "discussions":
            for row in rows:
                source = row.get(
                    "source_revision", talk_heads.get(row.get("subject_title"))
                )
                yield _Evidence(activity=source or 0)
            continue
        verified = [True] * len(rows)
        if selected is not None and not current:
            saved = _saved_cards(
                runtime,
                rows,
                observed,
                members,
                ranking=section == "pageviews",
            )
            verified = [
                all(
                    not row.get(field) or row[field] == card.get(field)
                    for field in (*_LEADS, "creation_month")
                )
                for row, card in zip(rows, saved, strict=True)
            ]
        for row, confirmed in zip(rows, verified, strict=True):
            lead = articles.get(row["title"], 0) if confirmed else 0
            yield _Evidence(
                lead
                if row.get("creation_month")
                or any(row.get(field) for field in _LEADS)
                else None,
                _activity_source(
                    section, key, row, talk_heads.get(row["title"])
                ),
            )


def _archive(runtime: Path, needed: set[int]) -> Iterator[tuple[int, dict]]:
    """Yield known headers and distinguish damaged files from misses."""
    revisions = RevisionStore.for_wiki(runtime, "zhwiki")
    local = RevisionStore.local(runtime, "zhwiki")
    for batch in batched(needed, 256, strict=False):
        headers = revisions.metadata_many(batch)
        for revision in batch:
            if revision in headers:
                yield revision, headers[revision]
            elif local.metadata_identity(revision) is not None:
                yield revision, {"status": "unavailable"}


def _restricted(
    runtime: Path,
    selected: tuple[dt.datetime, pl.DataFrame] | None,
    needed: set[int],
) -> tuple[set[int], set[int]]:
    """Return withheld bodies and actors for referenced revisions."""
    owners, blocked, anonymous = {}, set(), set()
    if not needed:
        return blocked, anonymous
    if selected:
        for prefix, owner in (("page", "page_id"), ("talk", "talk_page_id")):
            column = f"{prefix}_revision"
            rows = selected[1].filter(pl.col(column).is_in(list(needed)))
            for revision, page, flags in rows.select(
                column, owner, f"{prefix}_deleted"
            ).iter_rows():
                owners[revision] = page
                if flags is None or flags & 1:
                    blocked.add(revision)
                if flags is None or flags & 4:
                    anonymous.add(revision)
    for revision, row in _archive(runtime, needed):
        owner = owners.get(revision)
        hidden = row.get("hidden_fields") or ()
        if (
            row.get("status") != "available"
            or "text" in hidden
            or (owner is not None and row.get("page_id") not in {None, owner})
        ):
            blocked.add(revision)
        if "user" in hidden or ("user" in row and not row["user"]):
            anonymous.add(revision)
    return blocked, anonymous


def withheld_bulletins(runtime: Path, revisions: set[int]) -> set[int]:
    """Check saved bulletin proofs for a new daily newsletter.

    Returns:
        Revisions whose text is withheld. A failed header lookup
        withholds all candidates. Bulletin templates are independent
        of the project's article and talk heads.
    """
    try:
        blocked, _ = _restricted(runtime, None, revisions)
    except OSError, ValueError, pl.exceptions.PolarsError, SQLAlchemyError:
        _LOGGER.warning("Cannot verify newsletter news. Withholding proofs.")
        return revisions
    return blocked


def _decisions(runtime: Path, snapshot: dict, cycle: dt.datetime) -> str:
    """Return one action per row after checking revision headers."""
    selected = project_base.project_members(
        "zhwiki", "电子游戏", cycle=cycle, runtime=runtime
    )
    evidence = list(_evidence(runtime, snapshot, selected))
    needed = {
        revision
        for record in evidence
        for revision in (record.lead, record.activity, record.tag)
        if type(revision) is int and 0 < revision < 2**63
    }
    blocked, anonymous = _restricted(runtime, selected, needed)

    def withheld(revision: int | None) -> bool:
        return revision is not None and (
            type(revision) is not int
            or revision not in needed
            or revision in blocked
        )

    return "".join(
        _DROP
        if withheld(item.activity)
        or withheld(item.tag)
        or item.tag in anonymous
        or (item.tag_opening and item.activity in anonymous)
        else _CLEAR
        if withheld(item.lead)
        else _KEEP
        for item in evidence
    )


def _mask(snapshot: dict, decisions: str | None) -> dict:
    """Return a detached selection, withholding uncertain evidence."""
    result = snapshot.copy()
    actions = iter(decisions if decisions is not None else _fallback(snapshot))
    for section, key, rows in _groups(snapshot):
        visible = []
        for row in rows:
            action = next(actions)
            if action == _CLEAR:
                cleared = {**row, **dict.fromkeys(_LEADS)}
                cleared.pop("creation_month", None)
                visible.append(cleared)
            elif action != _DROP:
                visible.append(row)
            elif section == "project_alerts" and row.get("kind") == "itnc":
                result[section] = {**result[section], "itnc_unavailable": True}
        result[section] = {**result[section], key: visible}
    return result


def _fallback(snapshot: dict) -> str:
    """Return a conservative display if verification is incomplete."""
    return "".join(
        _DROP
        if section in {"reviews", "project_alerts"}
        or key == "featured_schedule"
        or (key == "news" and row.get("source_revision") is not None)
        else _CLEAR
        for section, key, rows in _groups(snapshot)
        for row in rows
    )


def _source(runtime: Path, identity: tuple | None, epoch: tuple) -> str:
    """Bind a projection to the dashboard and visibility generation.

    Returns:
        The cross-pod key without filesystem device numbers.

    Raises:
        ValueError: The selected dashboard or visibility changed.
    """
    if (
        identity is None
        or file_identity(runtime / "data/parsed/dashboard.json") != identity
        or restriction_identity(runtime) != epoch
    ):
        message = "Dashboard visibility changed during preparation."
        raise ValueError(message)
    config = file_identity(runtime / CONFIG_PATH)
    return str((2, identity[1:], epoch, config[1:] if config else None))


def _saved(runtime: Path, source: str, size: int) -> str | None:
    """Return a complete matching decision list or a safe miss."""
    try:
        record = read_json_object(storage_path(runtime, _PATH), _MAX_BYTES)
        decisions = record.get("decisions")
        digest = record.pop("sha256", None)
        if (
            record.get("source") == source
            and isinstance(decisions, str)
            and len(decisions) == size
            and not set(decisions) - {_KEEP, _CLEAR, _DROP}
            and digest == sha256(encode_json(record)).hexdigest()
        ):
            return decisions
    except OSError, ValueError, RecursionError:
        return None
    return None


def prepare(
    runtime: Path,
    snapshot: dict,
    *,
    cycle: dt.datetime,
    expected_epoch: tuple[int, ...],
    dashboard_identity: tuple | None,
) -> dict:
    """Project row decisions in the background page worker.

    Returns:
        The dashboard eligible for prepared HTTP representations.

    Raises:
        ValueError: Dashboard selection changed during verification.
    """
    source = _source(runtime, dashboard_identity, expected_epoch)
    if not expected_epoch:
        return snapshot
    path = storage_path(runtime, _PATH)
    path.parent.mkdir(exist_ok=True)
    with exclusive_file_lock(path.with_suffix(".lock")):
        try:
            decisions = _decisions(runtime, snapshot, cycle)
        except OSError, ValueError, pl.exceptions.PolarsError, SQLAlchemyError:
            _LOGGER.warning(
                "Dashboard evidence unavailable. Withholding excerpts."
            )
            decisions = _fallback(snapshot)
        if source != _source(runtime, dashboard_identity, expected_epoch):
            message = "Dashboard revision archive changed during preparation."
            raise ValueError(message)
        if decisions != _saved(runtime, source, len(decisions)):
            record = {"source": source, "decisions": decisions}
            record["sha256"] = sha256(encode_json(record)).hexdigest()
            atomic_json(path, record, max_bytes=_MAX_BYTES)
    return _mask(snapshot, decisions)


def apply(
    runtime: Path, snapshot: dict, *, dashboard_identity: tuple | None
) -> dict:
    """Select the current dashboard using file-only HTTP reads.

    Returns:
        The saved dashboard with any restricted rows excluded.

    Raises:
        ValueError: The selection changed during validation.
    """
    epoch = restriction_identity(runtime)
    if not epoch:
        return snapshot
    source = _source(runtime, dashboard_identity, epoch)
    size = sum(len(rows) for _, _, rows in _groups(snapshot))
    result = _mask(snapshot, _saved(runtime, source, size))
    if source != _source(runtime, dashboard_identity, epoch):
        message = "Dashboard revision archive changed during validation."
        raise ValueError(message)
    return result
