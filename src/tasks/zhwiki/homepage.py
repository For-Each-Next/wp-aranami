"""Find primary articles displayed on Chinese Wikipedia's homepage.

The collectors read the actual display sources and return primary
article subjects, excluding incidental links in their descriptions.
Dates identify the UTC display day rather than a nomination, news event,
historical anniversary year, or unrelated article edit date. Daily
archives identify featured, good, and anniversary displays; complete
template histories identify DYK and news appearance intervals.
Newsletter previews use featured, good and anniversary schedules and
estimates based on the source order and cadence of the closed DYK queue.

Display contracts were checked on 18 October 2026 against
Template:Feature (61219352), Template:Good (71637889),
Template:Dyk (95136566), Template:Dyk/auto (78638565),
Template:Itn (95093293), Template:Otd
(26632828), and Template:Otd/format (71864171). Each number identifies
the source at https://zh.wikipedia.org/w/index.php?oldid=REVISION.
The July 21 history boundary was checked against Dyk (93569126),
Itn (93556728), Itn/Ongoing (93065907), and Itn/Recentdeaths (93567427).
Itn revision 95807907 verifies the dated headline boundaries and shows
why each item needs its own markup parse when an earlier link is broken.
The blank future slot Wikipedia:典范条目/2026年12月2日 was checked at
revision 94201228 on 2 November 2026; it contains no assigned subject.
"""

# Public APIs document ValueErrors propagated by their source parsers.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import operator
import re
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from mwparserfromhell.nodes import Comment, Tag, Template, Text, Wikilink
from pywikibot.exceptions import NoPageError

from data.articles.homepage_data import NEWS_SOURCES, RECENT_DEATHS
from data.homepage_metadata import HomepageSubjects
from shared.sources.wiki import WikiReader
from shared.support.wikitext import COMMENT_RE, REF_RE, SELF_CLOSING_REF_RE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

    from mwparserfromhell.nodes import Node
    from mwparserfromhell.wikicode import Wikicode

    type HistoryReader = Callable[
        [str, dt.date, dt.date],
        list[dict[str, str | int | dt.datetime]],
    ]
    type SnapshotReader = Callable[[str, dt.datetime], str]
    type BatchResolver = Callable[[Iterable[str]], None]
    type PageIdResolver = Callable[[str], int | None]
    type SubjectWriter = Callable[[pl.DataFrame], None]

_FEATURED_ROOT = "Wikipedia:典范条目/"
_GOOD_ROOT = "Wikipedia:优良条目/"
_HISTORY_ROOT = "Wikipedia:历史上的今天/"
_DYK_CANDIDATES = "Wikipedia:新条目推荐/候选"
_DYK_INTERVALS = ((20, 2), (15, 0), (10, 3), (5, 4))
_CADENCE_PHASE_TOLERANCE_HOURS = 0.1
_FEATURED_TYPES = {
    "Wikipedia:典范条目/": "fa",
    "Wikipedia:特色列表/": "fl",
}
_SCHEDULE_ROOTS = {
    _FEATURED_ROOT: _FEATURED_TYPES,
    _GOOD_ROOT: {_GOOD_ROOT: "ga"},
}
_BOLD = {"b", "strong"}
_INLINE = {"i", "em", "span", "small", "big", "bdi", "bdo", "abbr"}
_DISPLAY_TAGS = (
    _INLINE | _BOLD | {"div", "p", "ul", "ol", "li", "dl", "dt", "dd"}
)
_HEADLINE_BOUNDARY = re.compile(
    r"^[ \t]*(?=\{\{\s*(?:template\s*:\s*)?\*mp\s*(?:\||\}\}))",
    re.IGNORECASE | re.MULTILINE,
)


_SUBJECTS: ContextVar[HomepageSubjects | None] = ContextVar(
    "homepage_subjects",
    default=None,
)


@contextmanager
def saved_subjects(path: Path | None) -> Iterator[None]:
    """Share exact subject extractions across website calculations.

    Yields:
        A writer scope that commits after all reports succeed.
    """
    store = HomepageSubjects(path) if path is not None else None
    token = _SUBJECTS.set(store)
    try:
        yield
        if store is not None:
            store.commit()
    finally:
        _SUBJECTS.reset(token)


def parsed_titles(
    title: str,
    revision: int | None,
    text: str,
    parse: Callable[[str], list[str]],
) -> list[str]:
    """Reuse raw titles while resolving mutable redirects separately.

    Returns:
        Ordered article links as written in the selected revision.
    """
    store = _SUBJECTS.get()
    if store is not None and type(revision) is int and revision > 0:
        return store.titles(title, revision, text, parse)
    return parse(text)


def _revision(read: Callable[[str], str], title: str) -> int | None:
    """Return the verified head when the source retains provenance."""
    return read.revision_id(title) if isinstance(read, WikiReader) else None


def _date_label(day: dt.date) -> str:
    return f"{day.year}年{day.month}月{day.day}日"


