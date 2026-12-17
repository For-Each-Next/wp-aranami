"""Share safe HTML, localization, and observation display mechanics.

Use these helpers to render runtime-prepared facts. They read no runtime
files, initiate no requests, and never change source observations.
"""

from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import json
import math
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, urlencode, urlsplit

import polars as pl
from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape
from opencc import OpenCC

from data.website import (
    SHOWCASE_SECTIONS,
    is_homepage_appearance,
    read_timestamp,
)
from shared.assessment_profiles import assessment_profile
from shared.config import HOMEPAGE_FORECAST_DAYS
from shared.support.timestamps import parse_aware_timestamp

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


type Record = dict[str, object]
_GAME_TITLE_LABELS: ContextVar[Mapping[str, str] | None] = ContextVar(
    "game_title_labels",
    default=None,
)
_ARTICLE_LOCALES = {"zh-mo": "zh-hk", "zh-sg": "zh-hans", "zh-my": "zh-hans"}
_MINUTE = 60
_HOUR_MINUTES = 60
_DAY_MINUTES = 1440
_MONTH_MINUTES = 43830
_WEEK_MINUTES = 7 * _DAY_MINUTES
_YEAR_MINUTES = 12 * _MONTH_MINUTES
_RELATIVE_UNITS = (
    ("years", _YEAR_MINUTES),
    ("months", _MONTH_MINUTES),
    ("weeks", _WEEK_MINUTES),
    ("days", _DAY_MINUTES),
    ("hours", _HOUR_MINUTES),
    ("minutes", 1),
)
_RELATIVE_UNITS_WITHOUT_WEEKS = tuple(
    pair for pair in _RELATIVE_UNITS if pair[0] != "weeks"
)
_PAGE_SIZE = 10
_MAX_URL_LENGTH = 4096
_UNKNOWN_TIME = "—"
_FAILURE_REASONS = {
    "TimeoutError": "timeout",
    "ConnectionError": "connection",
    "ConnectionRefusedError": "connection",
    "ConnectionResetError": "connection",
    "URLError": "connection",
    "HTTPError": "http",
    "ExceptionGroup": "multiple",
    "BaseExceptionGroup": "multiple",
    "MultipleFailures": "multiple",
    "IncompletePageviewsDayError": "day_incomplete",
    "PageviewsUnavailableError": "pageviews_unavailable",
    "PageviewsDeferredError": "pageviews_deferred",
    "PermissionError": "permission",
    "NoUsernameError": "authentication",
    "NoPasswordError": "authentication",
    "ClientLoginTokenError": "authentication",
    "EditConflictError": "edit_conflict",
    "LockedPageError": "permission",
    "NoPageError": "page_missing",
    "FileNotFoundError": "file_missing",
    "OSError": "storage",
    "ValueError": "invalid_data",
    "TypeError": "invalid_data",
}
# This application serves the configured project. The shared registry
# defines grades; locale messages remain presentation content.
_ASSESSMENTS = assessment_profile("zhwiki", "电子游戏")
_CODES = {
    dimension: tuple(
        label.code
        for label in sorted(
            _ASSESSMENTS.labels(dimension),
            key=lambda label: (label.order is None, label.order or 0),
        )
        if label.order is not None or label.code == "Unknown"
    )
    for dimension in ("class", "importance")
}
_RANKS = {
    dimension: _ASSESSMENTS.ranks(dimension)
    for dimension in ("class", "importance")
}
_SORT_RANKS = {
    dimension: _ASSESSMENTS.sort_ranks(dimension)
    for dimension in ("class", "importance")
}
_LIST_GROUPS = {
    label.code: label.article_group
    for label in _ASSESSMENTS.classes
    if label.article_group is not None and label.article_group != label.code
}


def grouped_number(value: float, *, decimals: int | None = None) -> str:
    """Group displayed numbers by thousands with thin spaces.

    Returns:
        The formatted number, with a fixed precision when specified.
    """
    specifier = "," if decimals is None else f",.{decimals}f"
    return format(value, specifier).replace(",", "\N{THIN SPACE}")


