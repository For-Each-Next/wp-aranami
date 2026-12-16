"""Fetch Wikimedia daily pageviews and site-wide article top ranks.

Use :func:`fetch_data` for one page's typed observations,
:func:`fetch_data_dataframe` for the same data as an eager Polars
DataFrame. All date ranges are half-open and include ``start`` but
exclude ``stop``.

Use :func:`fetch_project_total` to verify all 24 UTC site-wide hours
and return their measured human-traffic total for readiness checks.

Use :func:`fetch_top_dataframe` to rank articles from the official daily
or calendar-month top-1,000 list, excluding non-article pages.
The verified source references are in ``docs/development.md``.
Unavailable supported lists raise an error so callers can defer updates;
unsupported intervals have no ranks.
Use :func:`article_rank_filter` to apply the same Topviews article
classification to another title column without fetching page contents.
The dashboard also reads the annual files published by Topviews.
Their years are independent of the Analytics API's supported periods.
"""

from __future__ import annotations

__all__ = (
    "DailyPageviews",
    "IncompletePageviewsDayError",
    "TopPageviews",
    "article_rank_filter",
    "fetch_data",
    "fetch_data_dataframe",
    "fetch_project_total",
    "fetch_top_dataframe",
    "parse_top_observation",
)

import datetime as dt
import gzip
import json
import urllib.error
import urllib.parse
import urllib.request
from calendar import monthrange
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

import polars as pl
import pywikibot

from shared.identity import USER_AGENT
from shared.pageview_sources import ANNUAL_SELECTORS, top_list_url
from shared.sources import pageviews_rate
from shared.sources.cycle import read_top_pageviews
from shared.support.activity import report_activity

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pywikibot.site import BaseSite


_DATA_FRAME_SCHEMA: Final[pl.Schema] = pl.Schema(
    {
        "page": pl.String,
        "date": pl.Date,
        "pageview": pl.Int64,
    },
)
_TOP_FRAME_SCHEMA: Final[pl.Schema] = pl.Schema(
    {"title": pl.String, "top": pl.Int64},
)
# Topviews' config/topviews_excludes.yaml was verified on 2026-10-18.
_TOP_LIMIT = 1000
_TOP_BYTES = 1024 * 1024
_MAX_VIEWS = 2**64 - 1
_TOPVIEWS_EXCLUDED_TITLES: Final[frozenset[str]] = frozenset({"XHamster"})


@dataclass(frozen=True, slots=True)
class DailyPageviews:
    """Store one daily pageview observation.

    Attributes:
        date: UTC calendar date of the observation.
        pageview: Views recorded for the page on that date.
    """

    date: dt.date
    pageview: int


@dataclass(frozen=True, slots=True)
class TopPageviews:
    """Retain one validated complete site-wide top-list observation.

    Attributes:
        project: Wikimedia hostname requested from the API.
        period: Year, month and day selectors. Use all-days for a month
            and all-months with all-days for a Topviews annual file.
        articles: Normalized titles, source ranks, and observed views.
    """

    project: str
    period: tuple[str, str, str]
    articles: pl.DataFrame

    def clone(self) -> TopPageviews:
        """Return this observation with an independent frame.

        Returns:
            Detached frame sharing immutable column buffers.
        """
        return TopPageviews(self.project, self.period, self.articles.clone())


class IncompletePageviewsDayError(ValueError):
    """Signal site-wide observations missing one or more UTC hours."""


def fetch_data(
    site: BaseSite,
    page: str,
    start: dt.date,
    stop: dt.date,
) -> list[DailyPageviews]:
    """Fetch one page's daily observations.

    Wikimedia may omit dates with no observations. An API response with
    no observations, including HTTP 404, therefore produces an empty
    list.

    Args:
        site: Site whose hostname identifies the Wikimedia project.
        page: Raw page title, such as ``"Video game"``.
        start: First UTC date to include.
        stop: First UTC date to exclude.

    Returns:
        Materialized daily observations in API order.

    Raises:
        urllib.error.URLError: If the Wikimedia request fails for a
            reason other than HTTP 404.
    """  # ruff: ignore[docstring-extraneous-exception]
    project = site.hostname().strip().lower()
    normalized_page = page.strip()
    return _request_daily_pageviews(project, normalized_page, start, stop)