def _days(start: dt.date, end: dt.date) -> Iterable[dt.date]:
    """Yield display days used to select independently archived sources.

    Args:
        start: Inclusive UTC display day.
        end: Exclusive UTC display day.

    Yields:
        Each UTC date in the half-open interval.

    Raises:
        ValueError: The interval is empty or reversed.
    """
    if end <= start:
        message = "Homepage collection requires a nonempty UTC date interval."
        raise ValueError(message)
    for offset in range((end - start).days):
        yield start + dt.timedelta(days=offset)


def _title(value: str) -> str:
    """Extract a wikitext link target before canonical resolution.

    Returns:
        Link target without display syntax or an incidental section.
    """
    return value.strip().lstrip(":").partition("#")[0].replace("_", " ")


def _display_nodes(code: Wikicode) -> Iterator[Node]:
    """Skip comments and whitespace around visible markup.

    Yields:
        Nodes that can affect subject selection.
    """
    yield from (
        node
        for node in code.nodes
        if not (
            isinstance(node, Comment)
            or (isinstance(node, Text) and not str(node).strip())
        )
    )


def _bold_label(code: Wikicode) -> bool:
    """Recognize a link label whose visible content is wholly bold.

    Returns:
        Whether the label consists of bold formatting, possibly wrapped
        in other inline formatting.
    """
    nodes = list(_display_nodes(code))
    return bool(nodes) and all(
        isinstance(node, Tag)
        and (
            (str(node.tag).casefold() in _BOLD and str(node.contents).strip())
            or (
                str(node.tag).casefold() in _INLINE
                and _bold_label(node.contents)
            )
        )
        for node in nodes
    )


def _bold_titles(code: Wikicode, *, bold: bool = False) -> list[str]:
    """Extract displayed links marked as primary subjects by bold text.

    Traverse visual formatting only. A caption, reference or template
    argument cannot supply a subject through its nested link markup.

    Returns:
        Titles bolded around the link or across its entire label.
    """
    titles = []
    for node in code.nodes:
        if isinstance(node, Wikilink):
            if bold or (node.text is not None and _bold_label(node.text)):
                titles.append(str(node.title))
        elif isinstance(node, Tag):
            tag = str(node.tag).casefold()
            if tag in _DISPLAY_TAGS:
                titles.extend(
                    _bold_titles(node.contents, bold=bold or tag in _BOLD),
                )
    return titles


def _items(
    titles: Iterable[str],
    day: dt.date,
    resolve: Callable[[str], str] | None,
    *,
    url: Callable[[str], str],
    kind: str | None = None,
) -> list[dict[str, str]]:
    """Resolve primary subjects and construct presentation records.

    Args:
        titles: Primary article subjects extracted from display sources.
        day: UTC display date.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        kind: Optional featured-content class.

    Returns:
        Subjects with presentation URLs and display dates.
    """
    result = []
    for value in titles:
        candidate = _title(value)
        resolved = _title(resolve(candidate) if resolve else candidate)
        item = {
            "title": resolved,
            "url": url(resolved),
            "date": day.isoformat(),
        }
        if kind:
            item["kind"] = kind
        result.append(item)
    return result


def _prime_subjects(
    titles: Iterable[str],
    resolve_many: BatchResolver | None,
) -> None:
    """Prime unique subjects before per-title lookups.

    Args:
        titles: Primary subjects from the sources in this collection.
        resolve_many: Optional batch primer for the canonical resolver.
    """
    if resolve_many is not None:
        candidates = list(dict.fromkeys(_title(title) for title in titles))
        if candidates:
            resolve_many(candidates)


def _finish(
    records: list[dict[str, str]],
    members: set[str] | None,
    *,
    separate_kinds: bool = False,
) -> list[dict[str, str]]:
    """Filter and deduplicate article appearances with explicit columns.

    Args:
        records: Parsed appearance records.
        members: Allowed canonical titles, or none for the entire wiki.
        separate_kinds: Keep different content slots on the same date.

    Returns:
        Unique article/display-day records, newest dates first.
    """
    if not records:
        return []
    frame = pl.DataFrame(
        records,
        schema=dict.fromkeys(records[0], pl.String),
    )
    return _select_appearances(
        frame, members, slot="kind" if separate_kinds else None
    ).to_dicts()


def _select_appearances(
    frame: pl.DataFrame,
    members: set[str] | None,
    *,
    slot: str | None = None,
) -> pl.DataFrame:
    """Return unique daily subjects with their typed source evidence."""
    frame = frame.unique(
        subset=["title", "date", *([slot] if slot else [])],
        keep="first",
    )
    if members is not None:
        frame = frame.filter(
            pl.col("title").is_in([_title(title) for title in members]),
        )
    return frame.sort(["date", "title"], descending=[True, False])


def _prime_days(
    read: Callable[[str], str],
    root: str,
    start: dt.date,
    end: dt.date,
    read_at: SnapshotReader | None = None,
) -> None:
    """Select each historical slot at its own exclusive UTC boundary."""
    if not isinstance(read, WikiReader):
        return
    slots = [
        (
            root
            + (
                f"{day.month}月{day.day}日"
                if root == _HISTORY_ROOT
                else _date_label(day)
            ),
            day,
        )
        for day in _days(start, end)
    ]
    if read_at is None:
        read.prime(title for title, _day in slots)
    else:
        read.prime_history(
            (
                title,
                dt.datetime.combine(
                    day + dt.timedelta(days=1), dt.time(), dt.UTC
                ),
            )
            for title, day in slots
        )


