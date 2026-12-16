"""Find documented metadata disagreements without editing wiki pages.

Checks are scoped to Chinese Wikipedia's video-game project. Nomination
and award templates were verified on November 2, 2026, at revisions
83223665, 88861323, 88661416, 88551970, 70703818, 85932271, 85932258,
and 88404248. Homepage fields follow Article history/doc 88380051 and
Module:Article history/config 92259335, rechecked November 3, 2026:
maindateFA and maindateGA retain repeated dates in one field. Missing
sources produce unavailable checks, never inferred defects.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from dataclasses import dataclass, field
from functools import partial
from itertools import batched
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from mwparserfromhell.nodes import Text
from pywikibot import Page
from pywikibot.exceptions import (
    Error as WikiError,
    InvalidTitleError,
)
from pywikibot.site import Namespace

from data import consistency_metadata
from data.articles import history_store, homepage_archive, homepage_data
from data.consistency import (
    MAX_REPAIR_INPUT_BYTES,
    MAX_REPAIR_INPUTS,
    Evidence,
    repair_identity,
    valid_repair_input,
)
from data.consistency_metadata import RevisionChecks, signature
from shared.assessment_profiles import assessment_profile
from shared.review_sources import (
    CHALLENGE_TITLE,
    COMMUNITY_SOURCES,
    GOOD_REPORT,
)
from shared.sources.template_aliases import canonical_revision
from shared.sources.wiki import read_current_pages, template_aliases
from shared.support.dates import parse_complete_date
from shared.support.parquet import frame_digest
from shared.support.titles import page_url
from shared.template_sources import (
    BANNER_SHELL,
    HISTORY_BANNER_TEMPLATES,
    VIDEO_GAMES_BANNER,
)
from tasks.articles.history import parser_contract
from tasks.consistency_evidence import (
    assessment_evidence,
    issue,
    source_evidence,
    talk_page,
)
from tasks.zhwiki import article_history, homepage, homepage_archives, reviews
from tasks.zhwiki.consistency_lists import LIST_CONTRACTS, collect_list_checks
from tasks.zhwiki.homepage_parameters import (
    AmbiguousArticleHistoryError,
    HomepageAppearance,
    HomepageSuggestions,
    extract_dyk_entry,
    homepage_dates,
    prepare_banner_parameter_repair,
    prepare_history_suggestions,
    prepare_section0_repair,
)
from tasks.zhwiki.review_cache import cached_community

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path
    from typing import TypeGuard

    from mwparserfromhell.nodes import Template
    from pywikibot.site import BaseSite

    from shared.sources.wiki import WikiReader
    from tasks.zhwiki.review_cache import CommunityParse

_LOGGER = logging.getLogger(__name__)
_NOMINATIONS = {
    "fac": "Featured article candidates",
    "flc": "Featured list candidates",
    "gan": "GA nominee",
    "pr": "Peer review",
    "dykc": "DYK Invite",
}
_AWARDS = {
    "fa": "Featured article",
    "fl": "Featured list",
    "ga": "Good article",
}
_HISTORY_FIELDS = {
    "featured": "maindateFA",
    "good": "maindateGA",
    "dyk": "dykdate",
    "news": "itndate",
    "history": "otddate",
}
_QUOTED_TAGS = {"nowiki", "pre", "source", "syntaxhighlight", "code"}
_GOOD_REPORT_COLUMNS = 6
_MAX_DAYS = 365
_BANNER_BATCH = 500
_CHECK_BATCH = 50
_RECONCILE_DAYS = 7
_BANNER_TEMPLATE_REVISION = 92848131
_HOMEPAGE_CHECKS = {
    "homepage_featured": "maindateFA",
    "homepage_good": "maindateGA",
    "homepage_dyk": "dykdate",
    "homepage_news": "itndate",
    "homepage_history": "otddate",
}
_PROJECT_ACTIONS = {
    "A": ("A", "WAR"),
    "AL": ("A", "WAR"),
    "Bplus": ("Bplus", "BPAR"),
}


@dataclass(frozen=True, slots=True)
class _Expectation:
    """Retain one source-backed expectation before checking its page."""

    title: str
    check_id: str
    kind: str
    template: str
    source: Evidence
    field: str | None = None
    event_date: str | None = None
    entry: str | None = None
    article_revision: int | None = None
    link: str | None = None


@dataclass(frozen=True, slots=True)
class _Observation:
    """Keep page text and the exact revision supplying it together."""

    evidence: Evidence
    text: str
    page_id: int | None = None

    def key(self, rule: str) -> consistency_metadata.Key | None:
        """Return a reusable key only for complete source identities."""
        revision = self.evidence.revision
        if not self.page_id or not revision:
            return None
        return self.page_id, revision, rule


@dataclass(slots=True)
class _Checks:
    """Share source evidence and aliases within one collection pass."""

    read: WikiReader
    members: pl.DataFrame
    now: dt.datetime
    observations: dict[str, _Observation] = field(default_factory=dict)
    aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)
    appearances: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=homepage_data.SCHEMA),
    )
    unavailable_checks: set[str] = field(default_factory=set)
    repair_inputs: dict[str, dict] = field(default_factory=dict)
    repair_input_bytes: int = 0
    metadata: RevisionChecks = field(default_factory=RevisionChecks)
    requested: set[str] = field(default_factory=set)
    revisions: dict[str, int | None] = field(default_factory=dict)
    metadata_path: Path | None = None
    history: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=history_store.SCHEMA)
    )

    def yielding(self) -> bool:
        """Return whether to commit before the worker deadline."""
        callback = getattr(self.read, "should_yield", None)
        return callback is not None and callback() is True

    def checkpoint(self) -> None:
        """Preserve completed checks before returning the worker lease.

        Raises:
            TimeoutError: The website worker is near its deadline.
        """
        if self.yielding():
            if self.metadata_path is not None:
                self.metadata.save(self.metadata_path, partial=True)
            message = "Project consistency collection paused at a checkpoint."
            raise TimeoutError(message)

    def observe(self, titles: Iterable[str]) -> None:
        """Read each selected page at most once, including absences."""
        pending = set(titles) - self.observations.keys() - self.requested
        for batch in batched(sorted(pending), _CHECK_BATCH, strict=False):
            if self.yielding():
                break
            self.requested.update(batch)
            self.observations.update(_observations(self.read.site, batch))

    def aliases_for(self, name: str) -> tuple[str, ...]:
        """Read each template's aliases once per refresh.

        Returns:
            The exact alias set shared by all checks in this pass.
        """
        if name not in self.aliases:
            self.aliases[name] = template_aliases(self.read.site, name)
        if name not in self.revisions:
            self.revisions[name] = canonical_revision(self.read.site, name)
        return self.aliases[name]


def _visible(member: dict, *, talk: bool) -> bool:
    """Check the text visibility bit of the selected public source.

    Returns:
        Whether a present head is readable in the Replica observation.
    """
    prefix = "talk" if talk else "page"
    flags = member.get(f"{prefix}_deleted", 0)
    return (
        type(flags) is int
        and not flags & 1
        and member.get(f"{prefix}_is_redirect", 0) == 0
    )


def _matches(
    observation: _Observation | None, member: dict, *, talk: bool
) -> TypeGuard[_Observation]:
    """Bind a result to the exact Replica head and owning page.

    Returns:
        Whether source and membership agree on all supplied identities.
    """
    if (
        observation is None
        or not _visible(member, talk=talk)
        or not observation.evidence.revision
    ):
        return False
    page_field = "talk_page_id" if talk else "page_id"
    revision_field = "talk_revision" if talk else "page_revision"
    return (
        page_field not in member
        or (
            observation.page_id is not None
            and member[page_field] == observation.page_id
        )
    ) and (
        revision_field not in member
        or member[revision_field] == observation.evidence.revision
    )


def _name(value: str, site: BaseSite) -> str | None:
    """Normalize a template spelling without guessing new aliases.

    Returns:
        Canonical template title, or none for another namespace.
    """
    try:
        page = Page(site, value, ns=Namespace.TEMPLATE)
        return page.title() if page.namespace() == Namespace.TEMPLATE else None
    except InvalidTitleError:
        return None


def _templates(text: str) -> list[Template]:
    """Read active template calls while excluding literal code samples.

    Returns:
        Parsed transclusions outside quoted wikitext.
    """
    code = mwparserfromhell.parse(text)
    for tag in reversed(code.filter_tags()):
        if str(tag.tag).strip().casefold() in _QUOTED_TAGS:
            code.remove(tag)
    return code.filter_templates()


def missing_metadata(  # ruff: ignore[too-many-arguments]
    text: str,
    aliases: Iterable[str],
    *,
    site: BaseSite,
    field: str | None = None,
    equivalents: Iterable[str] = (),
    event_date: dt.date | None = None,
) -> bool:
    """Check a verified banner or documented homepage-date field.

    Args:
        text: Successfully read current page text.
        aliases: Canonical template and source-verified aliases.
        site: Existing wiki client providing namespace and title rules.
        field: Required history field, or none for template presence.
        equivalents: Verified legacy templates retaining the same date
            observation outside Article history.
        event_date: Proven appearance date to find among recorded dates.
            Each proven FA/GA appearance requires its own recorded date.

    Returns:
        Whether the expected metadata is absent. Numbered DYK, ITN, and
        OTD date fields count as recorded observations. Optional link,
        oldid, and question fields never become invented requirements.
    """
    names = {_name(name, site) for name in aliases} - {None}
    legacy = {_name(name, site) for name in equivalents} - {None}
    dates = set()
    for template in _templates(text):
        name = _name(str(template.name), site)
        if name in names:
            if field is None:
                return False
            pattern = (
                re.escape(field[:-4]) + r"(?:[1-9]\d*)?date"
                if field in {"dykdate", "itndate", "otddate"}
                else re.escape(field)
            )
            if field in {"maindateFA", "maindateGA"}:
                dates.update(
                    day
                    for parameter in template.params
                    if str(parameter.name).strip() == field
                    for day in homepage_dates(str(parameter.value))
                )
            else:
                dates.update(_template_dates(template, pattern))
        if name in legacy:
            if field == "itndate":
                dates.update(
                    day
                    for event in article_history.itntalk_events(template, 1)
                    if isinstance(day := event["date"], dt.date)
                )
            else:
                dates.update(
                    _template_dates(
                        template,
                        r"date(?:[1-9]\d*)?",
                        legacy=True,
                    ),
                )
    if event_date is None:
        return not dates
    return event_date not in dates


def _template_dates(
    template: Template,
    pattern: str,
    *,
    legacy: bool = False,
) -> set[dt.date]:
    """Parse complete dates from documented parameter names and pairs.

    Returns:
        Explicit dates without supplying absent calendar components.
    """
    parameters = {
        str(parameter.name).strip(): parameter.value.strip_code().strip()
        for parameter in template.params
    }
    values = [
        value
        for key, value in parameters.items()
        if re.fullmatch(pattern, key)
    ]
    if legacy:
        # Legacy templates accept dates split across positional pairs.
        values.extend(
            parameters.get(str(first), "") + parameters.get(str(first + 1), "")
            for first in (1, 3, 5, 7, 9)
        )
    return {
        day
        for value in values
        if (day := parse_complete_date(value)) is not None
    }


def _source(read: WikiReader, title: str) -> tuple[str, Evidence]:
    """Read source text and retain its actual saved revision link.

    Returns:
        Current source content and evidence without invented timestamps.
    """
    text = read(title)
    return text, source_evidence(read, title)


def _observations(
    site: BaseSite,
    titles: Iterable[str],
) -> dict[str, _Observation]:
    """Batch current article and talk content with exact revision times.

    Returns:
        Available observations; absent pages are not empty observations.
    """
    result = {}
    for page in read_current_pages(site, titles):
        revision = page.revision
        if revision is None or page.redirect:
            continue
        result[page.title] = _Observation(
            Evidence(
                page.title,
                "https://zh.wikipedia.org/w/index.php?oldid="
                f"{revision.revision_id}",
                revision.revision_id,
                revision.timestamp.isoformat(),
            ),
            revision.text,
            revision.page_id,
        )
    return result


def _members(membership: pl.DataFrame) -> pl.DataFrame:
    """Select complete article identities using column operations.

    Returns:
        Unique mainspace identities and original assessment strings.
    """
    return (
        membership
        .filter(pl.col("page_namespace") == 0)
        .with_columns(
            pl.col("full_title").alias("title"),
            pl.col("pa_class", "pa_importance").cast(pl.String),
        )
        .unique(subset="page_id", keep="none")
    )


def _nomination_expectations(
    read: WikiReader,
    members: pl.DataFrame,
    kind: str,
    saved: CommunityParse | None = None,
) -> list[_Expectation]:
    """Exclude reassessments before checking for nomination banners.

    Returns:
        Project nominations with the source revision that lists them.

    Raises:
        ValueError: A nomination lacks a usable article title.
    """
    text, source = _source(read, COMMUNITY_SOURCES[kind])
    if saved is not None and source.revision == saved[0]:
        rows = saved[1]
    else:
        rows = reviews.community_reviews(
            text,
            kind,
            url=partial(page_url, read.site),
        )
    titles = []
    for row in rows:
        title = row["title"]
        if not isinstance(title, str) or not title:
            message = "A nomination is missing its article title."
            raise ValueError(message)
        titles.append(title)
    read.resolve_many(titles)
    candidates = (
        pl
        .DataFrame(
            {
                "title": [read.resolve(title) for title in titles],
                "board_kind": [row["board_kind"] for row in rows],
            },
            schema={"title": pl.String, "board_kind": pl.String},
        )
        .join(members.select("title"), on="title", how="semi")
        .unique()
        .with_columns(pl.lit(kind).alias("review_type"))
    )
    nominations = reviews.with_activity_kinds(
        read.site, candidates, members
    ).filter(pl.col("activity_kind").is_null())
    return [
        _Expectation(
            title,
            kind,
            "nomination_banner",
            _NOMINATIONS[kind],
            source,
        )
        for title in nominations["title"].unique()
    ]


def good_report_appearances(
    text: str, through: dt.date, *, revision: int | None = None
) -> pl.DataFrame:
    """Read proven GA displays from the audited generated report table.

    Args:
        text: Successfully read GA homepage display report.
        through: Latest actual UTC display date permitted.
        revision: Public GA report revision selected in this cycle.

    Returns:
        Article titles and observed display dates. Never-displayed and
        future scheduled rows are excluded even when a counter is set.
    """
    values = homepage.parsed_titles(
        GOOD_REPORT + ":displays-1", revision, text, _good_report_pairs
    )
    return (
        pl
        .DataFrame(
            {"title": values[::2], "date": values[1::2]},
            schema={"title": pl.String, "date": pl.String},
        )
        .filter(pl.col("date") <= through.isoformat())
        .unique()
    )


def _good_report_pairs(text: str) -> list[str]:
    """Extract GA pairs independently of today's display cutoff.

    Returns:
        Alternating article links and their display dates.

    Raises:
        ValueError: The generated table format cannot be fully verified.
    """
    rows = []
    if not all(
        label in text for label in ("上次展示時間", "次數", "簡介頁面")
    ):
        message = "The GA display report header is unrecognized."
        raise ValueError(message)
    parsed = 0
    for line in text.splitlines():
        if not re.match(r"^\|\s*\d+\s*\|\|", line):
            continue
        cells = line.split("||")
        if (
            len(cells) != _GOOD_REPORT_COLUMNS
            or not cells[4].strip().isdecimal()
        ):
            message = "A GA display report row is incomplete."
            raise ValueError(message)
        links = mwparserfromhell.parse(cells[1]).filter_wikilinks()
        if len(links) != 1:
            message = "A GA display report subject is ambiguous."
            raise ValueError(message)
        parsed += 1
        if int(cells[4].strip()) == 0:
            continue
        dates = re.findall(r"(\d{4})年(\d{1,2})月(\d{1,2})日", cells[3])
        if not dates or len(set(dates)) != 1:
            message = "A GA display report appearance has no exact date."
            raise ValueError(message)
        day = dt.date(*(int(value) for value in dates[0]))
        rows.extend((str(links[0].title).strip(), day.isoformat()))
    if not parsed:
        message = "The GA display report contains no verified rows."
        raise ValueError(message)
    return rows


def _good_expectations(
    read: WikiReader,
    members: pl.DataFrame,
    now: dt.datetime,
) -> list[_Expectation]:
    """Associate past GA displays with project identities.

    Returns:
        Missing-field candidates carrying the exact report revision.
    """
    text, source = _source(read, GOOD_REPORT)
    appearances = good_report_appearances(
        text, now.date(), revision=source.revision
    )
    read.resolve_many(appearances["title"])
    appearances = appearances.with_columns(
        pl.Series(
            "title",
            [read.resolve(title) for title in appearances["title"]],
            dtype=pl.String,
        ),
    ).join(members.select("title"), on="title", how="semi")
    return [
        _Expectation(
            title,
            "homepage_good",
            "homepage_history",
            "Article history",
            source,
            "maindateGA",
            day,
        )
        for title, day in appearances.iter_rows()
    ]


def _daily_expectations(
    read: WikiReader,
    members: pl.DataFrame,
    section: str,
    start: dt.date,
    end: dt.date,
) -> list[_Expectation]:
    """Retain daily display sources alongside existing subject parsing.

    Returns:
        Featured or anniversary facts with exact source revisions.
    """
    evidence = {}

    def at(title: str, before: dt.datetime) -> str:
        """Capture the same source revision used by a daily parser.

        Returns:
            Historical text read by the shared homepage collector.
        """
        text = read.at(title, before)
        evidence[(before.date() - dt.timedelta(days=1)).isoformat()] = (
            source_evidence(read, title)
        )
        return text

    rows = getattr(homepage, "collect_" + section)(
        start,
        end,
        set(members["title"]),
        read,
        resolve=read.resolve,
        resolve_many=read.resolve_many,
        read_at=at,
        url=partial(page_url, read.site),
    )
    return [
        _Expectation(
            row["title"],
            "homepage_" + section,
            "homepage_history",
            "Article history",
            evidence[row["date"]],
            _HISTORY_FIELDS[section],
            row["date"],
        )
        for row in rows
    ]


def _archive_expectations(
    archive: pl.DataFrame,
    members: pl.DataFrame,
    section: str,
) -> list[_Expectation]:
    """Match wiki-wide archived identities to current project members.

    Returns:
        Every proven archived display with its exact source revision.
    """
    selected = (
        archive
        .filter(pl.col("field") == _HISTORY_FIELDS[section])
        .drop("title")
        .join(members.select("page_id", "title"), on="page_id", how="inner")
    )
    return [
        _Expectation(
            row["title"],
            "homepage_" + section,
            "homepage_history",
            "Article history",
            Evidence(
                row["source_title"],
                "https://zh.wikipedia.org/w/index.php?oldid="
                + str(row["source_revision"]),
                row["source_revision"],
                row["source_timestamp"].isoformat(),
            ),
            row["field"],
            row["date"].isoformat(),
        )
        for row in selected.iter_rows(named=True)
    ]


def _timeline_expectations(
    read: WikiReader,
    members: pl.DataFrame,
    section: str,
    start: dt.date,
    end: dt.date,
) -> list[_Expectation]:
    """Use actual DYK or ITN revision timelines as appearance evidence.

    Returns:
        Proven appearance starts, excluding unknown carried-in starts.

    Raises:
        ValueError: A source history or exact source proof is absent.
    """
    ledger = []

    def history(title: str, begin: dt.date, stop: dt.date) -> list[dict]:
        """Retain the revisions used by the existing display parser.

        Returns:
            Original complete source history, including its baseline.
        """
        revisions = read.history(title, begin, stop)
        ledger.extend((title, revision) for revision in revisions)
        return revisions

    rows = getattr(homepage, "collect_" + section)(
        start,
        end,
        set(members["title"]),
        read,
        resolve=read.resolve,
        resolve_many=read.resolve_many,
        history=history,
        url=partial(page_url, read.site),
        **({"separate_sources": True} if section == "news" else {}),
    )
    revisions = {}
    # Only the final revision at a given second has a display interval.
    for title, revision in ledger:
        stamp = revision["timestamp"].replace(microsecond=0)
        revisions[title, stamp] = revision
    sources = {}
    starts = {
        dt.datetime.fromisoformat(row["appeared_at"])
        for row in rows
        if row.get("date_kind") == "appearance"
    }
    for (title, stamp), revision in revisions.items():
        if stamp not in starts:
            continue
        for linked in homepage.bulletin_subjects(title, revision):
            candidate = homepage._title(linked)  # ruff: ignore[private-member-access]
            subject = homepage._title(read.resolve(candidate))  # ruff: ignore[private-member-access]
            sources.setdefault(
                (subject, stamp),
                (
                    Evidence(
                        title,
                        f"https://zh.wikipedia.org/w/index.php?oldid={revision['revision']}",
                        revision["revision"],
                        stamp.isoformat(),
                    ),
                    linked,
                    revision["text"],
                ),
            )
    expectations = []
    for row in rows:
        if row.get("date_kind") != "appearance":
            continue
        proof = sources.get((
            row["title"],
            dt.datetime.fromisoformat(row["appeared_at"]),
        ))
        if proof is None:
            message = "Homepage appearance has no exact source revision."
            raise ValueError(message)
        source, linked, text = proof
        expectations.append(
            _Expectation(
                row["title"],
                "homepage_" + section,
                "homepage_history",
                "Article history",
                source,
                _HISTORY_FIELDS[section],
                row["date"],
                entry=extract_dyk_entry(text, title=linked, site=read.site)
                if section == "dyk"
                else None,
                link=f"Special:PermanentLink/{source.revision}"
                if section == "news" and source.revision
                else None,
            ),
        )
    return expectations


def _appearance_rows(
    expectations: list[_Expectation],
    members: pl.DataFrame,
    now: dt.datetime,
) -> pl.DataFrame:
    """Attach stable project IDs to independently observed displays.

    Returns:
        Typed canonical appearance facts before any defect filtering.
    """
    rows = [
        {
            "wiki": "zhwiki",
            "title": item.title,
            "field": item.field,
            "source_kind": "homepage",
            "date": dt.date.fromisoformat(item.event_date),
            "source_title": item.source.title,
            "source_url": item.source.url,
            "source_revision": item.source.revision,
            "source_timestamp": dt.datetime.fromisoformat(
                item.source.timestamp,
            )
            if item.source.timestamp
            else None,
            "observed_at": now,
            "entry": item.entry,
            "article_revision": item.article_revision,
            "link": item.link,
        }
        for item in expectations
        if item.kind == "homepage_history" and item.event_date
    ]
    if not rows:
        return pl.DataFrame(schema=homepage_data.SCHEMA)
    return (
        pl
        .DataFrame(
            rows,
            schema={
                name: dtype
                for name, dtype in homepage_data.SCHEMA.items()
                if name != "page_id"
            },
        )
        .join(
            members.select("title", "page_id"),
            on="title",
            how="inner",
            validate="m:1",
        )
        .select(list(homepage_data.SCHEMA))
        .unique(subset=["wiki", "page_id", "field", "date", "source_url"])
    )


def _retained_expectations(
    appearances: pl.DataFrame,
    members: pl.DataFrame,
    check_id: str,
) -> list[_Expectation]:
    """Reuse all retained dates with current titles joined by page ID.

    Returns:
        One latest proof per date for the selected homepage check.
    """
    selected = (
        appearances
        .filter(
            pl.col("field") == _HOMEPAGE_CHECKS[check_id],
            pl.col("source_kind") == "homepage",
            pl.col("source_title") != homepage_data.RECENT_DEATHS,
        )
        .drop("title")
        .join(
            members.select("page_id", "title"),
            on="page_id",
            how="inner",
            validate="m:1",
        )
        .sort("observed_at", "source_revision", nulls_last=False)
        .unique(subset=["page_id", "field", "date"], keep="last")
        .sort("date", "title")
    )
    return [
        _Expectation(
            row["title"],
            check_id,
            "homepage_history",
            "Article history",
            Evidence(
                row["source_title"],
                row["source_url"],
                row["source_revision"],
                row["source_timestamp"].isoformat()
                if row["source_timestamp"]
                else None,
            ),
            row["field"],
            row["date"].isoformat(),
            row["entry"],
            row["article_revision"],
            row["link"],
        )
        for row in selected.iter_rows(named=True)
    ]


def _known_head(
    context: _Checks,
    member: dict,
    target: str,
    rule: str,
    *,
    talk: bool,
) -> tuple[Evidence, bool] | None:
    """Bind a prior decision directly to a verified public Replica head.

    Returns:
        Exact evidence and measurement or none when a read is required.
    """
    prefix = "talk" if talk else "page"
    page = member.get("talk_page_id" if talk else "page_id")
    revision = member.get(prefix + "_revision")
    stamp = member.get(prefix + "_rev_timestamp")
    if not isinstance(page, int) or not isinstance(revision, int):
        return None
    if (
        not isinstance(stamp, dt.datetime)
        or member.get(prefix + "_deleted") is None
        or member.get(prefix + "_is_redirect") != 0
        or not _visible(member, talk=talk)
    ):
        return None
    decision = context.metadata.known((page, revision, rule))
    if decision is None:
        return None
    evidence = Evidence(
        target,
        f"https://zh.wikipedia.org/w/index.php?oldid={revision}",
        revision,
        stamp.isoformat(),
    )
    return evidence, decision


def _checked_metadata(
    context: _Checks,
    selected: pl.DataFrame,
    expectations: list[_Expectation],
    equivalents: tuple[str, ...],
) -> Iterator[tuple[dict, _Expectation, Evidence, bool]]:
    """Read only unmatched public heads, measuring one batch at a time.

    Yields:
        Current member, expected fact, checked source and missing flag.
    """
    for batch in batched(
        selected.iter_rows(named=True), _CHECK_BATCH, strict=False
    ):
        if context.yielding():
            break
        pending = []
        for member in batch:
            item = expectations[member["_index"]]
            talk = item.kind != "award_template"
            if not _visible(member, talk=talk):
                continue
            target = (
                talk_page(Page(context.read.site, member["title"])).title()
                if talk
                else member["title"]
            )
            rule = signature(
                "metadata:1",
                context.revisions[item.template],
                context.revisions.get(
                    "DYKtalk" if item.check_id == "homepage_dyk" else "ITNtalk"
                )
                if equivalents
                else None,
                sorted(context.aliases[item.template]),
                sorted(equivalents),
                item.field,
                item.event_date,
            )
            known = _known_head(context, member, target, rule, talk=talk)
            if known is None:
                pending.append((member, item, target, rule, talk))
            else:
                yield member, item, *known
        context.observe(row[2] for row in pending)
        for member, item, target, rule, talk in pending:
            observation = context.observations.get(target)
            if not _matches(observation, member, talk=talk):
                continue
            key = observation.key(rule)
            missing = context.metadata.known(key) if key is not None else None
            if missing is None:
                missing = missing_metadata(
                    observation.text,
                    context.aliases[item.template],
                    site=context.read.site,
                    field=item.field,
                    equivalents=equivalents,
                    event_date=dt.date.fromisoformat(item.event_date)
                    if item.event_date
                    else None,
                )
                if key is not None:
                    context.metadata.current[key] = missing
            yield member, item, observation.evidence, missing


def _check(
    context: _Checks,
    expectations: list[_Expectation],
    check_id: str,
) -> tuple[list[dict], dict]:
    """Check successfully read pages against source-backed expectations.

    Returns:
        Findings and an independent check availability outcome.
    """
    read, members, now = context.read, context.members, context.now
    findings = []
    for name in {item.template for item in expectations}:
        context.aliases_for(name)
    equivalents = ()
    if check_id in {"homepage_dyk", "homepage_news"} and expectations:
        equivalents = context.aliases_for(
            "DYKtalk" if check_id == "homepage_dyk" else "ITNtalk",
        )
    selected = pl.DataFrame(
        {
            "title": [item.title for item in expectations],
            "_index": list(range(len(expectations))),
        },
        schema={"title": pl.String, "_index": pl.Int64},
    ).join(
        members,
        on="title",
        how="inner",
        validate="m:1",
    )
    checked = 0
    for member, item, evidence, missing in _checked_metadata(
        context, selected, expectations, equivalents
    ):
        checked += 1
        if not missing:
            continue
        findings.append(
            issue(
                site=read.site,
                kind=item.kind,
                check_id=item.check_id,
                title=item.title,
                page_id=member["page_id"],
                source=item.source,
                checked=evidence,
                observed_at=now.isoformat(),
                expected_template=item.template,
                expected_field=item.field,
                event_date=item.event_date,
                assessment_class=member["pa_class"],
                assessment_importance=member["pa_importance"],
            ),
        )
    return findings, {
        "check_id": check_id,
        "status": "complete"
        if checked == len(expectations)
        else "unavailable",
        "checked_count": checked,
        "issue_count": len(findings),
    }


def _quality_history_grades(
    text: str,
    aliases: tuple[str, ...],
    site: BaseSite,
) -> set[str] | None:
    """Read successful grades from one unambiguous literal history.

    Returns:
        Recorded added grades, including undated actions. Missing
        history returns an empty set; malformed or ambiguous active
        markup returns none rather than establishing a missing action.
    """
    code = mwparserfromhell.parse(text)
    for tag in reversed(code.filter_tags()):
        if str(tag.tag).strip().casefold() in _QUOTED_TAGS:
            code.remove(tag)
    if any(
        isinstance(node, Text) and ("{{" in str(node) or "}}" in str(node))
        for node in code.nodes
    ):
        return None
    names = {_name(name, site) for name in aliases} - {None}
    histories = [
        template
        for template in code.filter_templates()
        if _name(str(template.name), site) in names
    ]
    if len(histories) > 1:
        return None
    if not histories:
        return set()
    events = article_history.extract_events(
        str(histories[0]),
        site,
        aliases,
        (),
    )
    return {
        grade
        for event in events
        if event["kind"] == "quality"
        and event["action"] == "added"
        and isinstance(grade := event["grade"], str)
    }


def _quality_match(
    context: _Checks, observation: _Observation, rule: str, grade: str
) -> bool | None:
    """Evaluate a grade against one verified article-history source.

    Returns:
        The saved decision or none for unverified or malformed source.
    """
    key = observation.key(rule)
    known = context.metadata.known(key) if key is not None else None
    if known is not None:
        return known
    try:
        grades = _quality_history_grades(
            observation.text,
            context.aliases["Article history"],
            context.read.site,
        )
    except Exception:
        _LOGGER.warning(
            "Project quality history parse unavailable: %s",
            observation.evidence.title,
            exc_info=True,
        )
        return None
    if grades is None:
        return None
    matched = grade in grades
    if key is not None:
        context.metadata.current[key] = matched
    return matched


def _quality_results(
    context: _Checks, candidates: pl.DataFrame, aliases: tuple[str, ...]
) -> Iterator[tuple[dict, Evidence, str, bool]]:
    """Validate grade checks against the current public heads.

    Yields:
        Member, exact checked source, action and successful grade match.
    """
    rules = {
        grade: signature(
            "quality-history:1",
            context.revisions["Article history"],
            sorted(aliases),
            grade,
        )
        for grade, _ in _PROJECT_ACTIONS.values()
    }
    for batch in batched(
        candidates.iter_rows(named=True), _CHECK_BATCH, strict=False
    ):
        if context.yielding():
            return
        pending = []
        for member in batch:
            if not _visible(member, talk=True):
                continue
            talk = talk_page(Page(context.read.site, member["title"])).title()
            grade, action = _PROJECT_ACTIONS[member["_grade"]]
            known = _known_head(context, member, talk, rules[grade], talk=True)
            if known is None:
                pending.append((member, talk, grade, action))
            else:
                evidence, matched = known
                yield member, evidence, action, matched
        context.observe(row[1] for row in pending)
        for member, talk, grade, action in pending:
            observation = context.observations.get(talk)
            if not _matches(observation, member, talk=True):
                continue
            matched = _quality_match(context, observation, rules[grade], grade)
            if matched is not None:
                yield member, observation.evidence, action, matched


def _quality_history_check(
    context: _Checks,
) -> tuple[list[dict], dict]:
    """Check current project grades against successful history actions.

    Returns:
        Findings and independent coverage. Only current nonredirect
        A, AL and Bplus articles participate; both A classes use WAR.
        Source failures and ambiguous markup remain unavailable.
    """
    profile = assessment_profile(context.read.site.dbName(), "电子游戏")
    candidates = context.members.with_columns(
        profile.expression("pa_class", "class", preserve_unknown=False).alias(
            "_grade",
        ),
    ).filter(pl.col("_grade").is_in(_PROJECT_ACTIONS))
    outcome = {
        "check_id": "quality_history",
        "status": "complete",
        "checked_count": 0,
        "issue_count": 0,
    }
    if candidates.is_empty():
        return [], outcome
    if "page_is_redirect" not in candidates.columns:
        return [], {**outcome, "status": "unavailable"}
    unknown_redirects = candidates["page_is_redirect"].null_count() > 0
    candidates = candidates.filter(pl.col("page_is_redirect") == 0)
    outcome["status"] = "unavailable" if unknown_redirects else "complete"
    if candidates.is_empty():
        return [], outcome
    try:
        aliases = context.aliases_for("Article history")
        if not aliases:
            return [], {**outcome, "status": "unavailable"}
        results = list(_quality_results(context, candidates, aliases))
    except Exception:
        _LOGGER.warning(
            "Project quality history source unavailable.",
            exc_info=True,
        )
        return [], {**outcome, "status": "unavailable"}
    findings = []
    for member, evidence, action, matched in results:
        outcome["checked_count"] += 1
        if not matched:
            findings.append(
                issue(
                    site=context.read.site,
                    kind="quality_history",
                    check_id="quality_history",
                    title=member["title"],
                    page_id=member["page_id"],
                    source=assessment_evidence(member, context.read.site),
                    checked=evidence,
                    observed_at=context.now.isoformat(),
                    expected_template="Article history",
                    expected_field=action,
                    assessment_class=member["pa_class"],
                    assessment_importance=member["pa_importance"],
                ),
            )
    if outcome["checked_count"] != candidates.height:
        outcome["status"] = "unavailable"
    outcome["issue_count"] = len(findings)
    return findings, outcome


def _recent_death_days(appearances: pl.DataFrame) -> pl.DataFrame:
    """Select article dates attested only by the recent deaths slot.

    Returns:
        Protected notice dates, excluding independently proven news.
    """
    return (
        appearances
        .filter(
            pl.col("field") == "itndate",
            pl.col("source_kind") == "homepage",
        )
        .group_by("page_id", "date")
        .agg(
            (pl.col("source_title") == homepage_data.RECENT_DEATHS)
            .all()
            .alias("recent_death")
        )
        .filter("recent_death")
        .select("page_id", "date")
    )


def _migration_candidates(
    context: _Checks, protected: pl.DataFrame
) -> pl.DataFrame:
    """Select retained notices without scanning every talk page.

    Returns:
        Current members with DYK history or standalone ITN notices.
    """
    identities = (
        context.history
        .select("page_id", "events")
        .explode("events", empty_as_null=False)
        .unnest("events")
        .filter(
            (pl.col("kind") == "dyk")
            | (
                (pl.col("kind") == "news")
                & pl.col("parameter").str.starts_with("itntalk")
            ),
        )
        .join(
            protected.with_columns(kind=pl.lit("news")),
            on=["page_id", "date", "kind"],
            how="anti",
        )
        .select("page_id")
        .unique()
    )
    return context.members.join(identities, on="page_id", how="semi")


def _appearance_record(row: dict) -> dict[str, object]:
    """Prepare JSON-safe provenance for one retained appearance proof.

    Returns:
        Date, field, exact source and independently known companions.
    """
    return {
        name: value.isoformat()
        if isinstance(value, (dt.date, dt.datetime))
        else value
        for name, value in row.items()
        if name not in {"wiki", "page_id", "title"}
    }


def _talk_snapshot(
    context: _Checks,
    member: dict,
    observation: _Observation,
    existing: set[tuple],
    contract: str,
) -> dict | None:
    """Prepare actual checked talk metadata without synthetic revisions.

    Returns:
        A complete parsed snapshot, or none when its page ID is unknown.
    """
    if not observation.page_id or not observation.evidence.revision:
        return None
    identity = (
        member["page_id"],
        member["title"],
        observation.page_id,
        observation.evidence.revision,
        contract,
    )
    if identity in existing:
        return None
    return {
        "page_id": member["page_id"],
        "title": member["title"],
        "talk_page_id": observation.page_id,
        "revision_id": observation.evidence.revision,
        "observed_at": context.now,
        "contract": contract,
        "events": article_history.extract_events(
            observation.text,
            context.read.site,
            context.aliases["Article history"],
            context.aliases["DYKtalk"],
            context.aliases["ITNtalk"],
            article_title=member["title"],
            include_reviews=True,
        ),
    }


def _parameter_findings(
    context: _Checks,
    member: dict,
    observation: _Observation,
    suggestions: HomepageSuggestions,
    rows: list[dict],
) -> list[dict]:
    """Associate missing companions with their source proof.

    Returns:
        Verified missing hooks, dates and available notice conversions.
    """
    required = [
        key
        for key in suggestions.parameters
        if not key.endswith(("link", "oldid"))
        and key not in suggestions.copied_parameters
    ]
    if (
        not required
        and not suggestions.removable_itn_template_count
        and (
            suggestions.article_history_present
            or not suggestions.legacy_dyk_template_count
        )
    ):
        return []
    findings = []
    for key in required or ["Article history"]:
        appearance = suggestions.parameter_appearances.get(key)
        proof = next(
            (
                row
                for row in rows
                if appearance is not None
                and row["field"] == appearance.field
                and row["date"] == appearance.date
                and row["source_kind"] == "homepage"
                and (
                    not key.endswith("entry")
                    or row["entry"] == appearance.entry
                )
                and (
                    not key.endswith("oldid")
                    or row["article_revision"] == appearance.article_revision
                )
            ),
            None,
        )
        source = (
            Evidence(
                proof["source_title"],
                proof["source_url"],
                proof["source_revision"],
                proof["source_timestamp"].isoformat()
                if proof["source_timestamp"]
                else None,
            )
            if proof
            else observation.evidence
        )
        findings.append(
            issue(
                site=context.read.site,
                kind="homepage_history",
                check_id="homepage_parameters",
                title=member["title"],
                page_id=member["page_id"],
                source=source,
                checked=observation.evidence,
                observed_at=context.now.isoformat(),
                expected_template="Article history",
                expected_field=key,
                event_date=appearance.date.isoformat() if appearance else None,
                assessment_class=member["pa_class"],
                assessment_importance=member["pa_importance"],
            ),
        )
    return findings


def _talk_appearance_rows(
    context: _Checks,
    member: dict,
    observation: _Observation,
    appearances: tuple[HomepageAppearance, ...],
) -> list[dict]:
    """Retain talk assertions separately from verified display sources.

    Returns:
        Actual checked-page provenance for every parsed date and hook.
    """
    rows = [
        {
            "wiki": "zhwiki",
            "page_id": member["page_id"],
            "title": member["title"],
            "field": appearance.field,
            "source_kind": "talk",
            "date": appearance.date,
            "source_title": observation.evidence.title,
            "source_url": observation.evidence.url,
            "source_revision": observation.evidence.revision,
            "source_timestamp": dt.datetime.fromisoformat(
                observation.evidence.timestamp,
            )
            if observation.evidence.timestamp
            else None,
            "observed_at": context.now,
            "entry": appearance.entry,
            "article_revision": appearance.article_revision,
            "link": appearance.link,
        }
        for appearance in appearances
    ]
    if not rows:
        return []
    companions = ("entry", "article_revision", "link")
    return (
        pl
        .DataFrame(rows, schema=homepage_data.SCHEMA)
        .group_by(
            [name for name in homepage_data.SCHEMA if name not in companions],
            maintain_order=True,
        )
        .agg(
            pl
            .when(pl.col(name).drop_nulls().n_unique() <= 1)
            .then(pl.col(name).drop_nulls().first())
            .otherwise(None)
            .alias(name)
            for name in companions
        )
        .select(list(homepage_data.SCHEMA))
        .to_dicts()
    )


def _withhold_ambiguous_suggestions(
    context: _Checks,
    observation: _Observation,
    conflict: AmbiguousArticleHistoryError,
    findings: list[dict],
    rows: list[dict],
) -> None:
    """Retain findings while explicitly withholding unsafe repairs.

    Related homepage checks remain unavailable until a unique template
    destination can be verified. Other article checks can still finish.
    """
    _LOGGER.warning(
        "Withheld homepage parameter suggestions for %s "
        "(talk_revision=%s): %s active Article history templates.",
        observation.evidence.title,
        observation.evidence.revision,
        conflict.template_count,
    )
    context.unavailable_checks.update(
        check_id
        for check_id, date_field in _HOMEPAGE_CHECKS.items()
        if any(row["field"] == date_field for row in rows)
    )
    context.unavailable_checks.update(
        finding["check_id"] for finding in findings
    )
    for finding in findings:
        finding.update(
            suggested_parameters={},
            suggested_parameters_available=False,
            article_history_present=True,
            removable_dyk_template_count=0,
            obsolete_parameters=[],
        )


def _retain_section0_repair(  # ruff: ignore[too-many-arguments] - Combine plans for one checked revision.
    context: _Checks,
    member: dict,
    observation: _Observation,
    suggestions: HomepageSuggestions | None,
    findings: list[dict],
    *,
    banner_plan: dict | None = None,
) -> None:
    """Retain one checked lead and share its finding reference."""
    if (
        not findings
        or len(context.repair_inputs) >= MAX_REPAIR_INPUTS
        or not _matches(observation, member, talk=True)
    ):
        return
    history_plan = (
        prepare_section0_repair(
            observation.text,
            suggestions,
            aliases=context.aliases["Article history"],
            legacy_dyk_aliases=context.aliases["DYKtalk"],
            legacy_itn_aliases=context.aliases.get("ITNtalk", ()),
            site=context.read.site,
            banner_aliases=context.aliases,
        )
        if suggestions is not None
        and any(finding["kind"] == "homepage_history" for finding in findings)
        else None
    )
    facts = history_plan or banner_plan
    if facts is None:
        return
    if history_plan is not None and banner_plan is not None:
        facts = {
            **history_plan,
            "banner_parameter_edits": banner_plan["banner_parameter_edits"],
        }
    evidence = observation.evidence
    record = {
        "page_id": member["page_id"],
        "talk_page_id": observation.page_id,
        "title": evidence.title,
        "revision_id": evidence.revision,
        "timestamp": evidence.timestamp,
        **facts,
    }
    record["id"] = repair_identity(record)
    size = len(json.dumps({record["id"]: record}, ensure_ascii=False).encode())
    if (
        not valid_repair_input(record)
        or context.repair_input_bytes + size > MAX_REPAIR_INPUT_BYTES - 1024
    ):
        return
    linked = [
        finding
        for finding in findings
        if finding["checked_title"] == evidence.title
        and finding["checked_revision"] == evidence.revision
        and finding["checked_timestamp"] == evidence.timestamp
        and (
            history_plan is not None or finding["kind"] == "banner_parameters"
        )
    ]
    if not linked:
        return
    context.repair_inputs[record["id"]] = record
    context.repair_input_bytes += size
    for finding in linked:
        finding["repair_id"] = record["id"]


def _banner_rule(context: _Checks) -> str:
    """Identify the audited banner parser and its resolved aliases.

    Returns:
        The same rule for all project talk pages in this cycle.
    """
    return signature(
        "banner-parameters:1",
        _BANNER_TEMPLATE_REVISION,
        sorted(context.aliases_for(VIDEO_GAMES_BANNER)),
        sorted(context.aliases_for(BANNER_SHELL)),
        context.revisions[VIDEO_GAMES_BANNER],
        context.revisions[BANNER_SHELL],
    )


def _banner_candidates(
    context: _Checks, rule: str
) -> tuple[pl.DataFrame, bool]:
    """Resume a bounded pass through the public Replica talk heads.

    Returns:
        Current positive matches and the next batch of unevaluated
        revisions. A prior negative needs neither a body nor a parse.
        Partial coverage remains explicit until the backlog clears.
    """
    members = context.members
    if members.is_empty():
        return members, True
    if not {"talk_page_id", "talk_revision"} <= set(members.columns):
        return members.head(0), False
    available = members.filter(pl.col("talk_page_id").is_not_null())
    if "talk_is_redirect" in members.columns:
        available = available.filter(pl.col("talk_is_redirect") == 0)
    if "talk_deleted" in members.columns:
        visible = available.filter(pl.col("talk_deleted").and_(1) == 0)
    else:
        visible = available
    visible = visible.filter(pl.col("talk_revision") > 0)
    matches = []
    pending = []
    for page_id, revision in visible.select(
        "talk_page_id", "talk_revision"
    ).iter_rows():
        key = page_id, revision, rule
        value = context.metadata.current.get(
            key, context.metadata.previous.get(key)
        )
        if value is None:
            pending.append(page_id)
        elif value:
            matches.append(page_id)
        else:
            context.metadata.current[key] = False
    selected = [*matches, *pending[:_BANNER_BATCH]]
    return (
        visible.filter(pl.col("talk_page_id").is_in(selected)),
        visible.height == available.height and len(pending) <= _BANNER_BATCH,
    )


def _banner_parameter_finding(
    context: _Checks,
    member: dict,
    observation: _Observation,
    banner_plan: dict,
) -> dict:
    """Describe parameter changes and the checked talk revision.

    Returns:
        One finding for all changed keys on this talk page.
    """
    revision = (
        context.revisions.get(VIDEO_GAMES_BANNER) or _BANNER_TEMPLATE_REVISION
    )
    names = {
        f"{edit['name']} → {edit['replacement']}"
        if edit["replacement"]
        else " ".join(edit["name"].split()) or "1="
        for edit in banner_plan["banner_parameter_edits"]
    }
    return issue(
        site=context.read.site,
        kind="banner_parameters",
        check_id="banner_parameters",
        title=member["title"],
        page_id=member["page_id"],
        source=Evidence(
            "Template:" + VIDEO_GAMES_BANNER,
            f"https://zh.wikipedia.org/w/index.php?oldid={revision}",
            revision,
            None,
        ),
        checked=observation.evidence,
        observed_at=context.now.isoformat(),
        expected_template=VIDEO_GAMES_BANNER,
        expected_field=", ".join(sorted(names))[:1000],
        assessment_class=member["pa_class"],
        assessment_importance=member["pa_importance"],
    )


def _repair_candidates(
    context: _Checks,
    homepage: pl.DataFrame,
    additional: pl.DataFrame,
) -> Iterator[dict]:
    """Read and process one bounded repair batch before fetching more.

    Yields:
        Members whose public talk revisions may need a suggestion.

    Raises:
        Error: A homepage talk-page read failed at the source.
        OSError: A homepage talk-page read could not reach the source.
        RuntimeError: A homepage talk-page response omitted evidence.
    """
    site = context.read.site
    for members in (homepage, additional):
        for batch in batched(
            members.iter_rows(named=True), _CHECK_BATCH, strict=False
        ):
            if context.yielding():
                return
            try:
                context.observe(
                    talk_page(Page(site, row["title"])).title()
                    for row in batch
                    if _visible(row, talk=True)
                )
            except WikiError, OSError, RuntimeError:
                if members is homepage:
                    raise
                _LOGGER.warning(
                    "Could not read additional banner candidates.",
                    exc_info=True,
                )
                return
            yield from batch


def _suggestion_rule(
    rule: str,
    title: str,
    rows: list[dict],
    protected_dates: frozenset[dt.date],
) -> str:
    """Identify mutable dependencies of a suggestion for a talk head.

    Returns:
        The parser, target, display and companion evidence signature.
    """
    if protected_dates:
        rule = signature(
            rule,
            "recent-deaths",
            sorted(day.isoformat() for day in protected_dates),
        )
    return signature(
        rule,
        title,
        [
            (
                row["field"],
                row["date"].isoformat(),
                row["entry"],
                row["article_revision"],
                row["link"],
            )
            for row in rows
            if row["source_kind"] == "homepage"
        ],
    )


# Keep checks, suggestions and retention in one article transaction.
def _attach_homepage_details(  # ruff: ignore[complex-structure, too-many-branches, too-many-locals, too-many-statements]
    context: _Checks,
    items: list[dict],
    history_path: Path | None = None,
) -> tuple[dict, dict]:
    """Attach homepage suggestions and retired banner parameter repairs.

    Args:
        context: Current source reads, members and appearances.
        items: Prepared findings updated with typed manual suggestions.
        history_path: Canonical history used for migration candidates.

    Returns:
        Independent coverage results for history and banner parameters.
    """
    read, members = context.read, context.members
    existing = set(
        context.history.select(
            "page_id", "title", "talk_page_id", "revision_id", "contract"
        ).iter_rows()
    )
    protected = _recent_death_days(context.appearances)
    protected_dates = {
        page_id: frozenset(dates)
        for page_id, dates in protected
        .group_by("page_id")
        .agg("date")
        .iter_rows()
    }
    evidence = context.appearances.filter(
        pl.col("source_title") != homepage_data.RECENT_DEATHS
    ).join(
        protected.with_columns(field=pl.lit("itndate")),
        on=["page_id", "date", "field"],
        how="anti",
    )
    homepage = members.join(
        pl.concat([
            evidence.select("page_id"),
            _migration_candidates(context, protected).select("page_id"),
        ]).unique(),
        on="page_id",
        how="semi",
    )
    banner_rule = "" if members.is_empty() else _banner_rule(context)
    additional, banner_complete = _banner_candidates(context, banner_rule)
    additional = additional.join(
        homepage.select("page_id"), on="page_id", how="anti"
    )
    homepage_ids = set(homepage["page_id"])
    if homepage_ids or not additional.is_empty():
        names = (
            (
                "Article history",
                "DYKtalk",
                "ITNtalk",
                "DYKEntry/archive",
                *HISTORY_BANNER_TEMPLATES,
            )
            if homepage_ids
            else (VIDEO_GAMES_BANNER, BANNER_SHELL)
        )
        for name in names:
            context.aliases_for(name)
    grouped = dict(
        evidence
        .sort("date", "observed_at", descending=[True, True])
        .group_by("page_id", maintain_order=True)
        .agg(pl.struct(pl.exclude("page_id")).alias("appearances"))
        .iter_rows(),
    )
    contract = (
        parser_contract(
            tuple(
                context.aliases_for(name)
                for name in ("Article history", "DYKtalk", "ITNtalk")
            ),
            site=context.read.site,
        )
        if homepage_ids
        else ""
    )
    history_rule = signature(
        "homepage-suggestions:1",
        contract,
        context.revisions.get("DYKEntry/archive"),
        {
            name: sorted(context.aliases[name])
            for name in (
                "Article history",
                "DYKtalk",
                "ITNtalk",
                "DYKEntry/archive",
            )
            if name in context.aliases
        },
    )
    homepage_findings: dict[int, list[dict]] = {}
    for finding in items:
        if finding["kind"] == "homepage_history":
            homepage_findings.setdefault(finding["page_id"], []).append(
                finding
            )
    covered = []
    for member in homepage.iter_rows(named=True):
        page_id, title = member["page_id"], member["title"]
        talk = member.get("talk_page_id")
        revision = member.get("talk_revision")
        if not isinstance(talk, int) or not isinstance(revision, int):
            continue
        if (
            page_id not in homepage_findings
            and (page_id, title, talk, revision, contract) in existing
            and context.metadata.current.get((talk, revision, banner_rule))
            is False
            and context.metadata.known((
                talk,
                revision,
                _suggestion_rule(
                    history_rule,
                    title,
                    grouped.get(page_id, []),
                    protected_dates.get(page_id, frozenset()),
                ),
            ))
        ):
            covered.append(page_id)
    pending = homepage.filter(~pl.col("page_id").is_in(covered))
    recorded = []
    talk_snapshots = []
    checked = len(covered)
    banner_checked = banner_count = 0
    original_count = len(items)
    for member in _repair_candidates(context, pending, additional):
        page_id, title = member["page_id"], member["title"]
        observation = context.observations.get(
            talk_page(Page(read.site, title)).title(),
        )
        if not _matches(observation, member, talk=True):
            continue
        banner_checked += 1
        banner_key = observation.key(banner_rule)
        banner_plan = None
        if (
            banner_key is None
            or context.metadata.known(banner_key) is not False
        ):
            banner_plan = prepare_banner_parameter_repair(
                observation.text,
                site=read.site,
                aliases=context.aliases,
            )
            if banner_key is not None:
                context.metadata.current[banner_key] = banner_plan is not None
        banner_findings = []
        if banner_plan is not None:
            banner_findings.append(
                _banner_parameter_finding(
                    context,
                    member,
                    observation,
                    banner_plan,
                ),
            )
            items.extend(banner_findings)
            banner_count += 1
        if page_id not in homepage_ids:
            _retain_section0_repair(
                context,
                member,
                observation,
                None,
                banner_findings,
                banner_plan=banner_plan,
            )
            continue
        rows = grouped.get(page_id, [])
        protected_days = protected_dates.get(page_id, frozenset())
        appearances = [
            HomepageAppearance(
                row["field"],
                row["date"],
                row["entry"],
                row["article_revision"],
                row["link"],
            )
            for row in rows
            if row["source_kind"] == "homepage"
        ]
        snapshot = _talk_snapshot(
            context, member, observation, existing, contract
        )
        if snapshot is not None:
            talk_snapshots.append(snapshot)
        findings = homepage_findings.get(page_id, [])
        unchanged_key = observation.key(
            _suggestion_rule(history_rule, title, rows, protected_days)
        )
        if (
            not findings
            and snapshot is None
            and unchanged_key is not None
            and context.metadata.known(unchanged_key)
        ):
            checked += 1
            _retain_section0_repair(
                context,
                member,
                observation,
                None,
                banner_findings,
                banner_plan=banner_plan,
            )
            continue
        suggestions = None
        try:
            suggestions = prepare_history_suggestions(
                observation.text,
                appearances,
                aliases=context.aliases["Article history"],
                site=read.site,
                legacy_dyk_aliases=context.aliases["DYKtalk"],
                legacy_itn_aliases=context.aliases["ITNtalk"],
                protected_itn_dates=protected_days,
                article_title=title,
                dyk_archive_aliases=context.aliases["DYKEntry/archive"],
            )
        except AmbiguousArticleHistoryError as error:
            _withhold_ambiguous_suggestions(
                context,
                observation,
                error,
                findings,
                rows,
            )
            talk_appearances = error.talk_appearances
        else:
            checked += 1
            if not findings:
                findings = _parameter_findings(
                    context,
                    member,
                    observation,
                    suggestions,
                    rows,
                )
                items.extend(findings)
            if not findings and unchanged_key is not None:
                context.metadata.current[unchanged_key] = True
            for finding in findings:
                finding.update(
                    suggested_parameters=suggestions.parameters,
                    suggested_parameters_available=True,
                    article_history_present=suggestions.article_history_present,
                    legacy_dyk_template_count=suggestions.legacy_dyk_template_count,
                    removable_dyk_template_count=suggestions.removable_dyk_template_count,
                    obsolete_parameters=list(suggestions.obsolete_parameters),
                )
            talk_appearances = suggestions.talk_appearances
        _retain_section0_repair(
            context,
            member,
            observation,
            suggestions,
            [*findings, *banner_findings],
            banner_plan=banner_plan,
        )
        local_records = _talk_appearance_rows(
            context,
            member,
            observation,
            talk_appearances,
        )
        recorded.extend(local_records)
        known = {
            (row["field"], row["date"], row["source_url"]) for row in rows
        }
        for record in local_records:
            if (
                record["field"] == "itndate"
                and record["date"] in protected_days
            ):
                continue
            identity = record["field"], record["date"], record["source_url"]
            if identity not in known:
                rows.append(record)
                known.add(identity)
        if findings:
            findings[0]["appearance_history"] = [
                _appearance_record(row) for row in rows
            ]
    if recorded:
        observed = pl.DataFrame(recorded, schema=homepage_data.SCHEMA).unique()
        _retain_appearances(context, history_path, observed)
    if talk_snapshots and history_path is not None:
        history_store.merge_save(
            history_path,
            pl.DataFrame(talk_snapshots, schema=history_store.SCHEMA),
        )
    return (
        {
            "check_id": "homepage_parameters",
            "status": "complete"
            if checked == homepage.height
            else "unavailable",
            "checked_count": checked,
            "issue_count": len(items) - original_count - banner_count,
        },
        {
            "check_id": "banner_parameters",
            "status": "complete"
            if banner_complete
            and banner_checked == pending.height + additional.height
            else "unavailable",
            "checked_count": max(
                banner_checked,
                sum(
                    rule == banner_rule
                    for _, _, rule in context.metadata.current
                ),
            ),
            "issue_count": banner_count,
        },
    )


def _retain_appearances(
    context: _Checks,
    history_path: Path | None,
    observed: pl.DataFrame,
    news: homepage_data.NewsCoverage | None = None,
) -> None:
    """Commit new or corrected evidence, retaining first observation.

    A complete ITN read also reconciles removals within its own scope.
    Unchanged observations keep their original capture times.
    """
    columns = [name for name in homepage_data.SCHEMA if name != "observed_at"]
    prior = context.appearances
    if news is not None:
        prior = prior.filter(
            pl.col("field") == "itndate",
            pl.col("source_kind") == "homepage",
            pl.col("date").is_between(news.start, news.end, closed="left"),
            pl.col("page_id").is_in(list(news.page_ids)),
        )
    changed = observed.join(prior, on=columns, how="anti", nulls_equal=True)
    if changed.is_empty() and (
        news is None or observed.height == prior.height
    ):
        return
    updates = observed if news is not None else changed
    context.appearances = (
        history_store.merge_homepage(history_path, updates, news=news)
        if history_path is not None
        else homepage_data.merge(context.appearances, updates, news=news)
    )


def _display_checkpoint(
    context: _Checks, history_path: Path | None, days: int
) -> tuple[str, dt.date]:
    """Select the overlap with the last successful display observation.

    Returns:
        Scope identity and first UTC date to reconcile. A changed
        cohort, damaged archive or weekly boundary restores the full
        historical window, including verified empty intervals.
    """
    today = context.now.date()
    start = today - dt.timedelta(days=days - 1)
    scope = signature(
        "display-window:2",
        days,
        today.toordinal() // _RECONCILE_DAYS,
        frame_digest(
            context.members.select("page_id", "title").sort("page_id")
        ),
    )
    through = context.metadata.coverage.get(scope)
    if (
        history_path is not None
        and history_path.exists()
        and through is not None
        and start <= through <= today
    ):
        start = through
    return scope, start


# One pass coordinates independent checks and their source coverage.
def collect_consistency(  # ruff: ignore[complex-structure, too-many-arguments, too-many-locals, too-many-statements, too-many-branches]
    read: WikiReader,
    membership: pl.DataFrame,
    *,
    now: dt.datetime,
    days: int = 100,
    project: str = "电子游戏",
    history_path: Path | None = None,
    archive_path: Path | None = None,
) -> dict[str, object]:
    """Collect independently evidenced website maintenance findings.

    Args:
        read: Existing read-only source reader for this cycle.
        membership: Current selected project identities and assessments.
        now: Actual aware UTC acquisition time.
        days: Recent homepage window; the GA report covers its history.
        project: Exact configured project identity.
        history_path: Shared canonical article-history Parquet file,
            or none for an in-memory offline pass.
        archive_path: Wiki-wide dated FA/GA inventory, initialized from
            all archives and extended daily when supplied.

    Returns:
        Findings with explicit availability outcomes. No source page is
        edited by this collector.

    Raises:
        ValueError: The source scope or acquisition bounds are invalid.
    """
    if (
        read.site.dbName() != "zhwiki"
        or project != "电子游戏"
        or now.utcoffset() is None
        or not 1 <= days <= _MAX_DAYS
    ):
        message = "Consistency checks require the verified wiki/project scope."
        raise ValueError(message)
    now = now.astimezone(dt.UTC)
    members = _members(membership)
    profile = assessment_profile(read.site.dbName(), project)
    items, checks = [], []
    context = _Checks(read, members, now)
    if history_path is not None:
        if {"talk_page_id", "talk_revision", "talk_deleted"} <= set(
            members.columns
        ):
            hidden = members.filter(
                pl.col("talk_deleted").and_(1) != 0,
                pl.col("talk_page_id") > 0,
                pl.col("talk_revision") > 0,
            ).select(
                pl.col("talk_page_id").cast(pl.Int64).alias("page_id"),
                pl.col("talk_revision").cast(pl.Int64).alias("revision_id"),
            )
            history_store.invalidate(
                history_path,
                hidden,
                observed_at=now,
            )
        context.history, context.appearances = (
            history_store.current_with_homepage(history_path)
        )
        metadata_path = history_path.with_name(
            "zhwiki-consistency-metadata.parquet"
        )
        context.metadata_path = metadata_path
        context.metadata = consistency_metadata.load(metadata_path)
        context.metadata.reconcile(members)
    context.checkpoint()
    end = now.date() + dt.timedelta(days=1)
    scope, start = _display_checkpoint(context, history_path, days)
    displays_complete = True
    try:
        read.prime([
            *(COMMUNITY_SOURCES[name] for name in _NOMINATIONS),
            GOOD_REPORT,
            *(contract.title for contract in LIST_CONTRACTS),
            CHALLENGE_TITLE,
        ])
    except Exception:
        _LOGGER.warning(
            "Could not batch consistency source pages. Checking individually.",
            exc_info=True,
        )
    archive = pl.DataFrame(schema=homepage_archive.SCHEMA)
    archive_available = True
    if archive_path is not None:
        try:
            archive = homepage_archives.collect(read, archive_path, now=now)
        except Exception:
            _LOGGER.warning(
                "Homepage archive inventory unavailable",
                exc_info=True,
            )
            archive_available = False
    context.checkpoint()
    nominations = (
        cached_community(read.site, history_path.parent, now)
        if history_path is not None
        else {}
    )
    builders: dict[str, Callable[[], list[_Expectation]]] = {
        kind: lambda kind=kind: _nomination_expectations(
            read, members, kind, nominations.get(kind)
        )
        for kind in _NOMINATIONS
    }
    for kind, template in _AWARDS.items():
        rows = members.filter(
            profile.expression("pa_class", "class", preserve_unknown=False)
            == kind.upper(),
        )
        builders["award_" + kind] = (
            lambda rows=rows, kind=kind, template=template: [
                _Expectation(
                    row["title"],
                    "award_" + kind,
                    "award_template",
                    template,
                    assessment_evidence(row, read.site),
                )
                for row in rows.iter_rows(named=True)
            ]
        )
    builders["homepage_good"] = lambda: [
        *_good_expectations(read, members, now),
        *_archive_expectations(archive, members, "good"),
    ]
    for section in ("featured", "history"):
        builders["homepage_" + section] = lambda section=section: ([
            *_daily_expectations(
                read,
                members,
                section,
                start,
                end,
            ),
            *(
                _archive_expectations(archive, members, section)
                if section == "featured"
                else []
            ),
        ])
    for section in ("dyk", "news"):
        builders["homepage_" + section] = lambda section=section: (
            _timeline_expectations(
                read,
                members,
                section,
                start,
                end,
            )
        )
    for check_id, build in builders.items():
        context.checkpoint()
        acquired = True
        try:
            expectations = build()
        except Exception:
            _LOGGER.warning(
                "Consistency source unavailable: %s",
                check_id,
                exc_info=True,
            )
            acquired = False
            expectations = []
        if check_id in _HOMEPAGE_CHECKS:
            displays_complete = displays_complete and acquired
            observed = _appearance_rows(expectations, members, now)
            news = (
                homepage_data.NewsCoverage(
                    start,
                    end,
                    now,
                    frozenset(members["page_id"]),
                )
                if check_id == "homepage_news" and acquired
                else None
            )
            if observed.height or news is not None:
                _retain_appearances(context, history_path, observed, news)
            expectations = _retained_expectations(
                context.appearances,
                members,
                check_id,
            )
        try:
            findings, outcome = _check(context, expectations, check_id)
        except Exception:
            _LOGGER.warning(
                "Consistency page check unavailable: %s",
                check_id,
                exc_info=True,
            )
            findings, outcome = (
                [],
                {
                    "check_id": check_id,
                    "status": "unavailable",
                    "checked_count": 0,
                    "issue_count": 0,
                },
            )
        if not acquired or (
            not archive_available
            and check_id in {"homepage_featured", "homepage_good"}
        ):
            outcome["status"] = "unavailable"
        items.extend(findings)
        checks.append(outcome)
    if displays_complete and history_path is not None:
        context.metadata.coverage = {scope: now.date()}
    context.checkpoint()
    findings, outcome = _quality_history_check(context)
    items.extend(findings)
    checks.append(outcome)
    context.checkpoint()
    findings, outcomes = collect_list_checks(
        read, membership, now=now, history=context.history
    )
    items.extend(findings)
    checks.extend(outcomes)
    items = list({row["id"]: row for row in items}.values())
    context.checkpoint()
    checks.extend(_attach_homepage_details(context, items, history_path))
    context.checkpoint()
    if context.metadata_path is not None:
        context.metadata.save(context.metadata_path)
    checks = [
        {**check, "status": "unavailable"}
        if check["check_id"] in context.unavailable_checks
        else check
        for check in checks
    ]
    return {
        "schema": 1,
        "wiki": "zhwiki",
        "project": project,
        "checked_at": now.isoformat(),
        "repair_inputs": context.repair_inputs,
        "items": items,
        "checks": checks,
        "sources": list(
            {
                row["source_url"]: {
                    "label": row["source_title"],
                    "url": row["source_url"],
                }
                for row in items
            }.values(),
        ),
    }
