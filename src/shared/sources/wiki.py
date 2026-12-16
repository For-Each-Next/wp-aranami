"""Read current and historical wiki text and template aliases.

Use fresh replica metadata to reuse verified revision text. Preload
the remaining content with Pywikibot. The runtime supplies the revision
store and wiki authentication.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from time import time_ns
from typing import TYPE_CHECKING

import mwparserfromhell
import pywikibot
from pywikibot import pagegenerators
from pywikibot.exceptions import NoPageError
from sqlalchemy.exc import SQLAlchemyError

from shared.sources.quarry.heads import current_heads
from shared.sources.quarry.revisions import (
    current_page_revisions,
    current_title_revisions,
    page_info,
    source_history,
    source_revision,
    source_revisions_at,
)
from shared.sources.revisions import (
    RevisionContent,
    has_revision_cache,
    mark_revision_hidden,
    read_retained_revision_contents,
    read_revision_contents,
    retain_revision_content,
)
from shared.sources.summaries import fetch_summary
from shared.sources.template_aliases import read_aliases
from shared.support.activity import report_activity

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from pywikibot.site import BaseSite

    from shared.support.activity import SourcePurpose, SourceScope


def read_pages(site: BaseSite, titles: Iterable[str]) -> list[pywikibot.Page]:
    """Preload current text and status for a collection of full titles.

    Args:
        site: Existing authenticated site to read.
        titles: Full page titles to preload.

    Returns:
        Preloaded pages in first-requested title order, including normal
        Pywikibot missing-page objects for titles that do not exist.

    Raises:
        RuntimeError: Preloading omitted a requested page identity.
    """
    pages = [pywikibot.Page(site, title) for title in dict.fromkeys(titles)]
    if not pages:
        return []
    report_activity(
        "mediawiki",
        "page_text",
        wiki=site.dbName(),
        target=", ".join(page.title() for page in pages),
        references=[("page", page.title()) for page in pages],
    )
    loaded = {
        page: page
        for page in pagegenerators.PreloadingGenerator(pages, groupsize=50)
    }
    missing = [page.title() for page in pages if page not in loaded]
    if missing:
        message = f"Page preloading returned no result for: {missing}."
        raise RuntimeError(message)
    return [loaded[page] for page in pages]


def preloaded_revision_id(page: pywikibot.Page) -> int | None:
    """Read the revision associated with a preloaded wiki page.

    Returns:
        A positive revision ID, or none if the page does not exist.
    """
    try:
        revision = page.latest_revision_id
    except AttributeError, pywikibot.exceptions.NoPageError:
        return None
    return revision if type(revision) is int and revision > 0 else None


@dataclass(frozen=True, slots=True)
class SourcePage:
    """Carry current source status and its exact wikitext revision.

    Attributes:
        title: Canonical full title, including its namespace prefix.
        namespace: Numeric MediaWiki namespace.
        redirect: Whether the page is a redirect.
        revision: Readable current revision, or none if unavailable.
    """

    title: str
    namespace: int
    redirect: bool
    revision: RevisionContent | None


def _retained_pages[Key](
    site: BaseSite,
    metadata: Mapping[Key, dict],
) -> dict[Key, SourcePage]:
    """Pair saved revisions with their selected current page status.

    Returns:
        Verified page bodies and hidden outcomes keyed by the request.
    """
    selected = {row["revision_id"]: row for row in metadata.values()}
    contents = (
        read_revision_contents(
            site, selected, metadata=selected, require_availability=True
        )
        if selected and current_heads(site) is not None
        else read_retained_revision_contents(
            site, selected, refresh_mirror=True
        )
    )
    return {
        key: SourcePage(
            row["title"],
            row["namespace"],
            bool(row["redirect"]),
            contents[row["revision_id"]],
        )
        for key, row in metadata.items()
        if row["revision_id"] in contents
    }


def _preloaded_revision(
    site: BaseSite,
    page: pywikibot.Page,
    read_started_ns: int,
) -> RevisionContent | None:
    """Retain readable wikitext paired with its actual API identity.

    Returns:
        Exact current body, or none if it is unavailable.
    """
    identifier = preloaded_revision_id(page)
    if identifier is None:
        return None
    try:
        revision = page.get_revision(identifier)
    except KeyError, NoPageError:
        return None
    if revision.revid != identifier:
        return None
    main = (revision.get("slots") or {}).get("main", {})
    if any(
        value is True or (isinstance(value, str) and not value)
        for layer in (revision, main)
        for value in (layer.get("texthidden"), layer.get("sha1hidden"))
    ):
        mark_revision_hidden(site, identifier)
        return None
    text = revision.text
    if not isinstance(text, str):
        return None
    return retain_revision_content(
        site,
        RevisionContent(
            page.pageid,
            page.title(with_section=False),
            identifier,
            revision.timestamp.replace(tzinfo=dt.UTC),
            revision.sha1,
            text,
            revision.get("parentid"),
            read_started_ns,
        ),
    )


def _preloaded_source(
    site: BaseSite,
    page: pywikibot.Page,
    read_started_ns: int,
) -> SourcePage:
    """Convert a preloaded page to current source data.

    Returns:
        The current status and readable source, if the page exists.
    """
    present = page.exists()
    return SourcePage(
        page.title(with_section=False),
        int(page.namespace()),
        present and page.isRedirectPage(),
        _preloaded_revision(site, page, read_started_ns) if present else None,
    )


def read_current_pages(
    site: BaseSite,
    titles: Iterable[str],
) -> list[SourcePage]:
    """Read current text by title and reuse verified revisions.

    Args:
        site: Existing authenticated site to read.
        titles: Full page titles. Redirects retain their own wikitext.

    Returns:
        One result per distinct input title, in first-requested order.
        Missing and hidden pages have no readable revision.

    Raises:
        OSError: A pinned observation is unreadable.
        SQLAlchemyError: Supplemental metadata failed during a pass.
    """
    requested = list(dict.fromkeys(titles))
    heads = current_heads(site) if requested else None
    try:
        metadata = (
            current_title_revisions(site, requested)
            if requested and (heads is not None or has_revision_cache())
            else {}
        )
    except OSError, SQLAlchemyError:
        if heads is not None:
            raise
        metadata = {}
    found = _retained_pages(site, metadata)
    if heads is not None:
        absent = heads.missing(
            site, (title for title in requested if title not in found)
        )
        found.update({
            title: SourcePage(title, namespace, redirect=False, revision=None)
            for title, namespace in absent.items()
        })
    pending = [title for title in requested if title not in found]
    if pending:
        read_started_ns = time_ns()
        found.update({
            title: _preloaded_source(site, page, read_started_ns)
            for title, page in zip(
                pending,
                read_pages(site, pending),
                strict=True,
            )
        })
    return [found[title] for title in requested]


def _preload_current_ids(
    site: BaseSite,
    identifiers: tuple[int, ...],
    *,
    metadata: Mapping[int, dict],
    purpose: SourcePurpose | None,
    scope: SourceScope | None,
) -> dict[int, SourcePage]:
    """Batch live body reads for unresolved page IDs.

    Returns:
        Loaded results keyed by positive ID. Title reuse cannot
        substitute a different page for the requested ID.
    """
    pages = {
        key: pywikibot.Page(site, metadata[key]["title"])
        for key in identifiers
        if key in metadata
    }
    unidentified = tuple(key for key in identifiers if key not in pages)
    if unidentified:
        selected = set(unidentified)
        pages.update({
            page.pageid: page
            for page in site.load_pages_from_pageids(unidentified)
            if page.pageid in selected
        })
    if not pages:
        return {}
    pending = tuple(pages)
    target = ", ".join(map(str, pending))
    report_activity(
        "mediawiki",
        "page_text",
        wiki=site.dbName(),
        target=target,
        references=[("page_id", identifier) for identifier in pending],
        purpose=purpose,
        scope=scope,
    )
    selected = set(pending)
    read_started_ns = time_ns()
    loaded = {
        page.pageid: _preloaded_source(site, page, read_started_ns)
        for page in pagegenerators.PreloadingGenerator(
            pages.values(),
            groupsize=50,
        )
        if page.pageid in selected
    }
    if selected == loaded.keys():
        report_activity(
            "mediawiki",
            "page_text",
            wiki=site.dbName(),
            target=target,
            kind="source_loaded",
            references=[("page", loaded[key].title) for key in pending],
            purpose=purpose,
            scope=scope,
        )
    return loaded


def read_current_page_ids(
    site: BaseSite,
    page_ids: Iterable[int],
    *,
    purpose: SourcePurpose | None = None,
    scope: SourceScope | None = None,
) -> list[SourcePage]:
    """Read current text by page ID and reuse verified revisions.

    Args:
        site: Existing authenticated site to read.
        page_ids: Numeric page identifiers to read.
        purpose: Verified selection reason for the source observation.
        scope: Public selection counts supplied by the caller.

    Returns:
        Readable pages in first-requested ID order. Deleted and hidden
        pages are omitted.

    Raises:
        OSError: A pinned observation is unreadable.
        SQLAlchemyError: Supplemental metadata failed during a pass.
    """
    identifiers = tuple(dict.fromkeys(page_ids))
    if not identifiers:
        return []
    try:
        metadata = current_page_revisions(site, identifiers)
    except OSError, SQLAlchemyError:
        if current_heads(site) is not None:
            raise
        metadata = {}
    found = _retained_pages(site, metadata)
    pending = tuple(key for key in identifiers if key not in found)
    found.update(
        _preload_current_ids(
            site,
            pending,
            metadata=metadata,
            purpose=purpose,
            scope=scope,
        ),
    )
    return [
        found[key]
        for key in identifiers
        if key in found and found[key].revision is not None
    ]


def edited_by_between(
    site: BaseSite,
    title: str,
    *,
    user: str,
    since: dt.datetime,
    until: dt.datetime,
) -> bool:
    """Check live page history for an author's edit within a UTC window.

    Read metadata from the live wiki so replica lag cannot cause a
    duplicate refresh. Search the whole window even when another author
    made a newer revision. Revision content is not requested.

    Args:
        site: Existing authenticated site to read.
        title: Full page title whose history is checked.
        user: Exact registered username to match.
        since: Inclusive beginning of the timezone-aware search window.
        until: Inclusive end of the timezone-aware search window.

    Returns:
        Whether the requested author made a revision within the window.

    Raises:
        ValueError: A bound has no timezone or the window is reversed.
    """
    if since.utcoffset() is None or until.utcoffset() is None:
        message = "Revision-history windows require timezone-aware bounds."
        raise ValueError(message)
    since = since.astimezone(dt.UTC)
    until = until.astimezone(dt.UTC)
    if since > until:
        message = "Revision-history windows must not be reversed."
        raise ValueError(message)
    page = pywikibot.Page(site, title)
    report_activity(
        "mediawiki",
        "page_history",
        wiki=site.dbName(),
        target=title,
        references=(("page", title),),
    )
    for revision in page.revisions(
        content=False,
        starttime=pywikibot.Timestamp.set_timestamp(
            until.replace(tzinfo=None),
        ),
        endtime=pywikibot.Timestamp.set_timestamp(since.replace(tzinfo=None)),
    ):
        observed = revision.timestamp
        if observed.utcoffset() is None:
            observed = observed.replace(tzinfo=dt.UTC)
        if revision.user == user and since <= observed <= until:
            return True
    return False


def template_aliases(site: BaseSite, title: str) -> tuple[str, ...]:
    """Reuse template alias metadata and local script variants.

    Args:
        site: Site that owns the template.
        title: Template title, optionally including its namespace.

    Returns:
        Unique full titles from the pinned project observation,
        including local redirects and script variants.
    """
    return read_aliases(site, title)


def _revision_timestamp(value: dt.datetime) -> pywikibot.Timestamp:
    """Convert an aware boundary to Pywikibot's naive UTC timestamp.

    Args:
        value: A timezone-aware instant for revision selection.

    Returns:
        UTC timestamp comparable with revision timestamps from the API.
    """
    return pywikibot.Timestamp.fromISOformat(
        value.astimezone(dt.UTC).isoformat(),
    )


@dataclass(frozen=True, slots=True)
class _ApiText:
    """Bind Pywikibot text to the available revision evidence."""

    text: str
    revision_id: int
    page_id: int | None
    timestamp: dt.datetime | None


def _api_text(
    page: pywikibot.Page,
    text: str,
    identifier: int,
    revision: pywikibot.page.Revision | None,
) -> _ApiText:
    """Match the edit time to the API revision without a new query.

    Returns:
        The selected text with the edit time when verified.
    """
    stamp = getattr(revision, "timestamp", None)
    if (
        not isinstance(stamp, dt.datetime)
        or getattr(revision, "revid", None) != identifier
        or getattr(revision, "text", None) != text
    ):
        stamp = None
    elif stamp.utcoffset() is None:
        stamp = stamp.replace(tzinfo=dt.UTC)
    else:
        stamp = stamp.astimezone(dt.UTC)
    page_id = getattr(page, "pageid", None)
    return _ApiText(
        text,
        identifier,
        page_id if type(page_id) is int and page_id > 0 else None,
        stamp,
    )


class WikiReader:
    """Read current and historical texts with source revision links."""

    def __init__(self, site: pywikibot.site.BaseSite) -> None:
        """Use a supplied site for read-only requests.

        Args:
            site: Chinese Wikipedia with existing runtime configuration.
        """
        self.site = site
        self.now = dt.datetime.now(dt.UTC)
        self.should_yield: Callable[[], bool] = lambda: False
        self.sources: dict[str, dict[str, str]] = {}
        self.source_page_ids: dict[str, int | None] = {}
        self.source_timestamps: dict[str, dt.datetime | None] = {}
        self.source_redirects: set[str] = set()
        self._texts: dict[
            tuple[str, dt.datetime | None], _ApiText | RevisionContent
        ] = {}
        self._resolved: dict[str, str] = {}
        self._resolved_page_ids: dict[str, int | None] = {}
        self._unavailable: set[tuple[str, dt.datetime | None]] = set()
        self._redirects: set[str] = set()
        self._observed: dict[str, int] = {}

    def _remember(
        self, title: str, content: _ApiText | RevisionContent
    ) -> str:
        """Restore the source evidence belonging to the selected body.

        Returns:
            Wikitext from that revision.
        """
        revision = content.revision_id
        self._observed[title] = revision
        self.source_page_ids[title] = content.page_id
        self.source_timestamps[title] = content.timestamp
        self.sources[title] = {
            "label": title,
            "url": f"https://zh.wikipedia.org/w/index.php?oldid={revision}",
        }
        return content.text

    def revision_id(self, title: str) -> int | None:
        """Return the most recently read revision for a source title."""
        return self._observed.get(title)

    def prime(self, titles: Iterable[str]) -> None:
        """Batch missing bodies for current monitored sources."""
        if not has_revision_cache():
            return
        keys = {
            (title, None)
            for title in titles
            if (title, None) not in self._texts
            and (title, None) not in self._unavailable
            and title not in self._redirects
        }
        if keys:
            metadata = current_title_revisions(
                self.site, sorted(title for title, _ in keys)
            )
            self._prime({key: metadata.get(key[0]) for key in keys})

    def prime_history(
        self, windows: Iterable[tuple[str, dt.datetime]]
    ) -> None:
        """Batch historical selections ahead of individual reads."""
        if not has_revision_cache():
            return
        keys = {
            (title, min(before.astimezone(dt.UTC), self.now))
            for title, before in windows
        }
        pending = sorted(keys.difference(self._texts, self._unavailable))
        if pending:
            metadata = source_revisions_at(self.site, pending)
            self._prime({key: metadata.get(key) for key in pending})

    def _prime(
        self,
        records: Mapping[tuple[str, dt.datetime | None], dict | None],
    ) -> None:
        """Bind exact sources to the requested observations."""
        metadata = {
            row["revision_id"]: row
            for row in records.values()
            if row is not None
        }
        contents = (
            read_revision_contents(
                self.site,
                metadata,
                require_availability=True,
                metadata=metadata,
            )
            if metadata
            else {}
        )
        for key, row in records.items():
            content = contents.get(row["revision_id"]) if row else None
            if (
                row is None
                or content is None
                or content.page_id != row["page_id"]
                or content.revision_id != row["revision_id"]
            ):
                self._unavailable.add(key)
            elif key[1] is None and row.get("redirect"):
                self._redirects.add(key[0])
            else:
                self._texts[key] = content

    @staticmethod
    def summary(
        title: str, variant: str, page_id: int, revision_id: int
    ) -> str | None:
        """Read the plain-text first paragraph used by page previews.

        Args:
            title: Canonical Chinese Wikipedia article title.
            variant: Original or script-specific Chinese text.
            page_id: Selected subject page.
            revision_id: Exact visible article revision.

        Returns:
            Introductory text, or none for a confirmed absent extract.
        """
        return fetch_summary(
            title, variant=variant, page_id=page_id, revision_id=revision_id
        )

    def resolve(self, title: str) -> str:
        """Resolve a title using wiki normalization and redirects.

        Args:
            title: Article title from a source record.

        Returns:
            Canonical current title, following redirect chains.

        Circular redirects and incomplete API results are rejected.
        """
        self.resolve_many([title])
        return self._resolved[title]

    def resolve_page_id(self, title: str) -> int | None:
        """Return a subject's final page ID from title resolution.

        Args:
            title: Article title or alias from a source record.

        Returns:
            The canonical target's positive ID, or none when the API
            explicitly reports a missing or invalid page. Primed titles
            reuse their existing response without another request.

        Raises:
            ValueError: A present page ID is absent or malformed, the
                target is omitted, or a redirect cycle is detected.
        """
        self.resolve_many([title])
        if title not in self._resolved_page_ids:
            message = "The title-resolution query has no valid target page ID."
            raise ValueError(message)
        return self._resolved_page_ids[title]

    def resolve_many(self, titles: Iterable[str]) -> None:
        """Prime canonical titles in read-only batches of at most fifty.

        Pywikibot has no high-level operation returning conversion,
        redirect edges, and missing target page IDs in one batch. Keep
        this narrow query adapter at the source boundary.

        Args:
            titles: Subjects needing canonical-title resolution.
        """
        pending = [
            title
            for title in dict.fromkeys(titles)
            if title not in self._resolved
        ]
        if not pending:
            return
        if has_revision_cache():
            for row in page_info(self.site, pending):
                if not row.get("missing") and not row.get("redirect"):
                    title = row["title"]
                    self._resolved[title] = pywikibot.Page(
                        self.site,
                        title,
                    ).title()
                    self._resolved_page_ids[title] = row["pageid"]
            pending = [
                title for title in pending if title not in self._resolved
            ]
        for offset in range(0, len(pending), 50):
            batch = pending[offset : offset + 50]
            result = self.site.simple_request(
                action="query",
                prop="info",
                titles=batch,
                redirects=True,
                converttitles=True,
                formatversion=2,
            ).submit()
            self._remember_resolutions(batch, result)

    def _remember_resolutions(
        self,
        titles: list[str],
        result: dict[str, object],
    ) -> None:
        """Cache canonical titles and known target page identities.

        Args:
            titles: Requested titles represented in this response.
            result: Decoded MediaWiki query response.

        Raises:
            ValueError: Incomplete results or circular redirects.
        """
        query = result.get("query")
        if "error" in result or not isinstance(query, dict):
            message = "The title-resolution query returned no valid result."
            raise ValueError(message)
        links = self._resolution_links(query)
        redirects = {row["from"]: row for row in query.get("redirects", [])}
        pages = query.get("pages")
        if not isinstance(pages, list) or not all(
            isinstance(page, dict) and isinstance(page.get("title"), str)
            for page in pages
        ):
            message = "The title-resolution pages are malformed."
            raise ValueError(message)
        known = {page["title"]: page for page in pages}
        resolved = {}
        page_ids = {}
        redirect_aliases = set()
        for title in titles:
            current = title
            seen = {}
            while current in links:
                if current in seen:
                    message = f"Circular redirect while resolving {title}."
                    raise ValueError(message)
                seen[current] = links[current]
                current = links[current]
            if current not in known:
                message = "The title-resolution query omitted a target."
                raise ValueError(message)
            aliases = [title, current, *seen]
            resolved.update(dict.fromkeys(aliases, current))
            page = known[current]
            identifier = page.get("pageid")
            if page.get("missing") is True or page.get("invalid") is True:
                page_ids.update(dict.fromkeys(aliases))
            elif type(identifier) is int and identifier > 0:
                page_ids.update(dict.fromkeys(aliases, identifier))
                if not page.get("redirect"):
                    redirect_aliases.update(
                        self._redirect_aliases(seen, redirects)
                    )
        self._resolved.update(resolved)
        self._resolved_page_ids.update(page_ids)
        self.source_redirects.difference_update(resolved)
        self.source_redirects.update(redirect_aliases)

    @staticmethod
    def _redirect_aliases(
        path: dict[str, str], redirects: dict[str, dict]
    ) -> Iterable[str]:
        """Inspect each cached alias's path back from a known page.

        Yields:
            Aliases crossing a redirect without dropping a fragment.
        """
        redirected = False
        for title, target in reversed(path.items()):
            if "#" in title or "#" in target:
                break
            if title in redirects:
                if "tofragment" in redirects[title]:
                    break
                redirected = True
            if redirected:
                yield title

    @staticmethod
    def _resolution_links(query: dict[str, object]) -> dict[str, str]:
        """Combine validated normalization and redirect mappings.

        Args:
            query: The title query's response data.

        Returns:
            Directed title mappings, including intermediate redirects.

        Raises:
            TypeError: Mapping records have unexpected shapes or values.
        """
        links = {}
        for name in ("normalized", "converted", "redirects"):
            rows = query.get(name, [])
            if not isinstance(rows, list):
                message = "The title-resolution mappings are malformed."
                raise TypeError(message)
            for row in rows:
                if not isinstance(row, dict) or not all(
                    isinstance(row.get(key), str) for key in ("from", "to")
                ):
                    message = "A title-resolution mapping is malformed."
                    raise TypeError(message)
                if name == "redirects" or row["from"] != row["to"]:
                    links[row["from"]] = row["to"]
        return links

    def __call__(self, title: str) -> str:
        """Read current source text once during this refresh.

        Args:
            title: Source page to read.

        Returns:
            Wikitext from its current revision.

        Raises:
            NoPageError: The selected source has no available text.
            IsRedirectPageError: The current source is a redirect.
        """
        key = (title, None)
        if key in self._unavailable:
            raise NoPageError(pywikibot.Page(self.site, title))
        if title in self._redirects:
            raise pywikibot.exceptions.IsRedirectPageError(
                pywikibot.Page(self.site, title)
            )
        if key not in self._texts and has_revision_cache():
            self._replica_text(title, None)
        if key not in self._texts:
            report_activity(
                "mediawiki",
                "page_text",
                wiki=self.site.dbName(),
                target=title,
                references=(("page", title),),
            )
            page = pywikibot.Page(self.site, title)
            text = page.get()
            self._texts[key] = _api_text(
                page,
                text,
                page.latest_revision_id,
                getattr(page, "latest_revision", None),
            )
        return self._remember(title, self._texts[key])

    def _replica_text(self, title: str, cutoff: dt.datetime | None) -> None:
        """Select source metadata with SQL and reuse immutable text.

        Raises:
            NoPageError: The selected source is missing or inaccessible.
            IsRedirectPageError: A current source redirects elsewhere.
        """
        metadata = source_revision(
            self.site,
            title,
            at=(cutoff - dt.timedelta(microseconds=1)).replace(microsecond=0)
            if cutoff
            else None,
        )
        page = pywikibot.Page(self.site, title)
        if metadata is None:
            raise pywikibot.exceptions.NoPageError(page)
        revision = metadata["revision_id"]
        content = read_revision_contents(
            self.site,
            [revision],
            metadata={revision: metadata},
            require_availability=True,
        )[revision]
        if (
            content is None
            or content.page_id != metadata["page_id"]
            or content.revision_id != revision
        ):
            raise pywikibot.exceptions.NoPageError(page)
        if cutoff is None and self.redirect_target(content.text) is not None:
            raise pywikibot.exceptions.IsRedirectPageError(page)
        self._texts[title, cutoff] = content

    def at(self, title: str, before: dt.datetime) -> str:
        """Read the source revision before an exclusive boundary.

        Args:
            title: Source page to read.
            before: Exclusive UTC boundary, clamped to refresh time.

        Returns:
            Source text actually present at the selected time.

        Raises:
            NoPageError: No readable revision predates the boundary.
        """
        cutoff = min(before.astimezone(dt.UTC), self.now)
        key = (title, cutoff)
        if key in self._unavailable:
            raise NoPageError(pywikibot.Page(self.site, title))
        if key not in self._texts and has_revision_cache():
            self._replica_text(title, cutoff)
        if key not in self._texts:
            report_activity(
                "mediawiki",
                "page_history",
                wiki=self.site.dbName(),
                target=title,
                references=(("page", title),),
                date=cutoff.date(),
            )
            page = pywikibot.Page(self.site, title)
            revision = next(
                iter(
                    page.revisions(
                        starttime=_revision_timestamp(
                            (cutoff - dt.timedelta(microseconds=1)).replace(
                                microsecond=0
                            ),
                        ),
                        total=1,
                        content=True,
                    ),
                ),
                None,
            )
            if revision is None:
                raise pywikibot.exceptions.NoPageError(page)
            text = revision.text
            if text is None:
                raise pywikibot.exceptions.NoPageError(page)
            self._texts[key] = _api_text(page, text, revision.revid, revision)
        return self._remember(title, self._texts[key])

    def redirect_target(self, text: str) -> str | None:
        """Read a local redirect target from supplied historical text.

        Args:
            text: Exact source revision, never fetched again here.

        Returns:
            Canonical local target title, or none for ordinary content.

        Raises:
            ValueError: The redirect points to another wiki.
        """
        code = mwparserfromhell.parse(text)
        for comment in code.filter_comments():
            code.remove(comment)
        match = self.site.redirect_regex.match(str(code))
        if match is None:
            return None
        target = pywikibot.Page(self.site, match[1])
        if target.site != self.site:
            message = "Historical source redirects must stay on this wiki."
            raise ValueError(message)
        return target.title(with_section=False)

    def history(
        self,
        title: str,
        start: dt.date,
        end: dt.date,
    ) -> list[dict[str, object]]:
        """Read display revisions including the carried-in state.

        Args:
            title: Live main-page template to inspect.
            start: Inclusive UTC date.
            end: Exclusive UTC date, clamped to this refresh time.

        Returns:
            Revision text and aware timestamps, oldest first, including
            the latest revision strictly before the selected interval.

        Raises:
            ValueError: A source revision has hidden or missing content.
        """
        begin = dt.datetime.combine(start, dt.time.min, tzinfo=dt.UTC)
        stop = min(
            dt.datetime.combine(end, dt.time.min, tzinfo=dt.UTC),
            self.now,
        )
        if has_revision_cache():
            return self._replica_history(title, begin, stop)
        page = pywikibot.Page(self.site, title)
        report_activity(
            "mediawiki",
            "page_history",
            wiki=self.site.dbName(),
            target=title,
            references=(("page", title),),
            date=start,
        )
        previous = list(
            page.revisions(
                starttime=_revision_timestamp(begin - dt.timedelta(seconds=1)),
                total=1,
                content=True,
            ),
        )
        revisions = page.revisions(
            starttime=_revision_timestamp(begin),
            endtime=_revision_timestamp(stop - dt.timedelta(seconds=1)),
            reverse=True,
            content=True,
        )
        rows = []
        for revision in (*previous, *revisions):
            if revision.text is None:
                message = f"A display revision is unavailable for {title}."
                raise ValueError(message)
            content = _api_text(page, revision.text, revision.revid, revision)
            if content.timestamp is None:
                message = f"A display revision has no timestamp for {title}."
                raise ValueError(message)
            rows.append({
                "text": revision.text,
                "timestamp": content.timestamp,
                "revision": revision.revid,
            })
            self._remember(title, content)
        return rows

    def _replica_history(
        self,
        title: str,
        begin: dt.datetime,
        stop: dt.datetime,
    ) -> list[dict[str, object]]:
        """Select display revisions with SQL and reuse shared text.

        Returns:
            Exact source rows in chronological order.

        Raises:
            ValueError: A selected revision is missing or mismatched.
        """
        metadata = source_history(self.site, title, begin, stop)
        contents = read_revision_contents(
            self.site,
            [row["revision_id"] for row in metadata],
            metadata={row["revision_id"]: row for row in metadata},
            require_availability=True,
        )
        rows = []
        for row in metadata:
            content = contents.get(row["revision_id"])
            if (
                row is None
                or content is None
                or content.page_id != row["page_id"]
                or content.revision_id != row["revision_id"]
            ):
                message = f"A display revision is unavailable for {title}."
                raise ValueError(message)
            rows.append({
                "text": content.text,
                "timestamp": content.timestamp,
                "revision": content.revision_id,
            })
            self._remember(title, content)
        return rows