def _day_text(
    title: str,
    day: dt.date,
    read: Callable[[str], str],
    read_at: SnapshotReader | None,
) -> str:
    """Select source text strictly before the display day's UTC end.

    Args:
        title: Daily source title.
        day: UTC display date.
        read: Current wikitext provider for fixtures without snapshots.
        read_at: Historical reader that also clamps future dates to now.

    Returns:
        Historical display text, or current text without a reader.
    """
    boundary = dt.datetime.combine(
        day + dt.timedelta(days=1),
        dt.time(),
        tzinfo=dt.UTC,
    )
    return read_at(title, boundary) if read_at else read(title)


def _display(
    root: str,
    day: dt.date,
    read: Callable[[str], str],
    read_at: SnapshotReader | None,
) -> tuple[str, str]:
    """Read a daily display using the homepage's yesterday fallback.

    Args:
        root: Daily display page root ending with a slash.
        day: UTC display date.
        read: Read-only current wikitext provider.
        read_at: Optional snapshots before an exclusive UTC boundary.

    Returns:
        Subject and display kind, with yesterday as the fallback.

    Raises:
        ValueError: The display has no explicit subject.
    """
    source = root + _date_label(day)
    try:
        text = _day_text(source, day, read, read_at)
    except NoPageError:
        source = root + _date_label(day - dt.timedelta(days=1))
        text = _day_text(source, day, read, read_at)
    result = _scheduled_slot(read, source, text, _SCHEDULE_ROOTS[root])
    if result is None:
        message = "The daily homepage display has an unknown source format."
        raise ValueError(message)
    return result


def _scheduled_subject(
    code: Wikicode,
    roots: dict[str, str],
) -> tuple[str, str]:
    """Read the article-introduction transclusion in a daily display.

    Args:
        code: Parsed daily display.
        roots: Verified introduction page roots and content classes.

    Returns:
        Primary article title and featured-content class.

    Raises:
        ValueError: The source has no unique recognised introduction.
    """
    subjects = [
        (name.removeprefix(root), kind)
        for template in code.filter_templates(recursive=False)
        if (name := str(template.name).strip())
        for root, kind in roots.items()
        if name.startswith(root)
    ]
    if len(subjects) != 1:
        message = "The daily homepage display has an unknown source format."
        raise ValueError(message)
    return subjects[0]


def _scheduled_slot(
    read: Callable[[str], str],
    source: str,
    text: str,
    kinds: dict[str, str],
) -> tuple[str, str] | None:
    """Read an explicit assignment from a nonempty dated source.

    Returns:
        The subject and content kind, or none for an empty placeholder.

    Raises:
        ValueError: An existing assignment uses unsupported markup.
    """

    def parse(value: str) -> list[str]:
        """Extract the raw assignment.

        Returns:
            The title and kind or an empty slot.
        """
        code = mwparserfromhell.parse(value)
        if next(_display_nodes(code), None) is None:
            return []
        return list(_scheduled_subject(code, kinds))

    try:
        result = parsed_titles(source, _revision(read, source), text, parse)
    except ValueError as error:
        message = f"Daily display {source} has an unknown source format."
        raise ValueError(message) from error
    return (result[0], result[1]) if result else None


def collect_featured(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
    read_at: SnapshotReader | None = None,
) -> list[dict[str, str]]:
    """Find featured article and list displays during a UTC interval.

    Args:
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.
        read_at: Optional source snapshots before each UTC day's end.

    Returns:
        Matching subject with display date and featured-content kind.

    Raises:
        ValueError: The interval or display contract is unsupported.
    """
    _prime_days(read, _FEATURED_ROOT, start, end, read_at)
    displays = []
    for day in _days(start, end):
        title, kind = _display(_FEATURED_ROOT, day, read, read_at)
        displays.append((day, title, kind))
    _prime_subjects((title for _day, title, _kind in displays), resolve_many)
    records = [
        item
        for day, title, kind in displays
        for item in _items([title], day, resolve, url=url, kind=kind)
    ]
    return _finish(records, members)


def collect_good(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
    read_at: SnapshotReader | None = None,
) -> list[dict[str, str]]:
    """Find good-article displays during a UTC interval.

    Args:
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.
        read_at: Optional source snapshots before each UTC day's end.

    Returns:
        Matching subject with its actual display date.

    Raises:
        ValueError: The interval or display contract is unsupported.
    """
    _prime_days(read, _GOOD_ROOT, start, end, read_at)
    displays = []
    for day in _days(start, end):
        title, kind = _display(_GOOD_ROOT, day, read, read_at)
        displays.append((day, title, kind))
    _prime_subjects((title for _day, title, _kind in displays), resolve_many)
    records = [
        item
        for day, title, kind in displays
        for item in _items([title], day, resolve, url=url, kind=kind)
    ]
    return _finish(records, members)