def fetch_data_dataframe(
    site: BaseSite,
    page: str,
    start: dt.date,
    stop: dt.date,
) -> pl.DataFrame:
    """Fetch one page's daily observations into a typed DataFrame.

    Args:
        site: Site whose hostname identifies the Wikimedia project.
        page: Raw page title, such as ``"Video game"``.
        start: First UTC date to include.
        stop: First UTC date to exclude.

    Returns:
        Observations with ``page``, ``date``, and ``pageview`` columns.
        An empty API response produces a typed empty frame.

    Raises:
        urllib.error.URLError: If the Wikimedia request fails for a
            reason other than HTTP 404.
    """  # ruff: ignore[docstring-extraneous-exception]
    normalized_page = page.strip()
    raw_data = fetch_data(site, normalized_page, start, stop)
    data = [
        (normalized_page, observation.date, observation.pageview)
        for observation in raw_data
    ]
    return pl.DataFrame(data, schema=_DATA_FRAME_SCHEMA, orient="row")


def fetch_project_total(site: BaseSite, day: dt.date) -> int:
    """Read a site's total only when all 24 UTC hours are published.

    Use this publication signal alongside the daily top list and article
    probes. It does not establish coverage for individual articles.
    Make one rate-limited request and never substitute another date.

    Args:
        site: Wiki whose hostname identifies the requested project.
        day: Complete UTC day to inspect.

    Returns:
        Measured site-wide human pageviews, including observed zero.

    Raises:
        urllib.error.URLError: The request failed or the day is absent.
        urllib.error.HTTPError: The upstream request failed.
        IncompletePageviewsDayError: Some UTC hours are not published.
        TypeError: The payload has invalid containers.
        ValueError: The payload is malformed or for another day.
    """  # ruff: ignore[docstring-extraneous-exception]
    project = site.hostname().strip().lower()
    stamp = day.strftime("%Y%m%d")
    report_activity(
        "pageviews",
        "site_traffic",
        wiki=project,
        date=day,
    )
    base = "https://wikimedia.org/api/rest_v1/metrics/pageviews/aggregate/"
    # ruff: ignore[suspicious-url-open-usage]
    request = urllib.request.Request(
        f"{base}{project}/all-access/user/hourly/{stamp}00/{stamp}23",
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        pageviews_rate.wait_for_pageviews_request()
        # ruff: ignore[suspicious-url-open-usage]
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        error.close()
        raise
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        message = "Malformed Wikimedia hourly project totals."
        raise TypeError(message)
    hours = {f"{stamp}{hour:02}" for hour in range(24)}
    expected = {
        "project": project.removesuffix(".org"),
        "access": "all-access",
        "agent": "user",
        "granularity": "hourly",
    }
    total = 0
    for item in items:
        if not isinstance(item, dict) or any(
            item.get(key) != value for key, value in expected.items()
        ):
            message = "Wikimedia hourly project total does not match request."
            raise ValueError(message)
        timestamp, views = item.get("timestamp"), item.get("views")
        if not isinstance(timestamp, str) or timestamp not in hours:
            message = "Unexpected or duplicate Wikimedia project hour."
            raise ValueError(message)
        if type(views) is not int or views < 0:
            message = "Wikimedia hourly project total is not a valid count."
            raise ValueError(message)
        hours.remove(timestamp)
        total += views
    if hours:
        message = "Wikimedia project totals do not cover all 24 UTC hours."
        raise IncompletePageviewsDayError(message)
    return total


def fetch_top_dataframe(
    site: BaseSite,
    start: dt.date,
    stop: dt.date,
) -> pl.DataFrame:
    """Fetch site-wide article ranks for a day or calendar month.

    Apply Topviews' namespace, main-page, and false-positive exclusions
    to Wikimedia's top-1,000 list, then number the retained articles
    from one in their original rank order. Normalize underscores to
    spaces in titles. Unsupported intervals, including complete years,
    produce a typed empty frame; missing
    supported lists raise an error. Absence from an available list does
    not establish a rank or zero views.
    Make one request attempt without retrying transport failures.
    An active source cycle reuses a complete parsed observation for the
    same project and period, applying this site's metadata separately.

    Args:
        site: Site whose hostname identifies the Wikimedia project.
        start: First UTC date to include.
        stop: First UTC date to exclude.

    Returns:
        Article ranks with ``title`` and ``top`` columns. A valid list
        containing only non-article pages produces a typed empty frame.

    Raises:
        urllib.error.HTTPError: If the requested list is not available.
        urllib.error.URLError: If the request fails.
        TypeError: If response containers have unexpected types.
        ValueError: If metadata differs from the requested period or the
            response is empty or has invalid ranks or duplicate titles.
    """  # ruff: ignore[docstring-extraneous-exception]
    period = _top_period(start, stop)
    if period is None:
        return pl.DataFrame(schema=_TOP_FRAME_SCHEMA)
    observation = fetch_top_observation(site.hostname(), period)
    if observation is None or observation.articles.is_empty():
        message = "Wikimedia top-pageviews list is not available yet"
        raise ValueError(message)
    ranks = observation.articles.select(
        "title",
        pl.col("source_rank").cast(pl.Int64).alias("top"),
    )
    return _article_top_ranks(site, ranks)


def fetch_top_observation(
    hostname: str,
    period: tuple[str, str, str],
) -> TopPageviews | None:
    """Read a validated site-wide top list using the shared cache.

    Returns:
        Validated raw ranks and views, or none for an absent result.
    """
    project = hostname.strip().lower()
    return read_top_pageviews(
        project,
        period,
        lambda: parse_top_observation(
            _request_top_payload(project, period),
            project,
            period,
        ),
    )


def _request_top_payload(
    project: str,
    period: tuple[str, str, str],
) -> object:
    """Fetch one decoded top-list payload without retrying failures.

    Args:
        project: Normalized Wikimedia project hostname.
        period: Exact date, month or annual dataset selectors.

    Returns:
        The decoded API payload for consumer-specific validation.

    Raises:
        urllib.error.HTTPError: The requested top list is unavailable.
        ValueError: The response is too large or from another dataset.
    """
    report_activity(
        "pageviews",
        "top_pages",
        wiki=project,
        target="/".join(period),
    )
    # ruff: ignore[suspicious-url-open-usage]
    request = urllib.request.Request(
        top_list_url(project, period),
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    pageviews_rate.wait_for_pageviews_request()
    try:
        # ruff: ignore[suspicious-url-open-usage]
        stream = urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as error:
        error.close()
        raise
    with stream as response:
        if (
            period[1:] == ANNUAL_SELECTORS
            and response.geturl() != request.full_url
        ):
            message = "Unexpected Topviews annual dataset URL."
            raise ValueError(message)
        body = response.read(_TOP_BYTES + 1)
    if len(body) > _TOP_BYTES:
        message = "The top-pageviews response exceeds its byte limit."
        raise ValueError(message)
    return json.loads(body)


def article_rank_filter(
    title: pl.Expr,
    namespaces: Iterable[str],
    mainpage: str,
) -> pl.Expr:
    """Keep articles using Topviews' default title exclusions.

    Exclude known namespace prefixes, the main page and its short title,
    and Topviews' verified global false-positive titles. Other article
    redirects retain their separate counts. This classification needs
    only site metadata and never reads individual page contents.

    Args:
        title: Expression containing normalized titles with spaces.
        namespaces: Namespace names from the site's metadata.
        mainpage: Configured main-page title with spaces.

    Returns:
        Boolean expression selecting titles eligible for article ranks.
    """
    prefixes = {name for name in namespaces if name} | {
        "Wikipedia",
        "Special",
        "Sp?cial",
    }
    excluded = _TOPVIEWS_EXCLUDED_TITLES | {mainpage}
    if ":" in mainpage:
        excluded |= {mainpage.split(":")[1]}
    namespace_page = title.str.contains(":", literal=True) & (
        title.str.split(":").list.first().is_in(sorted(prefixes))
    )
    return ~namespace_page & ~title.is_in(sorted(excluded))


def _article_top_ranks(site: BaseSite, ranks: pl.DataFrame) -> pl.DataFrame:
    """Exclude non-articles before numbering the site's article ranks.

    Apply Topviews' namespace and main-page exclusions, retaining
    article titles with colons that are not namespace prefixes.
    Classification does not fetch individual page contents.

    Args:
        site: Site whose namespace and main-page metadata apply.
        ranks: Validated titles and original API ranks.

    Returns:
        Main-namespace articles other than the main page, ordered and
        numbered contiguously from one with the public top-list schema.
    """
    mainpage = pywikibot.Page(site, site.siteinfo["mainpage"]).title()
    namespaces = (
        namespace["*"] for namespace in site.siteinfo["namespaces"].values()
    )
    return (
        ranks
        .filter(article_rank_filter(pl.col("title"), namespaces, mainpage))
        .sort("top", maintain_order=True)
        .drop("top")
        .with_row_index("top", offset=1)
        .select("title", pl.col("top").cast(pl.Int64))
    )


def _top_period(
    start: dt.date,
    stop: dt.date,
) -> tuple[str, str, str] | None:
    """Map an exact day or calendar month to API path components.

    Args:
        start: First UTC date included in the interval.
        stop: First UTC date excluded from the interval.

    Returns:
        Year, month, and day selectors, or None for unsupported ranges
        such as rolling months and complete years.
    """
    if stop == start + dt.timedelta(days=1):
        return start.strftime("%Y"), start.strftime("%m"), start.strftime("%d")
    if start.day == 1 and stop == start + dt.timedelta(
        days=monthrange(start.year, start.month)[1],
    ):
        return start.strftime("%Y"), start.strftime("%m"), "all-days"
    return None


def parse_top_observation(
    payload: object,
    project: str,
    period: tuple[str, str, str],
) -> TopPageviews | None:
    """Validate and normalize a complete official top-pageviews list.

    Args:
        payload: Decoded source JSON, or none for an HTTP 404.
        project: Normalized hostname identifying the requested site.
        period: Expected date, month or annual dataset selectors.

    Returns:
        Typed source ranks, titles, and view counts, or none for an
        explicitly absent period. An available empty list stays empty.

    Raises:
        TypeError: The response has invalid container types.
        ValueError: Source metadata or article observations are invalid.
    """
    if payload is None:
        return None
    if period[1:] == ANNUAL_SELECTORS:
        # The Topviews importer writes one array per project and year.
        # Its file URL carries the identity and ranks are sequential.
        articles = _top_articles(payload)
        if articles["source_rank"].to_list() != list(
            range(1, articles.height + 1)
        ):
            message = "Unexpected Topviews annual ranking order."
            raise ValueError(message)
        return TopPageviews(project, period, articles)
    if not isinstance(payload, dict) or not isinstance(
        payload.get("items"),
        list,
    ):
        message = "Malformed Wikimedia top-pageviews response"
        raise TypeError(message)
    items = payload["items"]
    if not items:
        return None
    if len(items) != 1:
        message = "Expected one Wikimedia top-pageviews period"
        raise ValueError(message)
    item = items[0]
    expected = {
        "project": project.removesuffix(".org"),
        "access": "all-access",
        "year": period[0],
        "month": period[1],
        "day": period[2],
    }
    if not isinstance(item, dict) or any(
        item.get(key) != value for key, value in expected.items()
    ):
        message = "Wikimedia top-pageviews period does not match request"
        raise ValueError(message)
    return TopPageviews(project, period, _top_articles(item.get("articles")))


def _top_articles(articles: object) -> pl.DataFrame:
    """Validate source article records and normalize their identities.

    Args:
        articles: Untrusted records from one API top list.

    Returns:
        Complete typed source observations in their original order.

    Raises:
        TypeError: An article record is not an object.
        ValueError: The list or one of its observations is invalid.
    """
    if not isinstance(articles, list) or len(articles) > _TOP_LIMIT:
        message = "Malformed Wikimedia top-pageviews articles"
        raise ValueError(message)
    rows = []
    for article in articles:
        if not isinstance(article, dict):
            message = "Malformed Wikimedia top-pageviews article"
            raise TypeError(message)
        title, rank, views = (
            article.get("article"),
            article.get("rank"),
            article.get("views"),
        )
        if not isinstance(title, str) or not title.replace("_", " ").strip():
            message = "Invalid Wikimedia top-pageviews title, rank, or views"
            raise ValueError(message)
        if (
            type(rank) is not int
            or not 1 <= rank <= _TOP_LIMIT
            or type(views) is not int
            or not 0 <= views <= _MAX_VIEWS
        ):
            message = "Invalid Wikimedia top-pageviews title, rank, or views"
            raise ValueError(message)
        rows.append((title.replace("_", " ").strip(), rank, views))
    frame = pl.DataFrame(
        rows,
        schema={
            "title": pl.String,
            "source_rank": pl.UInt32,
            "views": pl.UInt64,
        },
        orient="row",
    )
    if frame.get_column("title").n_unique() != frame.height:
        message = "Duplicate Wikimedia top-pageviews titles"
        raise ValueError(message)
    return frame


def _build_request(
    project: str,
    page: str,
    start: dt.date,
    stop: dt.date,
) -> urllib.request.Request:
    """Build a Pageviews request from normalized arguments.

    The caller supplies normalized values; this helper does not validate
    them.

    Args:
        project: Wikimedia project domain identifying the data source.
        page: Page title to percent-encode as one URL path segment.
        start: First UTC date included in the request.
        stop: First UTC date excluded from the request. One day is
            subtracted for the API's inclusive end bound.

    Returns:
        A GET request to Wikimedia's daily all-access user endpoint with
        compressed JSON acceptance and Aranami identification headers.
    """
    inclusive_end = stop - dt.timedelta(days=1)
    base = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
    segments = (
        project,
        "all-access",
        "user",
        urllib.parse.quote(page, safe=""),
        "daily",
        start.strftime("%Y%m%d00"),
        inclusive_end.strftime("%Y%m%d00"),
    )
    # ruff: ignore[suspicious-url-open-usage]
    request = urllib.request.Request(
        f"{base}{'/'.join(segments)}",
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": USER_AGENT,
        },
    )
    return request


def _request_daily_pageviews(
    project: str,
    page: str,
    start: dt.date,
    stop: dt.date,
) -> list[DailyPageviews]:
    """Make one attempt to fetch daily Pageviews observations.

    HTTP 404 produces no observations. Other transport and response
    decoding errors propagate to the caller.

    Args:
        project: Wikimedia project domain identifying the data source.
        page: Normalized page title to request.
        start: First UTC date included in the request.
        stop: First UTC date excluded from the request.

    Returns:
        Decoded daily observations in API order, or an empty list for
        HTTP 404.
    """
    report_activity(
        "pageviews",
        "article_traffic",
        wiki=project,
        target=page,
        references=(("page", page),),
        date=start,
    )
    request = _build_request(project, page, start, stop)
    return _open_request(request)


def _open_request(
    request: urllib.request.Request,
) -> list[DailyPageviews]:
    """Open and decode a prepared Pageviews request.

    Successful response bodies and HTTP 404 error bodies are closed
    before this helper returns.

    Args:
        request: Prepared Wikimedia daily Pageviews request to open.

    Returns:
        Decoded daily observations in payload order, or an empty list
        for HTTP 404.

    Raises:
        urllib.error.HTTPError: If opening the request raises an HTTP
            error other than 404.
        TypeError: Response containers or measurement types are invalid.
        ValueError: The payload has invalid or duplicate measurements.
    """
    try:
        pageviews_rate.wait_for_pageviews_request()
        # ruff: ignore[suspicious-url-open-usage]
        with urllib.request.urlopen(request) as response:
            body = response.read()
            encoding = response.headers.get("Content-Encoding", "")
    except urllib.error.HTTPError as error:
        if error.code == HTTPStatus.NOT_FOUND:
            error.close()
            return []
        raise

    if encoding.lower() == "gzip":
        body = gzip.decompress(body)
    payload = json.loads(body)
    if not isinstance(payload, dict) or not isinstance(
        payload.get("items"),
        list,
    ):
        message = "Malformed Wikimedia daily pageviews response"
        raise TypeError(message)
    observations: list[DailyPageviews] = []
    dates: set[dt.date] = set()
    for item in payload["items"]:
        timestamp = item.get("timestamp") if isinstance(item, dict) else None
        views = item.get("views") if isinstance(item, dict) else None
        if not isinstance(timestamp, str) or type(views) is not int:
            message = "Invalid Wikimedia daily pageviews measurement types"
            raise TypeError(message)
        if (
            len(timestamp) != 10  # ruff: ignore[magic-value-comparison]
            or not timestamp.isascii()
            or not timestamp.isdigit()
            or not timestamp.endswith("00")
            or views < 0
        ):
            message = "Invalid Wikimedia daily pageviews measurement"
            raise ValueError(message)
        observation_date = dt.date(
            int(timestamp[0:4]),
            int(timestamp[4:6]),
            int(timestamp[6:8]),
        )
        if observation_date in dates:
            message = "Duplicate Wikimedia daily pageviews date"
            raise ValueError(message)
        dates.add(observation_date)
        observations.append(
            DailyPageviews(observation_date, views),
        )
    return observations