def kilobyte_label(size: int | None) -> str:
    """Round bytes up to whole decimal kilobytes.

    Returns:
        The grouped number, or an em dash for a missing size.
    """
    return "—" if size is None else grouped_number((size + 999) // 1000)


def failure_description(event: Record, interface: Interface) -> str | None:
    """Translate safe failure facts into an explanation for readers.

    Args:
        event: Validated routine or destination observation.
        interface: Locale used for the surrounding status view.

    Returns:
        A human-readable cause, or none when no cause was observed.
        Unknown identifiers never expose diagnostic text.
    """
    reason = event.get("failure_reason")
    if not reason:
        return None
    context = event.get("failure_context")
    if reason == "PageviewsUnavailableError" and isinstance(context, dict):
        return interface.text(
            "failure.pageviews_missing",
            missing=grouped_number(context["missing"]),
            total=grouped_number(context["total"]),
        )
    if isinstance(reason, str) and re.fullmatch(r"HTTP[1-5][0-9]{2}", reason):
        status = int(reason[4:])
        key = (
            "http_unavailable"
            if status >= HTTPStatus.INTERNAL_SERVER_ERROR
            else "http_permission"
            if status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
            else "http_rate_limit"
            if status == HTTPStatus.TOO_MANY_REQUESTS
            else "http_missing"
            if status == HTTPStatus.NOT_FOUND
            else "http_status"
        )
        return interface.text(f"failure.{key}", status=status)
    key = _FAILURE_REASONS.get(reason, "unknown")
    return interface.text(f"failure.{key}")


@lru_cache(maxsize=1)
def catalog() -> dict[str, dict[str, str]]:
    """Read authored interface messages once per process.

    Returns:
        Authored messages indexed by key and interface language.
    """
    return json.loads(Path(__file__).with_name("messages.json").read_text())


def _range_locale(value: str) -> str | None:
    """Map a language range with explicit script priority.

    Returns:
        A supported locale, or None for an unsupported language.
    """
    parts = value.lower().split("-")
    if parts[0] == "en" or value == "*":
        return "en"
    if parts[0] != "zh":
        return None
    traditional = "hant" in parts or (
        "hans" not in parts and set(parts) & {"tw", "hk", "mo"}
    )
    for region in ("tw", "hk", "mo") if traditional else ("sg", "my"):
        if region in parts:
            return f"zh-{region}"
    if traditional:
        return "zh-hant"
    return "zh-hans" if "hans" in parts or "cn" in parts else "zh"


def _article_locale(locale: str) -> str:
    """Retain the existing article dictionaries for discussion regions.

    Returns:
        The supported locale for saved article introductions and labels.
    """
    return _ARTICLE_LOCALES.get(locale, locale)


def _language_weight(parameters: list[str]) -> float:
    """Reject duplicate or malformed preference weights.

    Returns:
        A valid preference weight, or zero for invalid factors.
    """
    qualities = [
        part for part in parameters if re.match(r"q\s*=", part, re.IGNORECASE)
    ]
    if not qualities:
        return 1.0
    if len(qualities) != 1:
        return 0.0
    match = re.fullmatch(
        r"q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)",
        qualities[0],
        re.IGNORECASE,
    )
    return float(match[1]) if match else 0.0


def select_locale(
    header: str,
    *,
    reader: bool = False,
    preferred: str | None = None,
) -> str:
    """Select a supported language by quality and header order.

    Generic Chinese remains distinct for original-script introductions.
    Reader pages retain regions for saved discussions and consider
    only compatible preferences when a script has been selected.

    Returns:
        The selected locale or English if no choice is supported.
    """
    preferences = []
    for order, entry in enumerate(header[:8192].split(",")[:100]):
        value, *parameters = [
            part.strip().lower() for part in entry.split(";")
        ]
        if not re.fullmatch(r"(?:[a-z]{1,8}(?:-[a-z0-9]{1,8})*|\*)", value):
            continue
        locale = _range_locale(value)
        weight = _language_weight(parameters)
        if locale is None or weight == 0:
            continue
        if (
            reader
            and preferred
            and Interface(locale).message_locale != preferred
        ):
            continue
        preferences.append((-weight, order, locale))
    browser = min(preferences)[2] if preferences else "en"
    if not reader:
        browser = _article_locale(browser)
    if preferred and (
        browser == "zh" or Interface(browser).message_locale != preferred
    ):
        return preferred
    return browser


@dataclass(frozen=True)
class Interface:
    """Format copy and dates for one negotiated browser language."""

    locale: str

    @property
    def message_locale(self) -> str:
        """Resolve a regional content preference to authored UI copy."""
        locale = _article_locale(self.locale)
        if locale in {"zh-tw", "zh-hk"}:
            return "zh-hant"
        return "zh-hans" if locale == "zh" else locale

    @property
    def language_tag(self) -> str:
        """The standard HTML and response language tag."""
        return {
            "zh-hans": "zh-Hans",
            "zh-hant": "zh-Hant",
            "zh-tw": "zh-Hant-TW",
            "zh-hk": "zh-Hant-HK",
            "zh-mo": "zh-Hant-MO",
            "zh-sg": "zh-Hans-SG",
            "zh-my": "zh-Hans-MY",
        }.get(
            self.locale,
            self.locale,
        )

    def text(self, key: str, **parameters: object) -> str:
        """Translate plain text without interpreting markup.

        Returns:
            Localized plain text with supplied placeholders replaced.
        """
        if parameters.get("count") == 1 and key + "_one" in catalog():
            key += "_one"
        translations = catalog()[key]
        locale = self.message_locale
        message = translations.get(locale, translations["en"])
        for name in ("count", "total", "start", "end"):
            if type(parameters.get(name)) is int:
                parameters[name] = grouped_number(parameters[name])
        return re.sub(
            r"\{([a-z_][a-z0-9_]*)\}",
            lambda match: str(parameters.get(match[1], match[0])),
            message,
        )

    def date(
        self,
        value: str,
        *,
        month_only: bool = False,
        compact: bool = False,
        reference_year: int | None = None,
    ) -> str:
        """Display a saved date without timezone conversion.

        Args:
            value: Saved ISO calendar date or month.
            month_only: Display the month and year without a day.
            compact: Abbreviate English full dates for card metadata.
            reference_year: Omit this year in compact dates and months.
                Without a reference, retain every date's year.

        Returns:
            A localized calendar date or month label.
        """
        day = dt.date.fromisoformat(value + "-01" if month_only else value)
        omit_year = compact and day.year == reference_year
        if self.locale != "en":
            year = "" if omit_year else f"{day.year}年"
            suffix = "" if month_only else f"{day.day}日"
            return f"{year}{day.month}月{suffix}"
        if compact and not month_only:
            label = f"{calendar.month_abbr[day.month]} {day.day}"
            return label if omit_year else f"{label}, {day.year}"
        month = calendar.month_name[day.month]
        if omit_year:
            return month
        return (
            f"{month} {day.year}"
            if month_only
            else f"{month} {day.day}, {day.year}"
        )

    def table_date(self, value: str) -> str:
        """Format a saved ISO calendar day for a paged data table.

        Returns:
            A short date in the selected interface language.
        """
        day = dt.date.fromisoformat(value)
        return (
            f"{day.day} {calendar.month_abbr[day.month]} {day.year}"
            if self.message_locale == "en"
            else day.isoformat()
        )

    def label(self, value: object, fallback: str) -> str:
        """Resolve configured labels without changing source text.

        Returns:
            The selected authored label or the supplied fallback.
        """
        if isinstance(value, str):
            return value
        if not isinstance(value, dict) or not value:
            return fallback
        locale = self.message_locale
        return value.get(locale, value.get("en", next(iter(value.values()))))


def local_url(path: str, **parameters: object) -> str:
    """Add query parameters before a URL fragment.

    Returns:
        A local or fixed external URL with encoded parameters.
    """
    base, separator, fragment_id = path.partition("#")
    query = "?" + urlencode(parameters, doseq=True) if parameters else ""
    return base + query + (separator + fragment_id if separator else "")


def wiki_url(value: object) -> str | None:
    """Allow only HTTPS Wikipedia or Wikidata page URLs.

    Returns:
        The permitted URL, or None for unsafe source links.
    """
    if (
        not isinstance(value, str)
        or len(value) > _MAX_URL_LENGTH
        or re.search(r"[\x00-\x20\\]", value)
    ):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    allowed_host = (
        re.fullmatch(r"[a-z0-9-]+\.wikipedia\.org", parsed.netloc)
        or parsed.netloc == "www.wikidata.org"
    )
    allowed_path = (
        parsed.path.startswith("/wiki/") or parsed.path == "/w/index.php"
    )
    return (
        value
        if parsed.scheme == "https" and allowed_host and allowed_path
        else None
    )


def title_url(title: str, site: str = "zhwiki") -> str | None:
    """Link a literal report title on a supported wiki.

    Returns:
        The encoded page URL, or None for an unsupported wiki.
    """
    host = {"zhwiki": "zh.wikipedia.org", "enwiki": "en.wikipedia.org"}.get(
        site,
    )
    return (
        f"https://{host}/wiki/{quote(title.replace(' ', '_'), safe='')}"
        if host
        else None
    )


def wiki_link(url: object, label: str, title: str | None = None) -> Markup:
    """Escape a source link or retain an unlinked label.

    Returns:
        Escaped HTML for the selected presentation content.
    """
    target = wiki_url(url)
    if not target:
        return escape(label)
    if title is None:
        return Markup('<a href="{}">{}</a>').format(target, label)
    return Markup(
        '<a href="{}" title="{}" aria-label="{}">{}</a>',
    ).format(
        target,
        title,
        title,
        label,
    )


def timestamp(value: object) -> dt.datetime | None:
    """Parse an aware timestamp, retaining missing values as null.

    Returns:
        An aware UTC timestamp, or None for unavailable values.
    """
    stamp = parse_aware_timestamp(value)
    return stamp.astimezone(dt.UTC) if stamp is not None else None


def utc_time(
    value: object,
    *,
    seconds: bool = False,
    milliseconds: bool = False,
) -> str:
    """Display actual source timestamps in UTC without a zone label.

    Args:
        value: An aware source timestamp, or an unavailable value.
        seconds: Show whole seconds instead of whole minutes.
        milliseconds: Show seconds and three fractional digits, taking
            precedence over seconds. Finer precision is truncated.

    Returns:
        A date and time without a zone suffix, or an unknown marker.
    """
    instant = timestamp(value)
    if instant is None:
        return _UNKNOWN_TIME
    if milliseconds:
        return instant.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return instant.strftime(
        "%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M",
    )


def observed_time(
    value: object,
    *,
    seconds: bool = True,
    milliseconds: bool = False,
) -> Record:
    """Prepare a timestamp for the native HTML and Vue time views.

    Args:
        value: An aware ISO timestamp or an unavailable observation.
        seconds: Include whole seconds unless milliseconds are selected.
        milliseconds: Include seconds and three fractional digits.

    Returns:
        The original value, its UTC display label and a `known` flag.
        Unavailable timestamps use an em dash and `known=False`.
    """
    label = utc_time(value, seconds=seconds, milliseconds=milliseconds)
    return {"value": value, "label": label, "known": label != _UNKNOWN_TIME}


def relative_units(
    seconds: float,
    *,
    include_weeks: bool = True,
) -> tuple[str, int]:
    """Select a whole relative age without changing source timestamps.

    Args:
        seconds: Elapsed or remaining interval from an observed time.
        include_weeks: Use weeks between months and days.

    Returns:
        The largest whole unit and count. A 365.25-day year contains
        twelve equal months.
        Intervals under one minute return zero minutes.
    """
    minutes = int(abs(seconds) // _MINUTE)
    thresholds = (
        _RELATIVE_UNITS if include_weeks else _RELATIVE_UNITS_WITHOUT_WEEKS
    )
    unit, divisor = next(
        (
            (unit, divisor)
            for unit, divisor in thresholds
            if minutes >= divisor
        ),
        ("minutes", 1),
    )
    return unit, minutes // divisor


def _relative_remainder(
    seconds: float,
    unit: str,
    thresholds: tuple[tuple[str, int], ...],
) -> tuple[str, int]:
    """Round the remaining elapsed time down to the next smaller unit.

    Args:
        seconds: Full elapsed or remaining interval.
        unit: Largest whole unit selected by relative_units.
        thresholds: Ordered units used to select the largest unit.

    Returns:
        The adjacent smaller unit and its whole count.
    """
    whole_seconds = int(abs(seconds))
    if unit == "minutes":
        return "seconds", whole_seconds % _MINUTE
    index = next(
        index for index, (name, _) in enumerate(thresholds) if unit == name
    )
    unit_seconds = thresholds[index][1] * _MINUTE
    smaller, divisor = thresholds[index + 1]
    return smaller, (whole_seconds % unit_seconds) // (divisor * _MINUTE)


def relative_time(
    value: object,
    interface: Interface,
    now: dt.datetime,
    *,
    detailed: bool = False,
    include_weeks: bool = True,
) -> str:
    """Describe an observed time with whole elapsed or remaining units.

    Args:
        value: An aware source timestamp, or an unavailable value.
        interface: Locale for the parenthesized annotation.
        now: Aware rendering time shared with the absolute timestamp.
        detailed: Include a nonzero amount of the next smaller unit.
        include_weeks: Use weeks between months and days.

    Returns:
        A rounded-down relative time with explicit sub-minute labels.
        Invalid or missing timestamps produce no annotation.
    """
    instant = timestamp(value)
    if instant is None:
        return ""
    seconds = (instant - now).total_seconds()
    unit, count = relative_units(seconds, include_weeks=include_weeks)
    if count == 0:
        return interface.text("time.soon" if seconds > 0 else "time.just_now")
    direction = "ahead" if seconds > 0 else "ago"
    if detailed:
        thresholds = (
            _RELATIVE_UNITS if include_weeks else _RELATIVE_UNITS_WITHOUT_WEEKS
        )
        smaller, remainder = _relative_remainder(seconds, unit, thresholds)
        if remainder:
            return interface.text(
                f"time.detailed_{direction}",
                whole=interface.text(f"time.unit_{unit}", count=count),
                remainder=interface.text(
                    f"time.unit_{smaller}",
                    count=remainder,
                ),
            )
    return interface.text(f"time.{unit}_{direction}", count=count)


def relative_date(value: str, interface: Interface, now: dt.datetime) -> str:
    """Describe a saved day relative to the current UTC calendar date.

    Args:
        value: Saved ISO calendar date without a time of day.
        interface: Locale for the relative date label.
        now: Aware rendering clock.

    Returns:
        An unparenthesized label in whole calendar days.
    """
    days = (dt.date.fromisoformat(value) - now.astimezone(dt.UTC).date()).days
    if days == 0:
        return interface.text("time.today")
    direction = "ahead" if days > 0 else "ago"
    return interface.text(
        f"time.days_{direction}",
        count=abs(days),
    ).strip("()\uff08\uff09")


def assessment_code(value: object, dimension: str) -> str | None:
    """Normalize verified names without assigning missing grades.

    Returns:
        The recognized canonical code, or None.
    """
    if dimension not in _CODES:
        return None
    label = _ASSESSMENTS.resolve(value, dimension)
    return (
        label.code
        if label is not None and label.code in _CODES[dimension]
        else None
    )


def assessment_rank(value: object, dimension: str) -> int | None:
    """Rank comparable grades and retain unknowns as null.

    Returns:
        The comparable grade rank, or None for unranked values.
    """
    return _RANKS.get(dimension, {}).get(assessment_code(value, dimension))


def maintenance_selection(
    parameters: Mapping[str, list[str]],
) -> dict[str, str]:
    """Validate controls without converting huge page values.

    Returns:
        Validated scalar controls with display defaults.

    Raises:
        ValueError: A control is duplicated, unsupported, or malformed.
    """
    allowed = {
        "task",
        "page",
        "sort",
        "order",
        "seed",
        "q",
        "quality",
        "importance",
        "regex",
        "quality_op",
        "quality_to",
        "importance_op",
        "importance_to",
        "genre",
        "limit",
    }
    if set(parameters) - allowed or any(
        len(values) != 1 for values in parameters.values()
    ):
        message = "Invalid maintenance query."
        raise ValueError(message)
    values = {key: items[0] for key, items in parameters.items()}
    values.setdefault("page", "1")
    values.setdefault("sort", "oldest")
    for key in ("q", "quality", "importance", "quality_to", "importance_to"):
        if not values.get(key):
            values.pop(key, None)
    values.setdefault(
        "order",
        "desc" if values["sort"] in {"class", "importance"} else "asc",
    )
    patterns = {
        "task": r"[a-z][a-z0-9_]{0,63}",
        "page": r"[1-9][0-9]*",
        "sort": r"oldest|title|class|importance|size|random",
        "order": r"asc|desc",
        "seed": r"[0-9a-f]{16}",
        "q": r"[^\x00-\x1f\x7f]{1,200}",
        "quality": "|".join(_CODES["class"]),
        "importance": "|".join(_CODES["importance"]),
        "regex": "1",
        "quality_op": "eq|gte|lte|range",
        "importance_op": "eq|gte|lte|range",
        "quality_to": "|".join(_CODES["class"]),
        "importance_to": "|".join(_CODES["importance"]),
        "genre": "all|article|list",
        "limit": "10|20|50",
    }
    if "task" not in values or any(
        not re.fullmatch(patterns[key], value) for key, value in values.items()
    ):
        message = "Invalid maintenance query."
        raise ValueError(message)
    for key, dimension in (("quality", "class"), ("importance", "importance")):
        operation = values.get(f"{key}_op", "eq")
        if operation not in {"eq", "range"} and (
            values.get(key) not in _RANKS[dimension]
            or (operation == "range" and f"{key}_to" not in values)
        ):
            message = "A comparable assessment is required for a range."
            raise ValueError(message)
    if values.get("regex") and values.get("q"):
        try:
            pl.select(pl.lit("validate").str.contains("(?i)" + values["q"]))
        except pl.exceptions.PolarsError as error:
            message = "Invalid title regular expression."
            raise ValueError(message) from error
    return values


def assessment_condition(
    code: pl.Expr,
    dimension: str,
    selected: str,
    operation: str = "eq",
    endpoint: str | None = None,
) -> pl.Expr:
    """Build a shared grade comparison for quality or importance.

    Args:
        code: Canonical assessment, with missing facts preserved.
        dimension: Assessment dimension whose established ranks apply.
        selected: Exact grade or first comparable endpoint.
        operation: Equality, minimum, maximum, or inclusive range.
        endpoint: Second endpoint for a range, in either order.

    Returns:
        A Polars predicate; unranked observations never match a range.
    """
    if operation == "eq":
        return code == selected
    ranks = {
        **_RANKS[dimension],
        **(
            {"Unassessed": 0, "Unknown": 0}
            if dimension == "class"
            else {"Unknown": 0}
        ),
    }
    rank = code.replace_strict(ranks, default=None, return_dtype=pl.Int64)
    boundary = ranks[selected]
    if operation == "gte":
        return rank >= boundary
    if operation == "lte":
        return rank <= boundary
    if endpoint is None:
        return rank <= boundary
    lower, upper = sorted((boundary, ranks[endpoint]))
    return rank.is_between(lower, upper)


def maintenance_filter(
    items: list[Record],
    selection: Mapping[str, str],
) -> list[Record]:
    """Filter saved titles and assessments before sorting and paging.

    Args:
        items: Complete observations for the selected task.
        selection: Validated title query and optional assessment codes.

    Returns:
        Original observations with source order and fields kept. Title
        search is case-insensitive, with an optional Rust regular
        expression. Missing quality is
        unassessed; unrecognized values remain unknown.
    """
    if not any(
        selection.get(key)
        for key in (
            "q",
            "quality",
            "quality_to",
            "importance",
            "importance_to",
            "genre",
        )
    ):
        return items
    frame = pl.from_dicts(
        items,
        schema={
            "title": pl.String,
            "assessment_class": pl.String,
            "assessment_importance": pl.String,
        },
    ).with_row_index("position")
    conditions = []
    if query := selection.get("q"):
        title = pl.col("title")
        conditions.append(
            title.str.contains("(?i)" + query)
            if selection.get("regex")
            else title.str.to_lowercase().str.contains(
                query.lower(),
                literal=True,
            ),
        )
    for key, dimension in (("quality", "class"), ("importance", "importance")):
        selected = selection.get(key)
        endpoint = selection.get(f"{key}_to")
        if (
            selected
            or endpoint
            or (
                dimension == "class"
                and selection.get("genre") in {"article", "list"}
            )
        ):
            value = pl.col(f"assessment_{dimension}").str.strip_chars()
            fallback = (
                pl
                .when(value.is_null() | (value.str.len_chars() == 0))
                .then(pl.lit("Unassessed"))
                .otherwise(pl.lit("Unknown"))
                if dimension == "class"
                else pl.lit("Unknown")
            )
            code = _ASSESSMENTS.expression(
                value,
                dimension,
                preserve_unknown=False,
            ).fill_null(fallback)
            if dimension == "class":
                is_list = code.is_in(_LIST_GROUPS)
                genre = selection.get("genre")
                if genre in {"article", "list"}:
                    conditions.append(is_list if genre == "list" else ~is_list)
                code = code.replace(_LIST_GROUPS)
            if selected:
                conditions.append(
                    assessment_condition(
                        code,
                        dimension,
                        selected,
                        selection.get(f"{key}_op", "eq"),
                        endpoint,
                    ),
                )
            elif endpoint:
                conditions.append(
                    assessment_condition(code, dimension, endpoint, "gte"),
                )
    positions = frame.filter(*conditions).get_column("position")
    return [items[position] for position in positions]


def maintenance_items(
    items: list[Record],
    sort: str = "oldest",
    order: str = "asc",
    seed: str = "",
) -> list[Record]:
    """Sort worklists with stable IDs and unknown values last.

    Assessment sorting follows the recognized hierarchy, with article
    grades ahead of the corresponding list grades in descending order.
    Random sorting uses a seed and SHA-256 to stay stable across pages.
    Other ties retain ascending titles and page IDs. The saved input is
    never mutated.

    Returns:
        A new sorted list retaining every saved article.
    """
    if sort == "random":
        return sorted(
            items,
            key=lambda item: (
                hashlib.sha256(f"{seed}:{item['page_id']}".encode()).digest(),
                item["page_id"],
            ),
            reverse=order == "desc",
        )

    frame = pl.from_dicts(
        items,
        schema={
            "page_id": pl.Int64,
            "title": pl.String,
            "oldest_issue_month": pl.String,
            "page_length": pl.Int64,
            "assessment_class": pl.String,
            "assessment_importance": pl.String,
        },
    ).with_row_index("position")
    if sort in _SORT_RANKS:
        field = _ASSESSMENTS.expression(
            f"assessment_{sort}",
            sort,
            preserve_unknown=False,
        ).replace_strict(
            _SORT_RANKS[sort],
            default=None,
            return_dtype=pl.Int64,
        )
    else:
        field = pl.col(
            {"oldest": "oldest_issue_month", "size": "page_length"}.get(
                sort,
                "title",
            ),
        )
    positions = frame.sort(
        field,
        "title",
        "page_id",
        descending=[order == "desc", False, False],
        nulls_last=True,
        maintain_order=True,
    ).get_column("position")
    return [items[position] for position in positions]


def maintenance_page(
    items: list[Record],
    requested: str = "1",
    limit: int = _PAGE_SIZE,
) -> Record:
    """Select the requested row count and clamp oversized decimal pages.

    Returns:
        Page numbers, row offset, and the selected article range.
    """
    pages = max(1, (len(items) + limit - 1) // limit)
    page = (
        pages
        if len(requested) > len(str(pages))
        else min(int(requested), pages)
    )
    offset = (page - 1) * limit
    return {
        "page": page,
        "pages": pages,
        "offset": offset,
        "items": items[offset : offset + limit],
    }


def _appearance_order(item: Record) -> tuple[str, str]:
    """Rank by UTC display date and any verified within-day start.

    Returns:
        The date and time keys in oldest-first comparison order.
    """
    return item["date"], (item.get("appeared_at") or "")[11:19]


def _showcase_items(homepage: Record, today: str) -> list[Record]:
    """Order the saved appearances across all showcase types.

    Returns:
        Recent distinct articles with their display kinds.
    """
    appearances = {}
    for section in SHOWCASE_SECTIONS:
        for row in homepage.get(section) or []:
            if not is_homepage_appearance(row) or row["date"] > today:
                continue
            title = row["title"]
            current = appearances.get(title)
            if current is None or _appearance_order(row) > _appearance_order(
                current,
            ):
                kind = "ga" if section == "good" else section
                if section == "featured" and row.get("kind") in {"fa", "fl"}:
                    kind = row["kind"]
                appearances[title] = {**row, "kind": kind}
    return sorted(
        appearances.values(),
        key=_appearance_order,
        reverse=True,
    )


def _showcase_forecasts(
    homepage: Record,
    forecasts: Record,
    now: dt.datetime,
) -> list[Record]:
    """Select pending DYK and scheduled slots for the dashboard clock.

    Returns:
        Upcoming cards ordered by UTC date and any estimated slot time.
    """
    today = now.date().isoformat()
    last = (now.date() + dt.timedelta(days=HOMEPAGE_FORECAST_DAYS)).isoformat()
    scheduled = [
        {**row, "kind": row["kind"] if section == "upcoming" else section}
        for section in ("upcoming", "news", "history")
        for row in forecasts.get(section) or []
        if row.get("date_kind") == "scheduled"
        and today < (row.get("date") or "") <= last
        and (section != "upcoming" or row.get("kind") in {"fa", "fl", "ga"})
    ]
    displayed = {
        (row["date"], row["title"])
        for row in homepage.get("dyk") or []
        if is_homepage_appearance(row)
    }
    estimated = [
        {**row, "kind": "dyk"}
        for row in forecasts.get("dyk") or []
        if row.get("date_kind") == "estimated"
        and (slot := read_timestamp(row.get("scheduled_at"))) is not None
        and slot > now
        and (row["date"], row["title"]) not in displayed
    ]
    return sorted(
        [*scheduled, *estimated],
        key=lambda row: (
            row["date"],
            row["scheduled_at"] if row["date_kind"] == "estimated" else "",
            row["title"],
        ),
    )


def homepage_sections(
    snapshot: Record | None,
    now: dt.datetime | None = None,
    *,
    forecasts: Record | None = None,
) -> list[Record]:
    """Put homepage appearances before saved popularity ranks.

    Args:
        snapshot: Saved homepage facts, possibly unavailable.
        now: Actual page clock for the UTC display boundary.
        forecasts: Saved forecast sections, when available.

    Returns:
        Available sections with ordered candidates for the dashboard.
    """
    snapshot = snapshot or {}
    homepage = snapshot.get("homepage") or {}
    clock = now or timestamp(snapshot.get("updated_at"))
    clock = (clock or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    upcoming = (
        _showcase_forecasts(homepage, forecasts, clock) if forecasts else []
    )
    known = [
        homepage.get(section) is not None for section in SHOWCASE_SECTIONS
    ]
    highlights = (
        upcoming + _showcase_items(homepage, clock.date().isoformat())
        if upcoming or any(known)
        else None
    )
    views = (snapshot.get("pageviews") or {}).get("items")
    sections = [
        ("recognized", highlights, highlights == [] and all(known)),
        ("pageviews", views, views == []),
    ]
    return [
        {"key": key, "items": items}
        for key, items, empty in sections
        if not empty
    ]


def article_extract(item: Record, locale: str) -> tuple[str, str | None]:
    """Prefer the saved variant and convert verified alternatives.

    Returns:
        The introduction language and display text, possibly None.
    """
    language = "zh-hans" if locale == "en" else _article_locale(locale)
    if language == "zh":
        return language, item.get("extract_zh")
    regional_field = {"zh-tw": "extract_tw", "zh-hk": "extract_hk"}.get(
        language,
    )
    if regional_field and (regional := item.get(regional_field)):
        return language, regional
    field = "extract" if language == "zh-hans" else "extract_hant"
    text = item.get(field)
    if not text:
        fallback = (
            item.get("extract_zh")
            or item.get("extract")
            or item.get("extract_hant")
            or item.get("extract_tw")
            or item.get("extract_hk")
        )
        if fallback:
            return language, _script_converter(language).convert(fallback)
    if text and regional_field:
        text = _regional_converter(language).convert(text)
    return language, text


def discussion_text(variants: object, locale: str) -> tuple[str, str] | None:
    """Choose one saved plain-text discussion title or opening.

    Returns:
        Text and its actual language tag, falling back to unconverted
        Chinese. Legacy observations have no variants.
    """
    if not isinstance(variants, dict):
        return None
    variant = {"en": "zh", "zh-hans": "zh-cn", "zh-hant": "zh-tw"}.get(
        locale, locale
    )
    for key in (variant, "zh"):
        text = variants.get(key)
        if isinstance(text, str) and text:
            return text, "zh" if key == "zh" else f"zh-{key[3:].upper()}"
    return None


@contextmanager
def title_display_scope(labels: Mapping[str, str]) -> Iterator[None]:
    """Bind saved regional labels for the current rendering request.

    Args:
        labels: Validated canonical-title to Taiwan-label mapping.

    Yields:
        A rendering scope that restores prior labels on exit.
    """
    token = _GAME_TITLE_LABELS.set(labels)
    try:
        yield
    finally:
        _GAME_TITLE_LABELS.reset(token)


def display_title(title: str, locale: str) -> str:
    """Convert a visible Chinese title without changing its identity.

    Args:
        title: Original saved article or discussion heading.
        locale: Negotiated script or regional Chinese preference.

    Returns:
        A saved conversion-group label for Taiwan when available,
        otherwise a local dictionary conversion for Chinese preferences.
        Generic Chinese and English retain the source spelling.
    """
    locale = _article_locale(locale)
    if locale not in {"zh-hans", "zh-hant", "zh-tw", "zh-hk"}:
        return title
    if locale == "zh-tw" and (
        label := (_GAME_TITLE_LABELS.get() or {}).get(title)
    ):
        return label
    return _script_converter(locale).convert(title)


@lru_cache(maxsize=4)
def _script_converter(locale: str) -> OpenCC:
    """Reuse the local dictionary for Chinese titles and leads.

    Returns:
        An OpenCC converter for the selected script or region.
    """
    return OpenCC(
        {
            "zh-hans": "t2s",
            "zh-hant": "s2t",
            "zh-tw": "s2tw",
            "zh-hk": "s2hk",
        }[locale],
    )


@lru_cache(maxsize=2)
def _regional_converter(language: str) -> OpenCC:
    """Reuse a local converter for regional Chinese content.

    Returns:
        The local OpenCC converter for the requested regional variant.
    """
    return OpenCC("t2tw" if language == "zh-tw" else "t2hk")


def pageviews_url(item: Record, day: str) -> str:
    """Link thirty inclusive days ending on the measured day.

    Returns:
        A Pageviews Analysis URL with the exact source settings.
    """
    start = dt.date.fromisoformat(day) - dt.timedelta(days=29)
    return local_url(
        "https://pageviews.wmcloud.org/",
        project="zh.wikipedia.org",
        platform="all-access",
        agent="user",
        start=start.isoformat(),
        end=day,
        pages=item["title"],
    )


def pageview_periods(
    item: Record, pageviews: Record
) -> Iterator[tuple[str, Record, str | None]]:
    """Pair each saved ranking with its Pageviews Analysis window.

    Yields:
        The measured period, its counts and a link when both bounds
        are known. The day, month and year have independent rankings.
    """
    day = pageviews["date"]
    yield day, item, pageviews_url(item, day)

    def monthly_link(start: str, end: str) -> str:
        return local_url(
            "https://pageviews.wmcloud.org/",
            start=start,
            end=end,
            project="zh.wikipedia.org",
            pages=item["title"],
        )

    if month := item.get("monthly"):
        end = month["date"]
        first = dt.date.fromisoformat(end + "-01") - relativedelta(months=11)
        yield end, month, monthly_link(first.strftime("%Y-%m"), end)
    if year := item.get("yearly"):
        start = item.get("creation_month")
        end = pageviews.get("previous_month")
        url = (
            monthly_link(start, end)
            if start and end and start <= end
            else None
        )
        yield year["date"], year, url


def duration(
    seconds: object,
    interface: Interface,
    *,
    running: bool = False,
) -> str:
    """Format execution durations with explicit localized units.

    Returns:
        Days, hours, minutes, and seconds, omitting leading zero units.
        Completed values retain hundredths; active work uses whole
        seconds and an ellipsis. Unknown observations stay explicit.
    """
    if (
        not isinstance(seconds, (int, float))
        or not math.isfinite(seconds)
        or seconds < 0
    ):
        return "—"
    whole = (
        math.floor(seconds)
        if running
        else math.floor(seconds * 100 + 0.5) / 100
    )
    days, rest = divmod(whole, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, remainder = divmod(rest, 60)
    unit = (
        "days"
        if days
        else "hours"
        if hours
        else "minutes"
        if minutes
        else "seconds"
    )
    label = interface.text(
        f"duration.{unit}",
        days=int(days),
        hours=int(hours),
        minutes=int(minutes),
        seconds=str(int(remainder)) if running else f"{remainder:.2f}",
    )
    return label + ("…" if running else "")


def readable_size(size: int) -> str:
    """Format binary file sizes for the daily-log listing.

    Returns:
        A binary-unit size label with useful display precision.
    """
    amount = float(size)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    boundary = 1024
    unit = 0
    while amount >= boundary and unit < len(units) - 1:
        amount /= boundary
        unit += 1
    return f"{size} B" if unit == 0 else f"{amount:.1f} {units[unit]}"