def collect_upcoming(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
) -> list[dict[str, str]]:
    """Find scheduled featured and good slots in current sources.

    Missing or blank daily pages contain no explicit scheduled slot.
    Unlike actual displays, future dates never reuse yesterday's slot.
    Schedules may change before their date and do not prove appearances.

    Args:
        start: Inclusive scheduled UTC date.
        end: Exclusive scheduled UTC date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.

    Returns:
        Scheduled article slots with dates and FA, FL, or GA kinds.

    Raises:
        ValueError: The interval or an existing source is unsupported.
    """
    displays = []
    for root, kinds in _SCHEDULE_ROOTS.items():
        _prime_days(read, root, start, end)
        for day in _days(start, end):
            source = root + _date_label(day)
            try:
                text = read(source)
            except NoPageError:
                continue
            if slot := _scheduled_slot(read, source, text, kinds):
                title, kind = slot
                displays.append((day, title, kind))
    _prime_subjects((title for _day, title, _kind in displays), resolve_many)
    records = [
        {**item, "date_kind": "scheduled"}
        for day, title, kind in displays
        for item in _items([title], day, resolve, url=url, kind=kind)
    ]
    return _finish(records, members, separate_kinds=True)


def collect_featured_schedule(
    start: dt.date,
    end: dt.date,
    members: set[str],
    read: WikiReader,
    *,
    url: Callable[[str], str],
) -> list[dict[str, str]]:
    """Read assigned Main Page slots for Project activity.

    Args:
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        members: Current project articles by canonical title.
        read: The source cycle's wiki reader and subject resolver.
        url: URL builder bound to the collector's wiki client.

    Returns:
        Matching FA, FL and GA slots with dated blurb revision links.

    Raises:
        ValueError: The interval or source markup is unsupported.
    """
    slots = {
        root + _date_label(day): (day, kinds)
        for root, kinds in _SCHEDULE_ROOTS.items()
        for day in _days(start, end)
    }
    displays = []
    read.prime(slots)
    for source, (day, kinds) in slots.items():
        try:
            text = read(source)
        except NoPageError:
            continue
        revision = read.revision_id(source)
        if type(revision) is not int or revision <= 0:
            message = f"Missing source revision for {source}."
            raise ValueError(message)
        if slot := _scheduled_slot(read, source, text, kinds):
            title, kind = slot
            displays.append((title, kind, day, source, revision))
    _prime_subjects((title for title, *_ in displays), read.resolve_many)
    records = [
        {
            **item,
            "date_kind": "scheduled",
            "source_url": f"{url(source)}?oldid={revision}",
        }
        for title, kind, day, source, revision in displays
        for item in _items([title], day, read.resolve, url=url, kind=kind)
    ]
    return _finish(records, members, separate_kinds=True)


def _template(code: Wikicode, name: str) -> Template:
    """Require a single verified display template.

    Args:
        code: Parsed display source.
        name: Verified template name.

    Returns:
        The unique matching template.

    Raises:
        ValueError: The source has no unique matching display template.
    """
    templates = [
        template
        for template in code.filter_templates()
        if str(template.name).strip().casefold() == name.casefold()
    ]
    if len(templates) != 1:
        message = f"Expected one {name} homepage display template."
        raise ValueError(message)
    return templates[0]


def _dyk_subjects(text: str) -> list[str]:
    """Read primary subjects from the six displayed DYK questions.

    Args:
        text: DYK display template source at one revision.

    Returns:
        Primary article titles from numeric question parameters.
    """
    template = _template(mwparserfromhell.parse(text), "Dyk/auto")
    return [
        title
        for index in range(6)
        if template.has(str(index))
        for title in _bold_titles(template.get(str(index)).value)
    ]


def bulletin_subjects(title: str, revision: dict) -> list[str]:
    """Parse one exact bulletin for both displays and consistency.

    Returns:
        Unresolved primary subjects in source order.
    """
    parser = {
        "Template:Dyk": _dyk_subjects,
        "Template:Itn": _headline_subjects,
        "Template:Itn/Ongoing": _separated_subjects,
        RECENT_DEATHS: _separated_subjects,
    }[title]
    return parsed_titles(
        title,
        revision.get("revision"),
        revision["text"],
        parser,
    )


