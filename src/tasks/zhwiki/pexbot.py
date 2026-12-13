"""Select Chinese Wikipedia PexBot reports and decode progress events.

This service performs no refresh requests. Those requests cause external
wiki edits and belong exclusively to the publication job.
"""

from __future__ import annotations

import datetime as dt
import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import polars as pl
import pywikibot

from data.pexbot import PexBotReport
from data.reports import ReportResult, ReportStore
from shared.sources.cycle import selected_base
from shared.sources.quarry.projects import category_members
from shared.sources.wiki import edited_by_between
from shared.support.cache import cache_key
from shared.support.files import sync_directory

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from datetime import datetime

    from pywikibot.site import BaseSite

_CATEGORY = "Category:PexBot数据库报告订阅"


def action_store(*, dry: bool = False) -> ReportStore:
    """Select durable action receipts or isolated previews.

    Args:
        dry: Keep preview records separate from live action records.

    Returns:
        A store below runtime state or the isolated preview cache.
    """
    root = Path.cwd() / ("dry-run/cache/pexbot" if dry else "state/pexbot")
    return ReportStore(root, dry=dry, keep_previous=False)


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """Describe one PexBot progress message.

    Attributes:
        code: Server-defined event code.
        args: Positional details included by the server.
    """

    code: str
    args: tuple[object, ...] = ()

    @property
    def failed(self) -> bool:
        """Whether the server reports an error or failed operation."""
        code = self.code.casefold()
        return "error" in code or "fail" in code

    @property
    def complete(self) -> bool:
        """Whether the server confirmed the end of delegated work."""
        return self.code == "end"


def _delegated(store: ReportStore, key: str, incoming: ReportResult) -> bool:
    """Check the latest successful delegation while holding its lock.

    Migrate a verified action on first access. The lock is shared
    between these paths and the move stays on the same filesystem.

    Returns:
        Whether this or a newer UTC day was already delegated.
    """
    previous = store.read(key, locked=True)
    if previous is None:
        source = ReportStore(Path.cwd() / "cache/pexbot", keep_previous=False)
        previous = source.read(key, locked=True)
        if previous is not None:
            destination = store.data_path(key, writing=True)
            destination.parent.mkdir(parents=True, exist_ok=True)
            original = source.data_path(key)
            original.rename(destination)
            sync_directory(original.parent)
            sync_directory(destination.parent)
    if (
        previous is None
        or previous.manifest["publication"]["state"] != "delegated"
    ):
        return False
    last = dt.datetime.fromisoformat(
        previous.tables["actions"].item(0, "checked_at")
    )
    now = dt.datetime.fromisoformat(
        incoming.tables["actions"].item(0, "checked_at")
    )
    return last.astimezone(dt.UTC).date() >= now.astimezone(dt.UTC).date()


@contextmanager
def store_action(  # ruff: ignore[too-many-arguments]
    result: ReportResult,
    site: BaseSite,
    title: str,
    *,
    run_id: str,
    started_at: datetime,
    dry: bool,
    attempt: bool,
) -> Iterator[Literal["delegate", "unchanged", "deferred"]]:
    """Retain delegated metadata and lock its publication transaction.

    Store complete action facts before allowing intentional publication.
    A superseded generation, preview, or skip never permits a request.
    Publication errors preserve unconfirmed results and propagate.

    Args:
        result: Complete prepared action metadata to retain.
        site: Destination wiki identity.
        title: Caller-selected subscribed report.
        run_id: Unique runtime execution identity.
        started_at: Original execution start for generation ordering.
        dry: Isolate storage and suppress delegated publication.
        attempt: Request authorization for intentional live publication.

    Yields:
        Permission to delegate, or the verified reason to skip.
        The runtime retains its result lock until the caller finishes.
    """
    key = cache_key("pexbot", site.dbName(), title)
    store = action_store(dry=dry)
    with store.locked(key):
        if not dry and _delegated(store, key, result):
            yield "unchanged"
            return
        bundle = store.write(
            key,
            result,
            "",
            run_id=run_id,
            started_at=started_at,
            target={"site": site.dbName(), "title": title},
            locked=True,
        )
        if not bundle.selected or dry:
            yield "deferred"
            return
        if not attempt:
            store.set_publication(
                bundle,
                "skipped",
                confirmed_edits=None,
                locked=True,
            )
            yield "unchanged"
            return
        store.set_publication(
            bundle,
            "unconfirmed",
            confirmed_edits=None,
            locked=True,
        )
        try:
            yield "delegate"
        except Exception as error:
            store.set_publication(
                bundle,
                "unconfirmed",
                error=f"{type(error).__name__}: {error}",
                confirmed_edits=None,
                locked=True,
            )
            raise
        store.set_publication(
            bundle,
            "delegated",
            confirmed_edits=None,
            locked=True,
        )