def _bulletin_intervals(  # ruff: ignore[too-many-arguments]
    title: str,
    start: dt.date,
    end: dt.date,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None,
    resolve_many: BatchResolver | None,
    history: HistoryReader | None,
) -> pl.DataFrame:
    """Turn complete bulletin revisions into bounded display intervals.

    Args:
        title: Live display template title.
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.
        history: Complete revisions, including the last before start.

    Returns:
        Subject intervals with inclusive starts and exclusive ends.

    Raises:
        ValueError: Historical coverage or revision metadata is absent.
    """
    start_time = dt.datetime.combine(start, dt.time(), tzinfo=dt.UTC)
    if end <= start:
        message = "Homepage collection requires a nonempty UTC date interval."
        raise ValueError(message)
    if history is None:
        if end != start + dt.timedelta(days=1):
            message = (
                "Complete revision history is required for past displays."
            )
            raise ValueError(message)
        revisions = [{"text": read(title), "timestamp": start_time}]
    else:
        revisions = history(title, start, end)
    if not revisions:
        message = f"No readable display history for {title}."
        raise ValueError(message)
    states = []
    parsed = []
    news_source = title if title in NEWS_SOURCES else None
    for index, revision in enumerate(revisions):
        timestamp = revision.get("timestamp")
        text = revision.get("text")
        if (
            not isinstance(timestamp, dt.datetime)
            or timestamp.tzinfo is None
            or not isinstance(text, str)
        ):
            message = "Display history needs source text and UTC timestamps."
            raise ValueError(message)
        source_revision = (
            revision.get("revision")
            if news_source and timestamp >= start_time
            else None
        )
        if source_revision is not None and (
            type(source_revision) is not int or not 0 < source_revision < 2**63
        ):
            message = "Invalid news display revision."
            raise ValueError(message)
        states.append({
            "_revision": index,
            "_timestamp": timestamp,
            "source_revision": source_revision,
        })
        parsed.append((index, bulletin_subjects(title, revision)))
    _prime_subjects(
        (subject for _index, titles in parsed for subject in titles),
        resolve_many,
    )
    subjects = [
        {"_revision": index, **item}
        for index, titles in parsed
        for item in _items(titles, start, resolve, url=url)
    ]
    schema = {
        "title": pl.String,
        "url": pl.String,
        "_begin": pl.Datetime(time_zone="UTC"),
        "_until": pl.Datetime(time_zone="UTC"),
        "date_kind": pl.String,
        "source_title": pl.String,
        "source_revision": pl.Int64,
    }
    if not subjects:
        return pl.DataFrame(schema=schema)
    start_bound = pl.datetime(
        start.year,
        start.month,
        start.day,
        time_zone="UTC",
    )
    end_bound = pl.datetime(end.year, end.month, end.day, time_zone="UTC")
    timeline = (
        pl
        .DataFrame(
            states,
            schema={
                "_revision": pl.Int64,
                "_timestamp": pl.Datetime(time_zone="UTC"),
                "source_revision": pl.Int64,
            },
        )
        .sort("_timestamp", maintain_order=True)
        .with_columns(
            pl.lit(news_source, dtype=pl.String).alias("source_title"),
            pl
            .col("_timestamp")
            .shift(-1)
            .fill_null(end_bound)
            .alias("_until"),
            pl
            .when(pl.col("_timestamp") < start_bound)
            .then(start_bound)
            .otherwise(pl.col("_timestamp"))
            .alias("_begin"),
            pl
            .when(pl.col("_timestamp") < start_bound)
            .then(pl.lit("window_start"))
            .otherwise(pl.lit("appearance" if history else "observed"))
            .alias("date_kind"),
        )
    )
    return (
        pl
        .DataFrame(
            subjects,
            schema={
                "_revision": pl.Int64,
                "title": pl.String,
                "url": pl.String,
                "date": pl.String,
            },
        )
        .join(
            timeline,
            on="_revision",
            how="inner",
        )
        .filter(
            (pl.col("_until") > start_bound)
            & (pl.col("_timestamp") < end_bound)
            & (pl.col("_until") > pl.col("_timestamp")),
        )
        .select(*schema)
    )


def _appearance_starts(
    intervals: list[pl.DataFrame],
    members: set[str] | None,
    *,
    news: bool = False,
    separate_sources: bool = False,
) -> list[dict[str, str | int]]:
    """Merge touching intervals to identify appearance dates.

    Args:
        intervals: Subject intervals from homepage display templates.
        members: Allowed canonical titles, or none for the entire wiki.
        news: Keep the earliest confirmed news start on each UTC day.
        separate_sources: Keep independent starts in different slots.

    Returns:
        Appearance starts, with window-start dates labelled explicitly.
        Tied starts follow the same source order as the ledger.
    """
    timeline = (
        pl
        .concat(intervals)
        .sort(
            ["title", "_begin", "date_kind"],
            descending=[False, False, True],
            maintain_order=True,
        )
        .with_columns(
            pl
            .col("_until")
            .cum_max()
            .shift(1)
            .over("title")
            .alias("_previous_end"),
        )
        .with_columns(
            (
                pl.col("_previous_end").is_null()
                | (pl.col("_begin") > pl.col("_previous_end"))
            ).alias("_new_appearance"),
        )
    )
    starts = (
        timeline
        .filter(pl.col("_new_appearance"))
        .sort(
            pl.col("date_kind") == "window_start",
            "_begin",
            descending=[False, not news],
        )
        .select(
            "title",
            "url",
            "date_kind",
            "source_title",
            "source_revision",
            pl.col("_begin").dt.strftime("%Y-%m-%d").alias("date"),
            pl
            .when(pl.col("date_kind") == "appearance")
            .then(pl.col("_begin").dt.strftime("%Y-%m-%dT%H:%M:%S%:z"))
            .alias("appeared_at"),
        )
    )
    selected = _select_appearances(
        starts, members, slot="source_title" if separate_sources else None
    )
    return [
        {key: value for key, value in row.items() if value is not None}
        for row in selected.iter_rows(named=True)
    ]


def collect_dyk(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
    history: HistoryReader | None = None,
) -> list[dict[str, str]]:
    """Find DYK subjects from actual homepage display revisions.

    Args:
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.
        history: Complete revisions, including the last before start.

    Returns:
        Primary subjects dated by appearance, not DYK promotion.
        Carried-in subjects have date_kind=window_start.

    Raises:
        ValueError: The interval or display contract is unsupported.
    """
    intervals = _bulletin_intervals(
        "Template:Dyk",
        start,
        end,
        read,
        url=url,
        resolve=resolve,
        resolve_many=resolve_many,
        history=history,
    )
    return _appearance_starts([intervals], members)


def _passed_dyk_queue(text: str) -> list[str]:
    """Read closed-passed DYK subjects in candidate source order.

    Args:
        text: Current nomination page without archive expansion.

    Returns:
        Subjects with a DYKEntry, explicit passed DYKvoteH and closing
        DYKvoteF. Active nominations and failed closures never qualify.
    """
    queue = []
    title = None
    passed = False
    for node in mwparserfromhell.parse(text).nodes:
        if not isinstance(node, Template):
            continue
        name = str(node.name).strip().removeprefix("Template:").casefold()
        if name == "dykentry":
            title = (
                str(node.get("article").value).strip()
                if node.has("article")
                else None
            )
            passed = False
        elif name == "dykvoteh" and title:
            passed = node.has("1") and str(node.get("1").value).strip() in {
                "通過",
                "通过",
            }
        elif name == "dykvotef":
            if title and passed:
                queue.append(title)
            title, passed = None, False
    return queue


def _queue_interval(count: int, previous_hours: int | None) -> int:
    """Apply the documented queue-dependent update cadence.

    Returns:
        Hours before the next single-item slot. The alternating 15-19
        tier uses observed phase where known, otherwise three hours.
    """
    for minimum, interval in _DYK_INTERVALS:
        if count >= minimum:
            return interval or (
                5 - previous_hours if previous_hours in {2, 3} else 3
            )
    return 6


def _observed_interval(ordered: list[dict]) -> int | None:
    """Recognise the current phase of the alternating DYK cadence.

    Returns:
        Hours between recent updates when within clock tolerance.
    """
    if len(ordered) > 1:
        last = ordered[-1]["timestamp"]
        hours = (last - ordered[-2]["timestamp"]).total_seconds() / 3600
        with suppress(ValueError, OverflowError):
            rounded = round(hours)
            difference = abs(hours - rounded)
            if difference < _CADENCE_PHASE_TOLERANCE_HOURS and rounded in {
                2,
                3,
            }:
                return rounded
    return None