def prepare_report(
    site: BaseSite,
    title: str,
    checked_at: datetime,
) -> PexBotReport:
    """Read the preceding 24 hours of PexBot publication history.

    Args:
        site: Chinese Wikipedia site whose revisions supply evidence.
        title: Report selected from the allowed subscriptions.
        checked_at: Timezone-aware instant at this report's check.

    Returns:
        Reusable history evidence for skipping or proposing publication.
    """
    require_zhwiki(site)
    base = selected_base(site.dbName())
    return PexBotReport(
        title,
        checked_at,
        edited_by_between(
            site,
            title,
            user="PexBot",
            since=checked_at - dt.timedelta(hours=24),
            until=checked_at,
        ),
        observed_at=base.observed_at if base is not None else None,
    )


def require_zhwiki(site: BaseSite) -> None:
    """Reject other sites before querying or refreshing PexBot reports.

    Args:
        site: Site supplied by the caller's job context.

    Raises:
        ValueError: The site does not identify Chinese Wikipedia.
    """
    if site.dbName() != "zhwiki":
        message = "PexBot database reports are available only on zhwiki."
        raise ValueError(message)


def _normalize_prefixes(site: BaseSite, prefixes: Sequence[str]) -> list[str]:
    """Normalize configured scopes using the site's title semantics.

    Args:
        site: Validated Chinese Wikipedia site.
        prefixes: Page roots; a final slash excludes the root itself.

    Returns:
        Unique normalized scope roots, preserving descendant-only flags.

    Raises:
        TypeError: Prefixes are a bare string.
        ValueError: A prefix is empty, external, or names a section.
    """
    if isinstance(prefixes, str):
        message = "PexBot prefixes must be a sequence of page titles."
        raise TypeError(message)
    normalized: list[str] = []
    for prefix in prefixes:
        value = prefix.strip()
        descendants_only = value.endswith("/")
        root = value[:-1] if descendants_only else value
        if not root:
            message = "PexBot report prefixes must not be empty."
            raise ValueError(message)
        page = pywikibot.Page(site, root)
        if page.site != site or page.section() is not None:
            message = "PexBot prefixes must identify whole zhwiki pages."
            raise ValueError(message)
        title = page.title()
        normalized.append(f"{title}/" if descendants_only else title)
    return list(dict.fromkeys(normalized))


def subscribed_titles(site: BaseSite, prefixes: Sequence[str]) -> list[str]:
    """Read subscribed reports within explicitly configured page scopes.

    Args:
        site: Chinese Wikipedia site whose replica supplies membership.
        prefixes: Allowed roots, including exact pages and descendants.
            A trailing slash matches descendants only. An empty list
            disables selection and performs no replica query.

    Returns:
        Sorted unique titles matching page or subpage boundaries.
    """
    require_zhwiki(site)
    normalized = _normalize_prefixes(site, prefixes)
    if not normalized:
        return []
    members = category_members(site, _CATEGORY)
    titles = (
        pywikibot.Page(site, title, namespace).title()
        for namespace, title in members.select(
            "page_namespace",
            "page_title",
        ).iter_rows()
    )
    selected = [
        pl.col("title").str.starts_with(prefix)
        if prefix.endswith("/")
        else (
            (pl.col("title") == prefix)
            | pl.col("title").str.starts_with(f"{prefix}/")
        )
        for prefix in normalized
    ]
    return (
        pl
        .DataFrame({
            "title": pl.Series(titles, dtype=pl.String),
        })
        .filter(pl.any_horizontal(selected))
        .unique()
        .sort("title")["title"]
        .to_list()
    )


def parse_event(line: str) -> StreamEvent | None:
    """Decode one UTF-8 SSE data line from PexBot.

    Args:
        line: Decoded line from the response stream.

    Returns:
        A supported progress message, or ``None`` for a non-data line.

    Raises:
        TypeError: A data payload is not an event object.
    """
    if not line.startswith("data:") or not line[5:].strip():
        return None
    payload = json.loads(line[5:].strip())
    if not isinstance(payload, dict) or not isinstance(
        payload.get("code"),
        str,
    ):
        msg = "PexBot returned an invalid progress event."
        raise TypeError(msg)
    args = payload.get("args", [])
    return StreamEvent(
        payload["code"],
        tuple(args) if isinstance(args, list) else (args,),
    )