def collect_dyk_forecast(  # ruff: ignore[too-many-arguments]
    revisions: list[dict],
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    now: dt.datetime,
    url: Callable[[str], str],
    end: dt.date | None = None,
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
) -> list[dict[str, str]]:
    """Project closed-passed queue slots without claiming appearances.

    The candidate header defines adaptive spacing and one article per
    update. Estimate article order using the candidate page.
    Last-update source expands Template:Dyk's revision timestamp; the
    same retained revision observation supplies this anchor directly.

    Args:
        revisions: Selected Template:Dyk display revisions.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Current nomination wikitext provider.
        now: Actual UTC observation time for projecting pending slots.
        url: Article URL builder bound to the collector's wiki client.
        end: Optional exclusive UTC date for forecast slots.
        resolve: Optional canonical-title and redirect resolver.
        resolve_many: Optional batch primer for the canonical resolver.

    Returns:
        Pending project subjects with estimated dates, UTC instants and
        the explicit basis, up to the supplied boundary if given.
        Unrelated wiki subjects consume their queue positions first.

    Raises:
        ValueError: Revisions or an aware forecast clock are missing.
    """
    if not revisions or now.utcoffset() is None:
        message = "DYK queue projection requires revision history and UTC now."
        raise ValueError(message)
    ordered = sorted(revisions, key=operator.itemgetter("timestamp"))
    latest = ordered[-1]
    text = read(_DYK_CANDIDATES)
    queued = parsed_titles(
        _DYK_CANDIDATES,
        _revision(read, _DYK_CANDIDATES),
        text,
        _passed_dyk_queue,
    )
    current = bulletin_subjects("Template:Dyk", latest)
    _prime_subjects([*queued, *current], resolve_many)
    displayed = {
        _title(resolve(title) if resolve else title) for title in current
    }
    queue = [
        target
        for title in queued
        if (target := _title(resolve(title) if resolve else title))
        not in displayed
    ]
    last = latest["timestamp"]
    previous = _observed_interval(ordered)
    records = []
    for index, title in enumerate(queue):
        interval = _queue_interval(len(queue) - index, previous)
        spacing = dt.timedelta(hours=interval)
        last += spacing
        if last <= now:
            last += ((now - last) // spacing + 1) * spacing
        previous = interval
        if end is not None and last.date() >= end:
            break
        records.extend(
            {
                **item,
                "date_kind": "estimated",
                "scheduled_at": last.isoformat(timespec="seconds"),
                "schedule_basis": "source-order-cadence-estimate",
            }
            for item in _items([title], last.date(), None, url=url)
        )
    return _finish(records, members)


def _column(code: Wikicode, identifier: str) -> Wikicode:
    """Require the bulletin content column, excluding its footer.

    Args:
        code: Parsed live bulletin.
        identifier: Expected content column identifier.

    Returns:
        Contents of the matching display column.

    Raises:
        ValueError: The source has no unique matching content column.
    """
    columns = [
        tag.contents
        for tag in code.filter_tags()
        if str(tag.tag).casefold() == "div"
        and any(
            str(attribute.name).strip() == "id"
            and str(attribute.value).strip() == identifier
            for attribute in tag.attributes
        )
    ]
    if len(columns) != 1:
        message = f"Expected one {identifier} homepage content column."
        raise ValueError(message)
    return columns[0]


def _separated_subjects(text: str) -> list[str]:
    """Read primary subjects in ongoing-news or recent-death entries.

    Args:
        text: Current auxiliary display template source.

    Returns:
        Bold subjects in prose and leading links in compact lists.
    """
    template = _template(mwparserfromhell.parse(text), "Separated entries")
    subjects = []
    for parameter in template.params:
        if str(parameter.name).strip().isdecimal():
            subjects.extend(_separated_entry(parameter.value))
    return subjects


def _separated_entry(code: Wikicode) -> list[str]:
    """Select the explicit subject of one auxiliary news entry.

    Returns:
        Bold links, or the leading subject in a compact link entry.
    """
    subjects = _bold_titles(code)
    if not subjects:
        nodes = _display_nodes(code)
        leading = next(nodes, None)
        remainder = "".join(map(str, nodes)).strip()
        edges = (remainder[:1], remainder[-1:])
        if isinstance(leading, Wikilink) and edges in {
            ("", ""),
            ("(", ")"),
            (
                "\N{FULLWIDTH LEFT PARENTHESIS}",
                "\N{FULLWIDTH RIGHT PARENTHESIS}",
            ),
        }:
            subjects.append(str(leading.title))
    return subjects


def _headline_subjects(text: str) -> list[str]:
    """Read primary headline subjects while excluding bulletin footers.

    Args:
        text: ITN headline display source at one revision.

    Returns:
        Bold primary article titles within the headline content column.
    """
    column = str(_column(mwparserfromhell.parse(text), "column-itn"))
    # Split on the source's dated bullet marker before parsing emphasis.
    # A broken link in one headline cannot bold links in the next one.
    for pattern in (COMMENT_RE, SELF_CLOSING_REF_RE, REF_RE):
        column = pattern.sub("", column)
    return [
        title
        for item in _HEADLINE_BOUNDARY.split(column)
        for title in _bold_titles(mwparserfromhell.parse(item))
    ]


def collect_news(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
    history: HistoryReader | None = None,
    separate_sources: bool = False,
) -> list[dict[str, str | int]]:
    """Find news and death subjects from actual display revisions.

    Args:
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.
        history: Complete revisions, including the last before start.
        separate_sources: Keep each slot's first independent start for
            the shared ledger, including ordinary news on a death day.

    Returns:
        Primary subjects dated by appearance, not news event dates.
        Continuous displays across headlines, ongoing news, and deaths
        count once, retaining the opening template and known revision.
        Carried-in subjects have date_kind=window_start.

    Raises:
        ValueError: The interval or display contract is unsupported.
    """
    intervals = [
        _bulletin_intervals(
            title,
            start,
            end,
            read,
            url=url,
            resolve=resolve,
            resolve_many=resolve_many,
            history=history,
        )
        for title in NEWS_SOURCES
    ]
    return _appearance_starts(
        intervals, members, news=True, separate_sources=separate_sources
    )


def collect_history(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
    read_at: SnapshotReader | None = None,
    member_ids: set[int] | None = None,
    resolve_page_id: PageIdResolver | None = None,
    retain_subjects: SubjectWriter | None = None,
) -> list[dict[str, str]]:
    """Find historical-anniversary subjects on selected calendar dates.

    Args:
        start: Inclusive UTC display date.
        end: Exclusive UTC display date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Read-only current wikitext provider.
        resolve: Optional canonical-title and redirect resolver.
        url: URL builder bound to the collector's existing wiki client.
        resolve_many: Optional batch primer for the canonical resolver.
        read_at: Optional source snapshots before each UTC day's end.
        member_ids: Project article IDs for identity-based selection.
            When supplied, title membership is not used.
        resolve_page_id: Resolve a subject link to its final article ID,
            or none for a missing/invalid target.
        retain_subjects: Receive all resolved primary subjects before
            project filtering when article IDs are used.

    Returns:
        Primary anniversary subjects dated by their homepage display.

    Raises:
        ValueError: The interval or display contract is unsupported.
        NoPageError: An actual anniversary source is missing.
    """
    if member_ids is not None and not callable(resolve_page_id):
        message = "Anniversary article-ID selection requires an ID resolver."
        raise ValueError(message)
    _prime_days(read, _HISTORY_ROOT, start, end, read_at)
    displays = [
        (day, _anniversary_subjects(day, read, read_at))
        for day in _days(start, end)
    ]
    _prime_subjects(
        (title for _day, titles in displays for title in titles),
        resolve_many,
    )
    if member_ids is not None:
        return _history_by_id(
            displays,
            member_ids,
            resolve,
            resolve_page_id,
            retain_subjects,
            url=url,
        )
    return _finish(
        [
            item
            for day, titles in displays
            for item in _items(titles, day, resolve, url=url)
        ],
        members,
    )


def _anniversary_subjects(
    day: dt.date,
    read: Callable[[str], str],
    read_at: SnapshotReader | None = None,
    *,
    scheduled: bool = False,
) -> list[str]:
    """Read primary subjects from the verified daily template.

    Returns:
        Subjects for the date, or an empty list for blank slots.

    Raises:
        ValueError: The source date or template is unexpected.
        NoPageError: The source is missing for a past display.
    """
    label = f"{day.month}月{day.day}日"
    try:
        text = _day_text(_HISTORY_ROOT + label, day, read, read_at)
    except NoPageError:
        if scheduled:
            return []
        raise
    if scheduled and not text.strip():
        return []
    source = _HISTORY_ROOT + label
    return parsed_titles(
        source,
        _revision(read, source),
        text,
        lambda value: _anniversary(value, label),
    )


def _anniversary(text: str, label: str) -> list[str]:
    """Select event subjects for a verified calendar label.

    Returns:
        Primary bold links from the anniversary display.

    Raises:
        ValueError: The calendar label differs from the source.
    """
    template = _template(mwparserfromhell.parse(text), "Otd/format")
    if (
        not template.has("date")
        or str(template.get("date").value).strip() != label
    ):
        message = "The anniversary display has a conflicting date."
        raise ValueError(message)
    return [
        title
        for index in range(1, 6)
        if template.has(f"event{index}")
        for title in _bold_titles(template.get(f"event{index}").value)
    ]


def collect_history_forecast(  # ruff: ignore[too-many-arguments]
    start: dt.date,
    end: dt.date,
    members: set[str] | None,
    read: Callable[[str], str],
    *,
    url: Callable[[str], str],
    resolve: Callable[[str], str] | None = None,
    resolve_many: BatchResolver | None = None,
) -> list[dict[str, str]]:
    """Read anniversary assignments for upcoming homepage displays.

    Args:
        start: Inclusive UTC schedule date.
        end: Exclusive UTC schedule date.
        members: Allowed canonical titles, or none for the entire wiki.
        read: Current wikitext provider for the daily schedule pages.
        url: Article URL builder bound to the collector's wiki client.
        resolve: Optional canonical-title and redirect resolver.
        resolve_many: Optional batch primer for the canonical resolver.

    Returns:
        Scheduled subjects, skipping missing and blank daily pages.
    """
    _prime_days(read, _HISTORY_ROOT, start, end)
    displays = [
        (day, _anniversary_subjects(day, read, scheduled=True))
        for day in _days(start, end)
    ]
    _prime_subjects(
        (title for _day, titles in displays for title in titles),
        resolve_many,
    )
    return _finish(
        [
            {**item, "date_kind": "scheduled"}
            for day, titles in displays
            for item in _items(titles, day, resolve, url=url)
        ],
        members,
    )


def _history_by_id(  # ruff: ignore[too-many-arguments]
    displays: list[tuple[dt.date, list[str]]],
    member_ids: set[int],
    resolve: Callable[[str], str] | None,
    resolve_page_id: PageIdResolver,
    retain_subjects: SubjectWriter | None,
    *,
    url: Callable[[str], str],
) -> list[dict[str, str]]:
    """Retain unfiltered primary subjects and select project identities.

    Returns:
        Unique article-ID/display-day appearances using current titles.

    Raises:
        ValueError: A resolver returns an invalid article identity.
    """
    rows = []
    for day, titles in displays:
        for title in titles:
            linked = _title(title)
            target = _title(resolve(linked) if resolve else linked)
            identifier = resolve_page_id(linked)
            if identifier is not None and (
                type(identifier) is not int or identifier <= 0
            ):
                message = "Anniversary subject has an invalid article ID."
                raise ValueError(message)
            rows.append({
                "date": day,
                "linked_title": linked,
                "target_title": target,
                "target_page_id": identifier,
            })
    subjects = pl.DataFrame(
        rows,
        schema={
            "date": pl.Date,
            "linked_title": pl.String,
            "target_title": pl.String,
            "target_page_id": pl.Int64,
        },
    ).unique(maintain_order=True)
    if retain_subjects is not None:
        retain_subjects(subjects)
    selected = (
        subjects
        .filter(pl.col("target_page_id").is_in(member_ids))
        .unique(subset=["target_page_id", "date"], keep="first")
        .sort(["date", "target_title"], descending=[True, False])
        .select("date", "target_title")
    )
    return [
        item
        for day, title in selected.iter_rows()
        for item in _items([title], day, None, url=url)
    ]
