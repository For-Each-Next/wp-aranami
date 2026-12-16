"""Serve saved website data and live status on Toolforge with FastAPI.

Run ``python -m webservice.server`` as the private web backend. Requests
read fixed assets and validated runtime snapshots.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import re
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from http import HTTPStatus
from inspect import iscoroutinefunction
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from polars.exceptions import PolarsError
from starlette.responses import Response, StreamingResponse
lazy import uvicorn

from data.articles import (
    assessment_history,
    badges,
    quality_history,
    quality_pages,
    query_index,
    revision_timeline,
)
from data.articles.article_query import ArticleQuery, QueryOptions
from data.caching import consistency as consistency_cache, dashboard_visibility
from data.caching.game_titles import (
    DEFAULT_PATH as GAME_TITLES_PATH,
    read_game_title_labels,
)
from data.caching.http_views import Document, PreparedViews
from data.consistency import current_history_checks, review_repair
from data.newsletter.observations import OBSERVATIONS_PATH
from data.newsletter.publication import (
    FIRST_MANAGED_ISSUE,
    archive_window,
    issue_retired,
)
from data.parquet_preview import PAGE_SIZE, PAGE_SIZES
from data.paths import flat_path
from data.revision_queue import settled_epoch
from data.revisions import RevisionStore
from data.runtime.completion import new_pages_completion_path
from data.runtime.events import event_extra
from data.runtime.log_store import (
    available_logs,
    log_selection,
    open_log,
    read_activity,
)
from data.runtime.logs import open_run_log
from data.runtime.operational_status import read_live_status
from data.runtime.status import (
    WEB_STATUS_NAME,
    StatusReadCache,
    get_boot_id,
    read_status,
    read_web_status,
    save_status,
)
from data.website import (
    dashboard_forecasts,
    homepage_observations,
    read_snapshot,
    validate_dashboard_snapshot,
)
from shared.article_query import QuerySyntaxError, parse, uses_wiki
from shared.config import routine_configuration
from shared.deployment import project_revision, project_version, resource_root
from shared.newsletter import Issue
from shared.support.dates import parse_iso_date
from shared.support.files import file_identity, open_regular
from shared.toolforge.jobs import PAGEVIEWS
from shared.toolforge.state import (
    ACTIVE_PATH,
    GROUPED_PATH,
    SCHEDULES_PATH,
    article_data_cycle,
    workload_receipt_path,
)
from webservice import (
    article_badges,
    browser,
    enwiki_articles,
    prepared_pages,
    reader_observations,
)
from webservice.asgi import (
    Buffering,
    LiveSocket,
    SocketDisconnectError,
    Website,
)
from webservice.assessment_history import chart_data
from webservice.asset_cache import AssetCache
from webservice.consistency import (
    CHECKS_HISTORY_MEDIA_TYPE,
    CHECKS_QUERY_FIELDS,
    ChecksView,
    ChecksWorklists,
    history_selection,
)
from webservice.consistency_review import (
    current_repair_actions,
    observed_repair_heads,
    repair_is_current,
    repair_payload,
)
from webservice.datasets import DatasetSelectionError, read_dataset
from webservice.http import accepts_gzip, encoded_response, read_only_headers
from webservice.job_history import (
    REPORTS_PAGE_SIZE,
    REPORTS_PAGE_SIZES,
    dataset_link_scope,
)
from webservice.live import LiveFeed
from webservice.newsletter_charts import (
    CHART_BASENAME,
    CHART_DIRECTORY,
    CHART_GENERATION,
    CHART_NAME,
    CHART_ROUTE,
    FONT_ASSETS,
    SOURCE_HAN_FONT_FILES,
    available_charts,
)
from webservice.page_cache import PageCache, PageDocument
from webservice.quality_directory import (
    DirectorySearchError,
    decode_query,
    default_selection,
    encode_directory_query,
    read_directory,
)
from webservice.quality_history import (
    ENGLISH_ROUTE as ENGLISH_QUALITY_HISTORY_ROUTE,
    FILTER_FIELDS as QUALITY_HISTORY_FILTER_FIELDS,
    MAX_QUERY_FIELDS as QUALITY_HISTORY_QUERY_FIELDS,
    ROUTE as QUALITY_HISTORY_ROUTE,
)
from webservice.quality_site import EnglishArticleInterface
lazy from data.caching import repair_metadata
lazy from data.newsletter.archive import (
    DEFAULT_PATH as DRAFT_ARCHIVE_PATH,
    NewsletterDraftArchive,
)
lazy from data.newsletter.historical import (
    historical_identity,
    with_canonical_dyk_series,
)
lazy from data.newsletter.schema import (
    preview_recent_deaths,
    read_newsletter_data,
    with_homepage_forecasts,
)
lazy from updater.services.newsletter import render_issue
lazy from updater.services.newsletter_editorial import render_annual_feature
lazy from webservice import pages, quality_history_directory
lazy from webservice.presentation import (
    Interface,
    local_url,
    select_locale,
    title_display_scope,
)
lazy from webservice.quality_history import (
    page_selection as quality_history_selection,
)

if TYPE_CHECKING:
    from collections.abc import (
        AsyncIterator,
        Callable,
        Iterable,
        Iterator,
        Sequence,
    )
    from typing import BinaryIO

    from starlette.types import Receive, Scope, Send

    from webservice.asset_cache import Asset
    from webservice.quality_history_directory import QualityArticle


_ASSETS = resource_root("webservice") / "public_html"
_MAX_BYTES = 8 * 1024 * 1024
_MAX_QUERY_BYTES = 4096
_MAX_DIRECTORY_QUERY_BYTES = 7600
_DIRECTORY_PAGE_WAIT_SECONDS = 10
_CONTRIBUTOR_WAIT_SECONDS = 3
_CONTRIBUTOR_PREFERENCE = f"wait={_CONTRIBUTOR_WAIT_SECONDS}"
_ARTICLE_QUERY_PATH = "/article-list/query/"
_DIRECTORY_RESOURCE = re.compile(
    r"/article-list/resources/(en|zh-hans|zh-hant)/"
    r"(0|all)/current/(directory-[0-9a-f]{64}\.json)",
)
_ENWIKI_DIRECTORY_RESOURCE = re.compile(
    re.escape(enwiki_articles.DIRECTORY_ROUTE) + r"(en|zh-hans|zh-hant)"
)
_MAX_QUERY_FIELDS = 12
# Each selected language adds a separate native checkbox field.
_MAX_BADGE_QUERY_FIELDS = _MAX_QUERY_FIELDS + _MAX_QUERY_BYTES // len(
    "edition=x&"
)
_QUALITY_HISTORY_PAGES = {
    QUALITY_HISTORY_ROUTE: ("zhwiki", quality_history.DIRECTORY_PATH),
    ENGLISH_QUALITY_HISTORY_ROUTE: (
        "enwiki",
        quality_history.ENGLISH_DIRECTORY_PATH,
    ),
}
_PAGE_QUERY_FIELDS = {
    "/checks/": _MAX_QUERY_FIELDS,
    article_badges.ROUTE: _MAX_BADGE_QUERY_FIELDS,
    enwiki_articles.ROUTE: enwiki_articles.MAX_QUERY_FIELDS,
    **dict.fromkeys(_QUALITY_HISTORY_PAGES, QUALITY_HISTORY_QUERY_FIELDS),
}
_MAX_HEADER_BYTES = 64 * 1024
_MAX_PORT = 65535
_CHUNK_BYTES = 64 * 1024
_MAX_CHART_FONT_BYTES = 32 * 1024 * 1024
_SOCKET_CLIENTS = 16
_SOCKET_MESSAGE_BYTES = 512
_SOCKET_HEARTBEAT_SECONDS = 15
_SOCKET_SEND_SECONDS = 5
_WEB_HEARTBEAT_SECONDS = 30
_LOGGER = logging.getLogger(__name__)
_LANGUAGES = {"en": "English", "zh-hans": "简体中文", "zh-hant": "繁体中文"}
_LANGUAGE_COOKIE = "aranami-language"


_PAGE_ROUTES = json.loads(
    (resource_root("webservice") / "page_routes.json").read_bytes(),
)
_ATTRIBUTION_PATHS = tuple(_PAGE_ROUTES["attributions"])
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/vnd.microsoft.icon",
}
_BITMAP_SVG_PATHS = frozenset({
    "/assets/images/aranami-wordmark.svg",
    "/assets/images/aranami.svg",
    "/assets/images/favicon.svg",
})


def _saved_identities(paths: Iterable[Path]) -> tuple:
    """Observe saved files and tolerate temporarily unavailable paths.

    Returns:
        One identity per input path in the caller's order.
    """
    identities = []
    for path in paths:
        try:
            identities.append(file_identity(path))
        except OSError:
            identities.append(None)
    return tuple(identities)


def _newsletter_selection(
    parameters: dict[str, list[str]],
    automatic_issue: Issue,
) -> tuple[Issue, dt.date | None]:
    """Validate a newsletter issue and optional saved data date.

    Returns:
        The selected issue and completed data date, if supplied.

    Raises:
        ValueError: Controls repeat or fall outside the reporting dates.
    """
    if set(parameters) - {"issue", "date", "feature_date"} or any(
        len(values) != 1 for values in parameters.values()
    ):
        message = "Choose one newsletter issue and data date."
        raise ValueError(message)
    day = None
    if "date" in parameters and "feature_date" in parameters:
        message = "Choose only one newsletter data date."
        raise ValueError(message)
    if "date" in parameters or "feature_date" in parameters:
        value = parameters["date" if "date" in parameters else "feature_date"][
            0
        ]
        day = parse_iso_date(value)
        if day is None:
            message = "Newsletter dates require YYYY-MM-DD."
            raise ValueError(message)
    issue = (
        Issue.parse(parameters["issue"][0])
        if "issue" in parameters
        else Issue.parse(f"{day.year + 1}-01")
        if day is not None and "feature_date" in parameters
        else Issue.upcoming(day)
        if day is not None
        else automatic_issue
    )
    start = dt.date(issue.year - 1, 1, 1) if issue.month == 1 else issue.start
    if day is not None and not start <= day < issue.end:
        message = (
            "The saved date must belong to the selected reporting period."
        )
        raise ValueError(message)
    if "feature_date" in parameters and issue.month != 1:
        message = "Annual feature dates require a January issue."
        raise ValueError(message)
    return issue, day


@dataclass(frozen=True, slots=True)
class _NewsletterContext:
    """Keep one UTC date and saved issue plan for each request."""

    today: dt.date
    scheduled: Issue
    automatic: Issue
    retained: dict | None
    read_error: bool

    @property
    def lifecycle(self) -> dict:
        """Saved publication states when available."""
        return (self.retained or {}).get("lifecycle") or {}

    def public_issue(self, issue: str) -> bool:
        """Check whether the draft or archive remains visible.

        Returns:
            Whether the current UTC date allows this issue to be read.
        """
        window = archive_window(self.lifecycle, issue)
        return not issue_retired(issue, self.today) and (
            window is None or window[0] <= self.today < window[1]
        )


def _newsletter_default(
    scheduled: Issue,
    lifecycle: dict,
    today: dt.date,
) -> Issue:
    """Select the oldest pending managed draft after the rollover.

    Returns:
        A started pending issue or the next open calendar issue.
    """
    closed = {"published", "cancelled"}
    states = lifecycle.get("states", {})
    first = Issue.parse(FIRST_MANAGED_ISSUE)
    if today >= first.end:
        for value in lifecycle.get("active", []):
            active = Issue.parse(value)
            if value >= FIRST_MANAGED_ISSUE and active.start <= today:
                return active
        if states.get(first.value) not in closed:
            return first
    while states.get(scheduled.value) in closed:
        scheduled = Issue.parse(scheduled.next)
    return scheduled


def _newsletter_choices(
    archive: NewsletterDraftArchive,
    selected: Issue,
    context: _NewsletterContext,
) -> list[str]:
    """Offer unpublished drafts and an early annual feature.

    Returns:
        Calendar, retained, and captured choices not known to be closed.
    """
    automatic = context.automatic
    choices = {
        automatic.previous,
        automatic.value,
        context.scheduled.value,
        selected.value,
    }
    annual = Issue.parse(f"{automatic.year + int(automatic.month != 1)}-01")
    if annual.value not in choices and archive.feature_dates(annual):
        choices.add(annual.value)
    lifecycle = context.lifecycle
    states = lifecycle.get("states", {})
    candidates = (
        choices
        | set((context.retained or {}).get("issues", {}))
        | set(lifecycle.get("active", []))
    )
    return sorted(
        choice
        for choice in candidates
        if states.get(choice) not in {"published", "cancelled"}
        and context.public_issue(choice)
    )


def _newsletter_archives(context: _NewsletterContext) -> list[str]:
    """List frozen publications within their public year.

    Returns:
        Available archived issues in descending issue order.
    """
    issues = (context.retained or {}).get("issues", {})
    return sorted(
        (
            value
            for value in context.lifecycle.get("publication_dates", {})
            if value >= FIRST_MANAGED_ISSUE
            and value in issues
            and issues[value].get("available")
            and context.public_issue(value)
        ),
        reverse=True,
    )


def _newsletter_feature(  # ruff: ignore[too-many-arguments]
    archive: NewsletterDraftArchive,
    issue: Issue,
    requested: str | None,
    value: dict,
    current_facts: dict | None = None,
    *,
    runtime: Path,
) -> dict | None:
    """Select annual evidence for the shared newsletter data date.

    Returns:
        Annual selection metadata, or none for non-January issues.
    """
    if issue.month != 1:
        return None
    selected = requested
    review = (current_facts or {}).get("year_review")
    if (
        selected
        and current_facts
        and review
        and review["observation_end"]
        == (dt.date.fromisoformat(selected) + dt.timedelta(days=1)).isoformat()
    ):
        entry = {
            "year_review": review,
            "generated_at": current_facts["updated_at"],
        }
    else:
        entry = (
            archive.read_feature(issue, dt.date.fromisoformat(selected))
            if selected
            else None
        )
    if entry is not None:
        review = _newsletter_figures(issue, entry["year_review"], runtime)
        value["pages"] = [
            page for page in value["pages"] if page["label"] != "專題"
        ]
        value["pages"].append({
            "label": "專題",
            "title": f"WikiProject:電子遊戲/簡訊/{issue.value}/專題",
            "url": issue.page_url("專題"),
            "text": render_annual_feature(issue, review),
            "charts": available_charts(runtime, issue, review),
            "data_through": selected,
        })
        value["available"] = True
    return {
        "selected_date": selected,
        "generated_at": entry["generated_at"] if entry else None,
        "missing": selected is not None and entry is None,
    }


def _newsletter_figures(
    issue: Issue,
    review: dict,
    runtime: Path,
) -> dict:
    """Enrich an older annual review from validated canonical figures.

    Args:
        issue: Selected issue identifying the annual reporting year.
        review: Saved annual facts, including any prepared DYK series.
        runtime: Explicit runtime whose retained figures may be read.

    Returns:
        Original facts when already prepared or unavailable; otherwise
        a copied review with covered historical points. No saved facts
        or filesystem paths are changed.

    Raises:
        OSError: Existing canonical data cannot be safely read.
        ValueError: Existing canonical data fails validation.
    """  # ruff: ignore[docstring-extraneous-exception]
    if issue.month != 1:
        return review
    return with_canonical_dyk_series(runtime, review, issue.year - 1)


def _newsletter_facts(issue: Issue, facts: dict, runtime: Path) -> dict:
    """Supply canonical figure enrichment to an older full issue.

    Returns:
        A facts copy only when its annual review needs enrichment.
    """
    original = facts.get("year_review")
    if original is None:
        return facts
    review = _newsletter_figures(issue, original, runtime)
    return (
        {**facts, "year_review": review} if review is not original else facts
    )


def _newsletter_dates(
    archive: NewsletterDraftArchive,
    issue: Issue,
) -> list[str]:
    """List dates with saved quarterly or annual newsletter evidence.

    Returns:
        Sorted calendar choices within the issue's reporting period.
    """
    dates = archive.available_dates(issue)
    if issue.month == 1:
        dates = sorted(set(dates) | set(archive.feature_dates(issue)))
    return dates


def _newsletter_current_day(
    issue: Issue,
    facts: dict,
    dates: list[str],
) -> dt.date | None:
    """Match current facts to a saved quarterly or annual date.

    Returns:
        The captured day, or an early annual archive fallback.
    """
    boundary = dt.date.fromisoformat(facts["observation_end"])
    early_annual = issue.month == 1 and boundary <= issue.start
    if early_annual:
        boundary = dt.date.fromisoformat(
            (facts.get("year_review") or {}).get(
                "observation_end",
                facts["observation_end"],
            ),
        )
    day = boundary - dt.timedelta(days=1)
    if day.isoformat() in dates:
        return day
    return dt.date.fromisoformat(dates[-1]) if early_annual and dates else None


def _json(
    value: object,
    status: HTTPStatus = HTTPStatus.OK,
) -> Response:
    """Return validated metadata encoded as standard JSON."""
    return Response(
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode(),
        status_code=status,
        media_type="application/json; charset=utf-8",
    )


def _error(status: HTTPStatus) -> Response:
    """Return a JSON error without framework HTML templates."""
    return _json({"error": status.phrase}, status)


def _directory_query_error(error: ValueError) -> Response:
    """Return browser feedback for an invalid directory filter."""
    return _json(
        {"query_error": str(error), "offset": error.offset}
        if isinstance(error, QuerySyntaxError)
        else {"regex_error": True},
        HTTPStatus.UNPROCESSABLE_CONTENT,
    )


def _validate_request(request: Request) -> Response | None:
    """Return a rejection for unsafe requests, otherwise None."""
    if request.method not in {"GET", "HEAD"}:
        return _error(HTTPStatus.METHOD_NOT_ALLOWED)
    rejection = _request_size_error(request)
    if rejection is not None:
        return rejection
    try:
        query = request.scope.get("query_string", b"")
        target = urlsplit(request.scope["raw_path"].decode("ascii"))
    except ValueError, UnicodeError:
        return _error(HTTPStatus.BAD_REQUEST)
    if (
        target.scheme
        or target.netloc
        or target.fragment
        or len(query)
        > (
            _MAX_DIRECTORY_QUERY_BYTES
            if target.path
            in {
                _ARTICLE_QUERY_PATH,
                enwiki_articles.ROUTE,
                enwiki_articles.QUERY_ROUTE,
            }
            or _DIRECTORY_RESOURCE.fullmatch(target.path)
            or _ENWIKI_DIRECTORY_RESOURCE.fullmatch(target.path)
            else _MAX_QUERY_BYTES
        )
        or query.count(b"&")
        >= _PAGE_QUERY_FIELDS.get(target.path, _MAX_QUERY_FIELDS)
    ):
        return _error(HTTPStatus.BAD_REQUEST)
    if any(token in target.path for token in ("\\", "%", "//")) or any(
        part in {".", ".."} for part in target.path.split("/")
    ):
        return _error(HTTPStatus.NOT_FOUND)
    return None


def _request_size_error(request: Request) -> Response | None:
    """Bound headers and declared bodies without consuming input.

    Returns:
        A size or syntax rejection, or None for bounded input.
    """
    try:
        lengths = [
            value.decode("ascii")
            for name, value in request.scope["headers"]
            if name.lower() == b"content-length"
        ]
        length = int(lengths[0]) if lengths else 0
    except ValueError:
        return _error(HTTPStatus.BAD_REQUEST)
    if len(lengths) > 1 or length < 0:
        return _error(HTTPStatus.BAD_REQUEST)
    if length > _MAX_QUERY_BYTES:
        return _error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    if (
        sum(len(key) + len(value) for key, value in request.scope["headers"])
        > _MAX_HEADER_BYTES
    ):
        return _error(HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE)
    return None


class _AssetResponse(Response):
    """Mark encoded assets with conditional browser caching."""


def _asset_response(
    request: Request,
    asset: Asset,
    content_type: str,
    headers: dict[str, str],
) -> _AssetResponse:
    """Serve a cached resource with weak ETag and gzip negotiation.

    Returns:
        A conditional response or the representation the client accepts.
    """
    headers.update({"ETag": asset.etag, "Vary": "Accept-Encoding"})
    validators = {
        value.strip().removeprefix("W/")
        for value in request.headers.get("If-None-Match", "").split(",")
    }
    if "*" in validators or asset.etag.removeprefix("W/") in validators:
        return _AssetResponse(
            status_code=HTTPStatus.NOT_MODIFIED,
            headers=headers,
        )
    compressed = asset.gzip and accepts_gzip(
        request.headers.get("Accept-Encoding", ""),
    )
    if compressed:
        headers["Content-Encoding"] = "gzip"
    return _AssetResponse(
        asset.compressed if compressed else asset.content,
        media_type=content_type,
        headers=headers,
    )


def _response_policy(
    request: Request,
    response: Response,
) -> Response:
    """Return shared headers and gzip without buffering log streams."""
    public_headers = read_only_headers(
        response.status_code,
        websocket_origin="wss://aranami.toolforge.org",
    )
    if (
        isinstance(response, _AssetResponse)
        and request.scope["path"] in _BITMAP_SVG_PATHS
    ):
        public_headers["Content-Security-Policy"] = (
            "default-src 'none'; img-src data:; base-uri 'none'; "
            "frame-ancestors 'none'"
        )
    for name, value in public_headers.items():
        if name == "Cache-Control" and isinstance(
            response,
            _AssetResponse,
        ):
            continue
        response.headers[name] = value
    language = _explicit_language(request)
    if language is not None and not isinstance(response, _AssetResponse):
        response.set_cookie(
            _LANGUAGE_COOKIE,
            language,
            max_age=365 * 24 * 60 * 60,
            httponly=True,
            secure=request.headers.get("Host", "").split(":", 1)[0]
            == "aranami.toolforge.org"
            or request.scope["scheme"] == "https",
            samesite="lax",
        )
    if (
        not isinstance(response, StreamingResponse)
        and "Content-Disposition" not in response.headers
    ):
        if isinstance(
            response, (_AssetResponse, prepared_pages.PreparedResponse)
        ):
            content, headers = response.body, {}
        else:
            content, headers = encoded_response(
                bytes(response.body),
                request.headers.get("Accept-Encoding", ""),
            )
            vary = response.headers.get("Vary", "")
            response.headers["Vary"] = ", ".join(
                value for value in (vary, "Accept-Encoding") if value
            )
        if response.status_code != HTTPStatus.NOT_MODIFIED:
            response.headers["Content-Length"] = str(len(content))
        if "Content-Encoding" in headers:
            response.headers["Content-Encoding"] = headers["Content-Encoding"]
        response.body = b"" if request.method == "HEAD" else content

    return response


def _html(
    content: str,
    locale: str,
    status: int = HTTPStatus.OK,
) -> Response:
    """Return a complete localized page document."""
    return Response(
        content.encode(),
        status_code=status,
        media_type=(
            browser.PAGE_DATA_TYPE
            if browser.data_only()
            else "text/html; charset=utf-8"
        ),
        headers={
            "Content-Language": Interface(locale).language_tag,
            "Vary": "Accept, Accept-Language, Cookie",
        },
    )


def _explicit_language(request: Request) -> str | None:
    """Read one supported explicit language choice.

    Returns:
        The selected locale, or none for absent or invalid choices.
    """
    values = request.query_params.getlist("lang")
    return (
        values[0].lower()
        if len(values) == 1 and values[0].lower() in _LANGUAGES
        else None
    )


def _prepared_variant(
    request: Request, locale: str = "en"
) -> prepared_pages.Variant | None:
    """Match the same controls for queue admission and prepared reads.

    Returns:
        The selected variant, or none for a custom or invalid request.
    """
    if (
        request.scope["path"] != prepared_pages.DASHBOARD_API
        and "lang" in request.query_params
        and _explicit_language(request) is None
    ):
        return None
    return prepared_pages.select(request, locale)


def _browser_request(request: Request) -> tuple[Request, str | None]:
    """Select the document representation and normalize its route query.

    Returns:
        The normalized request and an optional Vue fallback URL.
    """
    query = request.query_params
    path = request.scope["path"]
    mode = query.getlist("render")
    eager_article_list = path in {
        "/article-list/",
        "/quality-authorship/",
        enwiki_articles.ROUTE,
    } and mode == ["html"]
    parameters = [
        (key, value) for key, value in query.multi_items() if key != "render"
    ]
    if mode and not eager_article_list:
        request = Request(
            {
                **request.scope,
                "query_string": urlencode(parameters).encode("ascii"),
            },
            receive=request.receive,
        )
    if path in {
        *_PAGE_ROUTES["native_pages"],
        article_badges.ROUTE,
        enwiki_articles.ROUTE,
    }:
        return request, None
    if mode != ["html"] and (
        mode == ["vue"]
        or request.headers.get("Accept") == browser.PAGE_DATA_TYPE
    ):
        native_query = urlencode([*parameters, ("render", "html")])
        return request, f"{path}?{native_query}"
    return request, None


def _request_locale(request: Request) -> str:
    """Prefer an explicit choice, then cookie, then browser language.

    Returns:
        A supported interface locale without changing source content.
    """
    chosen = _explicit_language(request)
    saved = request.cookies.get(_LANGUAGE_COOKIE)
    return select_locale(
        request.headers.get("Accept-Language", ""),
        reader=request.scope["path"] in reader_observations.ROUTES,
        preferred=chosen or (saved if saved in _LANGUAGES else None),
    )


def _navigation(request: Request, locale: str) -> dict[str, object]:
    """Build language links retaining the current route and query state.

    Returns:
        Safe local URLs and the active page for shared navigation.
    """
    parameters: dict[str, str | list[str]] = {
        key: value
        for key, value in request.query_params.items()
        if key
        in {
            "task",
            "sort",
            "order",
            "page",
            "size",
            "seed",
            "q",
            "quality",
            "importance",
            "date",
            "status",
            "run_id",
            "stream",
            "issue",
            "file",
            "all_grades",
        }
    }
    path = request.scope["path"]
    if path == "/monitor/" and "report" in request.query_params:
        parameters["report"] = request.query_params["report"]
    if path == "/checks/" and "repair" in request.query_params:
        parameters["repair"] = request.query_params["repair"]
    assessment_fields = (
        enwiki_articles.QUERY_FIELDS
        if path == enwiki_articles.ROUTE
        else QUALITY_HISTORY_FILTER_FIELDS
        if path in _QUALITY_HISTORY_PAGES
        else ()
    )
    parameters.update({
        key: request.query_params.getlist(key)
        for key in assessment_fields
        if key in request.query_params
    })
    mode = request.query_params.getlist("render")
    selected_language = Interface(locale).message_locale
    if path == "/article-list/":
        parameters = {
            key: value
            for key, value in parameters.items()
            if key == "all_grades"
        }
    mode_parameters = list(parameters.items())
    if path == article_badges.ROUTE:
        mode_parameters.extend(
            (key, value)
            for key, value in request.query_params.multi_items()
            if key in {"edition", "badge", "zh_status"}
        )
    fragment = ""
    if path == "/checks/" and "task" not in parameters:
        mode_parameters = [
            *(pair for pair in mode_parameters if pair[0] != "issue"),
            *(
                ("issue", value)
                for value in request.query_params.getlist("issue")
            ),
        ]
        if CHECKS_QUERY_FIELDS & parameters.keys():
            fragment = "#consistency_history"
    if path == "/article-list/" and mode == ["html"]:
        mode_parameters.append(("render", "html"))
    navigation = {
        "path": path,
        "languages": [
            {
                "label": label,
                "tag": {"zh-hans": "zh-Hans", "zh-hant": "zh-Hant"}.get(
                    language,
                    language,
                ),
                "url": f"{path}?"
                + urlencode([*mode_parameters, ("lang", language)], doseq=True)
                + fragment,
                "current": language == selected_language
                or (language == "zh-hans" and locale == "zh"),
            }
            for language, label in _LANGUAGES.items()
        ],
    }
    if path == "/article-list/":
        navigation["html_url"] = local_url(
            path,
            **parameters,
            lang=selected_language,
            render="html",
        )
    return navigation


def _page_error(key: str, locale: str, status: HTTPStatus) -> Response:
    """Return the common localized document for request failures."""
    return _html(pages.render_error(key, locale), locale, status)


def _configuration() -> dict[str, object]:
    """Return the source identity and shared routine definitions."""
    return {
        "version": project_version(),
        "revision": project_revision(),
        "routines": routine_configuration(),
    }


async def _download_chunks(
    stream: BinaryIO,
    remaining: int,
) -> AsyncIterator[bytes]:
    """Yield at most the validated size even if a log keeps growing."""
    while remaining:
        chunk = await asyncio.to_thread(
            stream.read,
            min(remaining, _CHUNK_BYTES),
        )
        if not chunk:
            break
        yield chunk
        remaining -= len(chunk)


class _DownloadResponse(StreamingResponse):
    """Close bounded downloads on completion or disconnect."""

    def __init__(
        self,
        content: AsyncIterator[bytes],
        *,
        media_type: str,
        headers: dict[str, str],
        resources: ExitStack,
    ) -> None:
        super().__init__(content, media_type=media_type, headers=headers)
        self.resources = resources

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Release the log on completion or client disconnection."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.resources.close()


def _download(
    request: Request,
    directory: Path,
    stream_name: str,
    filename: str,
    *,
    attachment: bool,
) -> StreamingResponse:
    """Stream a log inline or as an attachment, closing on abort.

    Args:
        request: Selection of GET content or HEAD metadata.
        directory: Existing runtime log directory.
        stream_name: Validated activity or diagnostics stream.
        filename: Exact validated segment filename.
        attachment: Force a download only for an explicit request.

    Returns:
        A bounded plain-text response retaining the safe reader.
    """
    with ExitStack() as resources:
        stream = resources.enter_context(
            open_log(directory, stream_name, filename),
        )
        size = os.fstat(stream.fileno()).st_size
        response = _DownloadResponse(
            _download_chunks(stream, 0)
            if request.method == "HEAD"
            else _download_chunks(stream, size),
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Length": str(size),
                "Content-Disposition": (
                    f"{'attachment' if attachment else 'inline'}; "
                    f'filename="{filename}"'
                ),
            },
            resources=resources.pop_all(),
        )
        return response


def _newsletter_font(
    request: Request,
    path: Path,
    media_type: str,
) -> Response:
    """Stream an allowlisted chart font from the immutable source.

    Returns:
        The bounded font download or a missing-file response.
    """
    with ExitStack() as resources:
        try:
            stream = resources.enter_context(
                open_regular(path, _MAX_CHART_FONT_BYTES),
            )
        except OSError, ValueError:
            return _error(HTTPStatus.NOT_FOUND)
        size = os.fstat(stream.fileno()).st_size
        return _DownloadResponse(
            _download_chunks(stream, 0 if request.method == "HEAD" else size),
            media_type=media_type,
            headers={"Content-Length": str(size)},
            resources=resources.pop_all(),
        )


def _newsletter_chart_path(
    runtime: Path,
    name: str,
    generation: str | None,
) -> Path | None:
    """Resolve legacy and generation-bound chart names safely.

    Returns:
        The expected file path, or none for unsupported paths.
    """
    directory = runtime / CHART_DIRECTORY
    if directory.is_symlink() or directory.parent.is_symlink():
        return None
    if generation is None:
        return directory / name if CHART_NAME.fullmatch(name) else None
    if not CHART_GENERATION.fullmatch(
        generation,
    ) or not CHART_BASENAME.fullmatch(name):
        return None
    return directory / generation / name


class _PublicViews:
    """Read validated saved inputs for one public application."""

    def __init__(self, runtime: Path, assets: Path) -> None:
        self.runtime = runtime
        self.assets = assets
        self.asset_cache = AssetCache()
        self.quality_resources = AssetCache()
        self.assessment_histories = AssetCache()
        self.pages = PageCache()
        self.prepared = PreparedViews(runtime)
        self.preparing = False
        self._warm_snapshot: dict[str, object] | None = None
        self._status_cache = StatusReadCache()
        self._heartbeat_cache = StatusReadCache()
        self._checks_lock = Lock()
        self._checks_revision = project_revision()
        self._checks_worklists: tuple[tuple, ChecksWorklists] | None = None
        self._checks_heads: (
            tuple[tuple, dict[int, tuple[int, bool | None]]] | None
        ) = None
        self.directory_lock = BoundedSemaphore(1)
        self._directory_waiter = Lock()
        self._enwiki_catalog: tuple[tuple, dict | None] | None = None
        self._warm_english: (
            tuple[tuple, enwiki_articles.Catalog | None] | None
        ) = None
        self._warm_directory: tuple[str, dict] | None = None
        self._quality_history_catalogs: dict[
            str, tuple[tuple, list[QualityArticle] | None]
        ] = {}
        self.socket_clients = 0
        self.live_feed = LiveFeed(
            self._status,
            self._render_live_status,
            self._live_identity,
        )

    @staticmethod
    def _render_live_status(status: dict, locale: str) -> dict:
        """Render the current report summary and Web uptime.

        Returns:
            The localized operational fragments.
        """
        return pages.render_live_update(status, _configuration(), locale)

    def _status(self) -> dict:
        """Read current observations using the saved status generation.

        Returns:
            A read-only view with current heartbeats and freshness.
        """
        return read_status(self.runtime, cache=self._status_cache)

    def page(self, request: Request) -> Response:
        """Select a precomputed public page or a custom saved view.

        Returns:
            Prepared bytes, or a local read for a custom or cold view.
        """
        saved = prepared_pages.lookup(
            self.prepared,
            request,
            _prepared_variant(request, _request_locale(request)),
        )
        if saved is not None:
            return saved
        return prepared_pages.render_current(
            self.prepared, request, lambda: self._render_page(request)
        )

    def _render_page(self, request: Request) -> Response:
        """Render using saved conversion labels without external reads.

        Returns:
            The response localized within an isolated title-label scope.
        """
        path = request.scope["path"]
        now = dt.datetime.now(dt.UTC)
        if (
            path in reader_observations.ROUTES
            and request.headers.get("Accept") == reader_observations.MEDIA_TYPE
        ):
            return self._reader_update(request, path, now)
        request, fallback = _browser_request(request)
        observation_generation = (
            reader_observations.generation(
                self.runtime,
                path,
                _request_locale(request),
                now,
            )
            if path in reader_observations.ROUTES and fallback is None
            else None
        )
        with (
            browser.browser_document(
                fallback,
                data_only=fallback is not None
                and request.headers.get("Accept") == browser.PAGE_DATA_TYPE,
            ),
            dataset_link_scope(self.runtime),
        ):
            return self._page(
                request,
                observation_generation=observation_generation,
                now=now,
            )

    def prepare(
        self,
        cycle: dt.datetime,
        *,
        expected_epoch: tuple[int, ...] | None = None,
    ) -> None:
        """Render the selected catalog once for all public readers.

        Raises:
            ValueError: The restriction epoch changed or a required
                dashboard or public view is invalid.
        """
        epoch = settled_epoch(self.runtime)
        if expected_epoch is not None and expected_epoch != epoch:
            message = "Visibility changed before HTTP preparation."
            raise ValueError(message)
        self.preparing = True
        variants = {item.key: item for item in prepared_pages.variants()}
        selected_dashboard = self.runtime / "data/parsed/dashboard.json"
        identity = file_identity(selected_dashboard)
        snapshot = self._dashboard()
        if snapshot is None:
            message = "HTTP preparation needs a valid saved dashboard."
            raise ValueError(message)
        snapshot = dashboard_visibility.prepare(
            self.runtime,
            snapshot,
            cycle=cycle,
            expected_epoch=epoch,
            dashboard_identity=identity,
        )
        self._warm_snapshot = snapshot
        repair_metadata.prepare(
            self.runtime, self._with_consistency_repairs(snapshot)
        )

        def inputs() -> dict[str, tuple]:
            if file_identity(selected_dashboard) != identity:
                message = "The selected dashboard changed during preparation."
                raise ValueError(message)
            now = dt.datetime.now(dt.UTC)

            selected = cache(self._default_identity)
            return {
                key: (
                    now.date(),
                    selected(
                        item.path,
                        item.locale
                        if item.path in reader_observations.ROUTES
                        or item.path == "/article-list/"
                        or item.locale == "zh-tw"
                        else "",
                        item.cohort,
                        now,
                    ),
                )
                for key, item in variants.items()
            }

        def render(key: str) -> Document:
            response = (
                self._dashboard_api()
                if variants[key].path == prepared_pages.DASHBOARD_API
                else self._render_page(variants[key].request())
            )
            if response.status_code != HTTPStatus.OK:
                message = f"Cannot prepare {key} ({response.status_code})."
                raise ValueError(message)
            return Document(bytes(response.body), response.headers.get("ETag"))

        self.prepared.publish(cycle, inputs, render, expected_epoch=epoch)

    def _default_identity(
        self, path: str, locale: str, cohort: str, now: dt.datetime
    ) -> tuple:
        """Identify saved inputs shared across presentation modes.

        Returns:
            Source metadata sufficient to invalidate the default page.
        """
        if path == prepared_pages.DASHBOARD_API:
            return self._checks_inputs(locale)
        if path == "/article-list/":
            preset = quality_pages.path_for(
                self.runtime,
                Interface(locale).message_locale,
                all_grades=not cohort,
            )
            return quality_pages.identity(preset)
        if path == enwiki_articles.ROUTE:
            return enwiki_articles.catalog_identity(self.runtime, now.date())
        if path == "/newsletter/":
            context = self._newsletter_context({}, now.date())
            return (
                self._newsletter_observation_identity(),
                self._newsletter_identity({}, context),
                self._page_identity(path, now, locale=locale),
            )
        if path in reader_observations.ROUTES:
            return (
                reader_observations.generation(
                    self.runtime, path, locale, now
                ),
            )
        return self._page_identity(path, now, locale=locale)

    def _reader_update(
        self,
        request: Request,
        path: str,
        now: dt.datetime,
    ) -> Response:
        """Serve conditional updates in the pinned reader locale.

        Returns:
            An unchanged validator, a complete update, or an error.
        """
        locales = request.query_params.getlist("locale")
        if (
            set(request.query_params) != {"locale"}
            or len(locales) != 1
            or locales[0] not in reader_observations.LOCALES
        ):
            return _error(HTTPStatus.BAD_REQUEST)
        locale = locales[0]
        generation = reader_observations.generation(
            self.runtime,
            path,
            locale,
            now,
        )
        if generation is None:
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        tag = reader_observations.etag(generation)
        headers = {
            "Content-Language": Interface(locale).language_tag,
            "ETag": tag,
            "Vary": "Accept",
        }
        if request.headers.get("If-None-Match") in {tag, tag[2:]}:
            return Response(
                status_code=HTTPStatus.NOT_MODIFIED,
                headers=headers,
            )

        def is_current() -> bool:
            """Check for a newer selection during rendering.

            Returns:
                Whether the rendered generation is still selected.
            """
            current = reader_observations.generation(
                self.runtime,
                path,
                locale,
                dt.datetime.now(dt.UTC),
            )
            return current == generation

        def build() -> PageDocument:
            """Read the generation once for concurrent readers.

            Returns:
                A complete update or an unavailable result.
            """
            content = self._render_reader_update(path, locale, now, generation)
            if content is None:
                return PageDocument("", HTTPStatus.SERVICE_UNAVAILABLE)
            return PageDocument(content)

        document = self.pages.render(
            ("observations", path, locale),
            (generation,),
            build,
            is_current=is_current,
        )
        if document.status != HTTPStatus.OK or not is_current():
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        return Response(
            document.content,
            media_type=reader_observations.MEDIA_TYPE,
            headers=headers,
        )

    def _render_reader_update(
        self,
        path: str,
        locale: str,
        now: dt.datetime,
        generation: str,
    ) -> str | None:
        """Read and bound one changed generation.

        Returns:
            A complete reader update, or None when rendering is unsafe.
        """
        snapshot = self._dashboard()
        if snapshot is None:
            return None
        try:
            forecasts = (
                dashboard_forecasts(snapshot).get("homepage")
                if path == "/"
                else None
            )
            counts = (
                quality_history.read_counts(self.runtime)
                if path == "/"
                else None
            )
        except OSError, ValueError:
            return None
        with self._title_scope(locale):
            html = pages.render_reader_observations(
                path,
                snapshot,
                locale,
                now,
                forecasts=forecasts,
                article_counts=counts,
            )
        content = json.dumps(
            {
                "schema": reader_observations.SCHEMA,
                "generation": generation,
                "path": path,
                "locale": locale,
                "html": html,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return (
            content
            if len(content.encode()) <= reader_observations.MAX_RESPONSE_BYTES
            else None
        )

    @contextmanager
    def _title_scope(self, locale: str) -> Iterator[None]:
        """Load saved Taiwan labels for a render."""
        labels = {}
        if locale == "zh-tw" and not (self.runtime / "cache").is_symlink():
            _, labels = read_game_title_labels(
                self.runtime / GAME_TITLES_PATH,
            )
        with title_display_scope(labels):
            yield

    def _page(
        self,
        request: Request,
        *,
        observation_generation: str | None,
        now: dt.datetime,
    ) -> Response:
        """Return a page cached by locale and saved-input identity."""
        path = request.scope["path"]
        locale = _request_locale(request)
        direct = {
            "/monitor/": self.monitor,
            "/logs/": self.logs,
            "/data/": self.dataset,
        }.get(path)
        if direct is not None:
            with self._title_scope(locale):
                return direct(request, locale=locale)
        try:
            query = request.scope.get("query_string", b"").decode("ascii")
            parameters = parse_qs(
                query,
                keep_blank_values=True,
                errors="strict",
                max_num_fields=_PAGE_QUERY_FIELDS.get(path, 5),
            )
        except ValueError, UnicodeError:
            return _page_error(
                "page.not_found",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        parameters.pop("lang", None)
        navigation = _navigation(request, locale)
        if path == "/checks/":
            return self._checks(request, parameters, locale, navigation)
        if path == enwiki_articles.ROUTE:
            return self._enwiki_articles_page(
                parameters, locale, navigation, now
            )
        saved_tool = {
            "/quality-authorship/": self._article_list_redirect,
            "/article-list/": self._quality_analysis_page,
        }.get(path)
        if saved_tool is not None:
            return saved_tool(parameters, locale, navigation)
        return self._cacheable_page(
            path,
            parameters,
            locale,
            navigation,
            now=now,
            observation_generation=observation_generation,
        )

    def _cacheable_page(  # ruff: ignore[too-many-arguments]
        self,
        path: str,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
        *,
        now: dt.datetime,
        observation_generation: str | None,
    ) -> Response:
        """Reuse one rendered representation for saved inputs.

        Returns:
            The localized document with current uptime in native HTML.
        """
        fallback = browser.fallback_url()
        reader_page = fallback is None and path in reader_observations.ROUTES
        randomized = parameters.get("sort") == [
            "random",
        ] and not parameters.get(
            "seed",
        )
        publication = (
            self._newsletter_observation_identity()
            if path == "/newsletter/"
            else None
        )
        newsletter = (
            self._newsletter_context(parameters, now.date())
            if path == "/newsletter/"
            else None
        )
        key = (
            path,
            tuple(
                (name, tuple(values)) for name, values in parameters.items()
            ),
            locale,
            fallback,
            browser.data_only(),
        )

        def input_identity(
            instant: dt.datetime,
            generation: str | None,
            saved_publication: tuple | None,
        ) -> tuple | None:
            if reader_page:
                return (generation,) if generation is not None else None
            identity = self._page_identity(path, instant, locale=locale)
            if newsletter is None:
                return identity
            detail = self._newsletter_identity(parameters, newsletter)
            if (
                detail is None
                or saved_publication is None
                or instant.date() != newsletter.today
            ):
                return None
            return (
                *identity,
                saved_publication,
                newsletter.today,
                newsletter.automatic.value,
                newsletter.read_error,
                detail,
            )

        def build() -> PageDocument:
            with self._title_scope(locale):
                if newsletter is not None:
                    response = self._newsletter_page(
                        parameters,
                        locale,
                        navigation,
                        newsletter,
                    )
                elif path in reader_observations.ROUTES:
                    response = self._dashboard_page(
                        path,
                        locale,
                        navigation,
                        now,
                        observation_generation=observation_generation,
                    )
                else:
                    response = self._information_page(
                        path,
                        locale,
                        navigation,
                        parameters,
                        today=now.date(),
                    )
            return PageDocument(
                bytes(response.body).decode(), response.status_code
            )

        def is_current() -> bool:
            fresh = dt.datetime.now(dt.UTC)
            return identity == input_identity(
                fresh,
                reader_observations.generation(
                    self.runtime,
                    path,
                    locale,
                    fresh,
                )
                if reader_page
                else None,
                self._newsletter_observation_identity()
                if newsletter is not None
                else None,
            )

        identity = (
            input_identity(now, observation_generation, publication)
            if path != "/about/" and not randomized
            else None
        )
        document = (
            self.pages.render(key, identity, build, is_current=is_current)
            if identity is not None
            else build()
        )
        if (
            fallback is None
            and path != "/about/"
            and document.status == HTTPStatus.OK
        ):
            return self._native_document(document.content, locale)
        return _html(document.content, locale, document.status)

    def _footer_status(self) -> dict:
        """Read status used by the common uptime footer.

        Returns:
            The selected Web observation and current saved-status clock.
        """
        return read_web_status(
            self.runtime,
            cache=self._status_cache,
            heartbeat_cache=self._heartbeat_cache,
        )

    def _native_document(self, content: str, locale: str) -> Response:
        """Read uptime independently of the cached content.

        Returns:
            The localized native document with the current footer.
        """
        return _html(
            pages.refresh_page_footer(content, self._footer_status(), locale),
            locale,
        )

    def _dashboard_page(
        self,
        path: str,
        locale: str,
        navigation: dict[str, object],
        now: dt.datetime,
        *,
        observation_generation: str | None = None,
    ) -> Response:
        """Render a view that reads the saved dashboard.

        Returns:
            The localized homepage or discussions view.
        """
        snapshot = self._dashboard()
        status = self._status() if browser.fallback_url() is not None else None
        inputs = snapshot, status, _configuration(), locale, now
        if path == "/":
            counts = None
            with suppress(OSError, ValueError):
                counts = quality_history.read_counts(self.runtime)
            content = pages.render_dashboard(
                *inputs,
                navigation=navigation,
                forecasts=dashboard_forecasts(snapshot).get("homepage"),
                observation_generation=observation_generation,
                article_counts=counts,
            )
        else:
            content = pages.render_discussions(
                *inputs,
                navigation=navigation,
                observation_generation=observation_generation,
            )
        return _html(content, locale)

    def _enwiki_articles_page(
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
        now: dt.datetime,
    ) -> Response:
        """Serve the latest saved English project article directory.

        Returns:
            Native HTML for the selected articles or localized feedback.
        """
        progressive = parameters.pop("render", None) != ["html"]
        try:
            filters = enwiki_articles.selection(parameters)
        except ValueError:
            return _page_error(
                "page.invalid_request", locale, HTTPStatus.BAD_REQUEST
            )
        if not self.directory_lock.acquire(
            timeout=_DIRECTORY_PAGE_WAIT_SECONDS
        ):
            response = _page_error(
                "enwiki_articles.busy", locale, HTTPStatus.SERVICE_UNAVAILABLE
            )
            response.headers["Retry-After"] = "2"
            return response
        try:
            directory = self._english_context(locale, filters, now)
        except (DirectorySearchError, QuerySyntaxError) as error:
            return _directory_query_error(error)
        except OSError, ValueError, PolarsError:
            return _page_error(
                "enwiki_articles.unavailable",
                locale,
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        finally:
            self.directory_lock.release()
        return self._native_document(
            pages.render_enwiki_articles(
                directory, locale, navigation, progressive=progressive
            ),
            locale,
        )

    def _english_context(
        self, locale: str, filters: dict, now: dt.datetime
    ) -> dict:
        """Share the default cohort and charts between HTML variants.

        Returns:
            A selected and localized directory model.
        """
        if self._warm_directory and self._warm_directory[0] == locale:
            return self._warm_directory[1]
        self._warm_directory = None
        record = self._english_directory_record(locale, now)
        directory = enwiki_articles.article_context(
            None,
            filters,
            Interface(locale),
            record=record,
            runtime=self.runtime,
            now=now,
        )
        if self.preparing:
            self._warm_directory = locale, directory
        return directory

    def _english_directory_record(
        self, locale: str, now: dt.datetime
    ) -> dict | None:
        """Index the saved English observations.

        Returns:
            The localized directory or its preserved absence.

        Raises:
            ValueError: Indexing crossed two input generations.
        """
        identity = enwiki_articles.catalog_identity(self.runtime, now.date())
        key = (locale, identity)
        if self._enwiki_catalog is not None and self._enwiki_catalog[0] == key:
            return self._enwiki_catalog[1]
        self._enwiki_catalog = None
        if self._warm_english is None or self._warm_english[0] != identity:
            snapshot, saved = enwiki_articles.read_saved(
                self.runtime, now.date()
            )
            catalog = (
                enwiki_articles.Catalog.from_saved(snapshot, saved)
                if snapshot is not None
                else None
            )
            if self.preparing:
                self._warm_english = identity, catalog
        else:
            catalog = self._warm_english[1]
        record = (
            catalog.localized(
                EnglishArticleInterface(locale),
                now,
                identity=(enwiki_articles.ROUTE, identity),
            )
            if catalog is not None
            else None
        )
        if (
            enwiki_articles.catalog_identity(self.runtime, now.date())
            != identity
        ):
            message = "The saved English cohort changed during indexing."
            raise ValueError(message)
        self._enwiki_catalog = key, record
        return record

    def _acquire_directory(self, *, wait: bool = False) -> bool:
        """Reserve the reader or one short wait in a request worker.

        Returns:
            Whether the caller owns the single directory reader.
        """
        # Prefetches and previews cannot pass a queued contributor.
        if not self._directory_waiter.acquire(blocking=False):
            return False
        try:
            if wait:
                return self.directory_lock.acquire(
                    timeout=_CONTRIBUTOR_WAIT_SECONDS
                )
            return self.directory_lock.acquire(blocking=False)
        finally:
            self._directory_waiter.release()

    def enwiki_directory(self, request: Request) -> Response:
        """Validate the English directory resource address.

        Returns:
            A bounded resource response or a request error.
        """
        match = _ENWIKI_DIRECTORY_RESOURCE.fullmatch(request.scope["path"])
        if match is None:
            return _error(HTTPStatus.NOT_FOUND)
        query = request.query_params.getlist("q")
        if set(request.query_params) != {"q"} or len(query) != 1:
            return _error(HTTPStatus.BAD_REQUEST)
        wait = request.headers.getlist("Prefer") == [_CONTRIBUTOR_PREFERENCE]
        return self._english_directory_response(
            match[0],
            match[1],
            query[0],
            html=request.headers.get("Accept", "").startswith("text/html"),
            wait=wait,
        )

    def _english_directory_response(  # ruff: ignore[too-many-return-statements] - Distinct HTTP outcomes.
        self, path: str, locale: str, encoded: str, *, html: bool, wait: bool
    ) -> Response:
        """Serve a selected English directory resource.

        Returns:
            Localized HTML, browser JSON or a bounded error response.
        """
        try:
            query = decode_query(encoded, counterpart=True)
        except ValueError:
            return _error(HTTPStatus.BAD_REQUEST)
        if not self._acquire_directory(
            wait=wait and query["view"] == "authors"
        ):
            return _error(HTTPStatus.TOO_MANY_REQUESTS)
        try:
            interface = EnglishArticleInterface(locale)
            record = self._english_directory_record(
                locale, dt.datetime.now(dt.UTC)
            )
            if record is None:
                return _error(HTTPStatus.SERVICE_UNAVAILABLE)
            result = enwiki_articles.directory_view(
                record,
                query,
                interface,
                self.runtime,
                html=html,
            )
        except (DirectorySearchError, QuerySyntaxError) as error:
            return _directory_query_error(error)
        except LookupError:
            return _error(HTTPStatus.NOT_FOUND)
        except (OSError, ValueError, PolarsError) as error:
            return _error(
                HTTPStatus.BAD_REQUEST
                if isinstance(error, ValueError)
                else HTTPStatus.SERVICE_UNAVAILABLE
            )
        finally:
            self.directory_lock.release()
        if "controls" not in result:
            return _json(result)
        return _html(
            pages.render_quality_table_page(
                result,
                path,
                interface,
                local_url(enwiki_articles.ROUTE, lang=locale, render="html"),
                english_directory={"anchor": enwiki_articles.ANCHOR},
                status=self._footer_status()
                if result["controls"]["view"]
                in {"article", "author", "authors"}
                else None,
            ),
            locale,
        )

    def _quality_history_page(
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
        *,
        today: dt.date,
        wiki: str,
    ) -> Response:
        """Serve the current quality cohort and retained history.

        Returns:
            A localized history document or a bad request.

        Raises:
            OSError: A source file failed during preparation.
            ValueError: A saved observation failed validation.
            PolarsError: A saved table failed during preparation.
        """
        try:
            filters = quality_history_selection(parameters, wiki=wiki)
        except ValueError:
            return _page_error(
                "page.invalid_request", locale, HTTPStatus.BAD_REQUEST
            )
        data = None
        try:
            history = quality_history.read_directory(self.runtime, wiki=wiki)
            if history is not None:
                data = dict(history)
        except OSError, ValueError:
            if self.preparing:
                raise
        articles = None
        status = HTTPStatus.OK
        try:
            articles = self._quality_history_articles(wiki, today)
        except TimeoutError:
            status = HTTPStatus.SERVICE_UNAVAILABLE
        except OSError, ValueError, PolarsError:
            if self.preparing:
                raise
        return _html(
            pages.render_quality_history(
                data, filters, locale, navigation, articles=articles
            ),
            locale,
            status,
        )

    def _quality_history_articles(
        self, wiki: str, today: dt.date
    ) -> list[QualityArticle] | None:
        """Reuse the catalog or read it through the directory worker.

        Returns:
            The accepted article rows or their saved absence.

        Raises:
            TimeoutError: The shared reader remains busy.
        """

        def identity() -> tuple:
            """Read the identities for this wiki's catalog inputs.

            Returns:
                The current saved input identities.
            """
            return quality_history_directory.catalog_identity(
                self.runtime, wiki=wiki, today=today
            )

        source = identity()
        cached = self._quality_history_catalogs.get(wiki)
        if cached is not None and cached[0] == source:
            return cached[1]
        if not self.directory_lock.acquire(
            timeout=_DIRECTORY_PAGE_WAIT_SECONDS
        ):
            message = "The saved quality directory reader is busy."
            raise TimeoutError(message)
        try:
            source = identity()
            cached = self._quality_history_catalogs.get(wiki)
            if cached is not None and cached[0] == source:
                return cached[1]
            articles = quality_history_directory.read_articles(
                self.runtime, wiki=wiki, today=today
            )
            if identity() == source:
                self._quality_history_catalogs[wiki] = source, articles
        finally:
            self.directory_lock.release()
        return articles

    def _article_badges_page(
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
    ) -> Response:
        """Render the standalone cross-language badge report.

        Returns:
            A native document, unavailable notice or selection error.
        """
        try:
            filters = article_badges.selection(parameters)
        except ValueError:
            return _page_error(
                "page.not_found", locale, HTTPStatus.BAD_REQUEST
            )
        observation = None
        try:
            observation = badges.read(self.runtime)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            PolarsError,
            RecursionError,
        ):
            if self.preparing:
                _LOGGER.warning(
                    "Badge observation unavailable.", exc_info=True
                )
        context = article_badges.badge_context(
            observation, filters, Interface(locale)
        )
        return _html(
            pages.render_article_badges(context, locale, navigation), locale
        )

    def _quality_analysis_page(
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
    ) -> Response:
        """Read precomputed metrics and reuse bounded rendered HTML.

        Returns:
            A complete analysis page without source acquisition or
            request-time statistical calculations.

        Raises:
            ValueError: A published preset failed validation.
        """
        if (
            set(parameters) - {"all_grades", "render"}
            or parameters.get("render", ["html"]) != ["html"]
            or parameters.get("all_grades", ["0"]) not in (["0"], ["1"])
        ):
            return self._article_list_redirect(
                parameters,
                locale,
                navigation,
            )
        all_grades = parameters.get("all_grades", ["1"]) == ["1"]
        preset = quality_pages.path_for(
            self.runtime,
            Interface(locale).message_locale,
            all_grades=all_grades,
        )
        fallback = (
            str(navigation["html_url"])
            if browser.fallback_url() is not None
            else None
        )
        progressive = fallback is None and "render" not in parameters
        key = (
            "/article-list/",
            locale,
            tuple(parameters.get("all_grades", ())),
            fallback,
            browser.data_only(),
            progressive,
        )
        status = self._footer_status() if fallback is not None else None

        def build() -> PageDocument:
            saved = quality_pages.read(preset)
            if saved is None:
                return PageDocument("", HTTPStatus.SERVICE_UNAVAILABLE)
            with self._title_scope(locale):
                content = pages.render_prepared_quality(
                    saved,
                    fallback,
                    navigation=navigation,
                    progressive=progressive,
                    status=status,
                )
            return PageDocument(content)

        def is_current() -> bool:
            return (
                generation != (None,)
                and quality_pages.identity(preset) == generation
                and (
                    status is None
                    or self._quality_heartbeat(self._footer_status())
                    == heartbeat
                )
            )

        generation = (None,)
        try:
            generation = quality_pages.identity(preset)
            heartbeat = self._quality_heartbeat(status)
            document = self.pages.render(
                key,
                (*generation, *heartbeat),
                build,
                is_current=is_current,
            )
        except (OSError, ValueError, TypeError, KeyError, PolarsError) as exc:
            if self.preparing and generation != (None,):
                message = f"Cannot render the prepared preset {preset.name}."
                raise ValueError(message) from exc
        else:
            if document.status == HTTPStatus.OK:
                return (
                    self._native_document(document.content, locale)
                    if fallback is None
                    else _html(document.content, locale)
                )
        # Missing and withdrawn presets remain explicitly unavailable.
        # Requests never render a cohort from underlying facts.
        return _html(
            pages.render_quality_analysis(
                {
                    "analysis": {"available": False},
                    "authorship": {"available": False, "authors": []},
                },
                status or self._footer_status(),
                _configuration(),
                locale,
                navigation=navigation,
            ),
            locale,
        )

    @staticmethod
    def _quality_heartbeat(status: dict | None) -> tuple:
        """Identify the footer embedded in a compatibility document.

        Returns:
            The Web heartbeat and its derived freshness.
        """
        web = (status or {}).get("services", {}).get("web", {})
        if not web:
            return ()
        return (
            web.get("started_at"),
            web.get("heartbeat_at"),
            web.get("freshness"),
            web.get("lifecycle"),
        )

    @staticmethod
    def _article_list_redirect(
        parameters: dict[str, list[str]],
        locale: str,
        _navigation: dict[str, object],
    ) -> Response:
        """Redirect legacy URLs to Article List.

        Returns:
            A canonical saved-data URL preserving the selected cohort.
        """
        if (
            set(parameters) - {"listing_authors", "all_grades", "render"}
            or parameters.get("render", ["html"]) != ["html"]
            or any(
                parameters.get(name, ["0"]) not in (["0"], ["1"])
                for name in ("listing_authors", "all_grades")
            )
        ):
            return _page_error(
                "page.not_found",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        query = {"lang": locale}
        if "render" in parameters:
            query["render"] = parameters["render"][0]
        if parameters.get("all_grades") == ["1"]:
            query["all_grades"] = "1"
        return Response(
            status_code=HTTPStatus.MOVED_PERMANENTLY,
            headers={
                "Location": "/article-list/?" + urlencode(query),
            },
        )

    def _information_page(
        self,
        path: str,
        locale: str,
        navigation: dict[str, object],
        parameters: dict[str, list[str]],
        *,
        today: dt.date,
    ) -> Response:
        """Render retained history, information, or credits.

        Returns:
            Localized HTML with the same saved status and navigation.
        """
        if path in _QUALITY_HISTORY_PAGES:
            wiki, _ = _QUALITY_HISTORY_PAGES[path]
            return self._quality_history_page(
                parameters, locale, navigation, today=today, wiki=wiki
            )
        if path == article_badges.ROUTE:
            return self._article_badges_page(parameters, locale, navigation)
        status = None
        if browser.fallback_url() is not None:
            status = self._status()
        elif path == "/about/":
            status = self._footer_status()
        configuration = _configuration()
        content = (
            pages.render_about(
                configuration,
                locale,
                status=status,
                navigation=navigation,
            )
            if path == "/about/"
            else pages.render_attribution(
                path,
                locale,
                navigation=navigation,
                status=status,
                config=configuration,
            )
        )
        return _html(content, locale)

    def _newsletter_context(
        self,
        parameters: dict[str, list[str]],
        today: dt.date,
    ) -> _NewsletterContext:
        """Select the next open issue from saved publication states.

        Returns:
            The default issue, current facts, and a read-error flag.
            Saved dates survive unavailable current metadata.
        """
        scheduled = Issue.upcoming(today)
        read_error = False
        try:
            retained = read_newsletter_data(self.runtime / OBSERVATIONS_PATH)
        except OSError, ValueError:
            retained = None
            read_error = not {"date", "feature_date"}.intersection(parameters)
        lifecycle = (retained or {}).get("lifecycle") or {}
        return _NewsletterContext(
            today,
            scheduled,
            _newsletter_default(scheduled, lifecycle, today),
            retained,
            read_error,
        )

    def _newsletter_observation_identity(self) -> tuple | None:
        """Observe the publication selector before reading facts.

        Returns:
            File identity, including absence. Unsafe paths return None.
        """
        try:
            return (
                file_identity(
                    flat_path(
                        self.runtime / OBSERVATIONS_PATH / "current.json",
                    )
                ),
            )
        except OSError:
            return None

    def _newsletter_identity(
        self,
        parameters: dict[str, list[str]],
        context: _NewsletterContext,
    ) -> tuple | None:
        """Read saved observation and calendar identities for caching.

        Returns:
            Catalog metadata, or none for absent or invalid selections.
            The page handler reports validation and read errors.
        """
        try:
            issue, _ = _newsletter_selection(parameters, context.automatic)
        except ValueError:
            return None
        if context.read_error or not context.public_issue(issue.value):
            return None

        automatic = context.automatic
        annual = Issue.parse(
            f"{automatic.year + int(automatic.month != 1)}-01",
        )
        store = NewsletterDraftArchive(self.runtime / DRAFT_ARCHIVE_PATH)
        try:
            archive = store.identity(issue)
            feature_calendars = tuple(
                store.identity(candidate, annual=True)
                for candidate in dict.fromkeys((issue, annual))
                if candidate.month == 1
            )
            figure_identity = (
                historical_identity(self.runtime) if issue.month == 1 else None
            )
        except OSError, ValueError:
            return None
        chart_directory = self.runtime / CHART_DIRECTORY
        try:
            chart_identity = (
                chart_directory.stat().st_mtime_ns
                if issue.month == 1
                else None
            )
        except OSError:
            chart_identity = None
        return (
            archive,
            feature_calendars,
            figure_identity,
            chart_identity,
        )

    def _newsletter_saved(
        self,
        archive: NewsletterDraftArchive,
        issue: Issue,
        day: dt.date | None,
        retained: dict | None,
    ) -> tuple[dt.date | None, list[str], dict | None, dict | None]:
        """Read selected saved facts with optional canonical figures.

        Returns:
            Selected date, available dates, current facts, and the dated
            archive entry. Canonical enrichment changes only copies.
        """
        durable_facts = (
            (retained or {}).get("issues", {}).get(issue.value)
            if day is None
            else None
        )
        dates = _newsletter_dates(archive, issue)
        if day is None and dates and durable_facts is None:
            day = dt.date.fromisoformat(dates[-1])
        entry = (
            archive.read_entry(issue, day)
            if day is not None and issue.start <= day < issue.end
            else None
        )
        if durable_facts is not None:
            durable_facts = _newsletter_facts(
                issue,
                durable_facts,
                self.runtime,
            )
        if entry is not None:
            entry = {
                **entry,
                "facts": _newsletter_facts(
                    issue,
                    entry["facts"],
                    self.runtime,
                ),
            }
        return day, dates, durable_facts, entry

    def _newsletter_page(
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
        context: _NewsletterContext,
    ) -> Response:
        """Render an issue from validated saved facts.

        Returns:
            A draft page or a localized invalid-selection response.
        """
        try:
            issue, day = _newsletter_selection(parameters, context.automatic)
        except ValueError:
            return _page_error(
                "newsletter.history.invalid_date"
                if "date" in parameters or "feature_date" in parameters
                else "page.invalid_request",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        if not context.public_issue(issue.value):
            return _page_error(
                "page.not_found",
                locale,
                HTTPStatus.NOT_FOUND,
            )
        if context.read_error:
            return _page_error(
                "newsletter.history.read_error",
                locale,
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        archive = NewsletterDraftArchive(self.runtime / DRAFT_ARCHIVE_PATH)
        try:
            day, dates, durable_facts, entry = self._newsletter_saved(
                archive,
                issue,
                day,
                context.retained,
            )
        except OSError, ValueError:
            return _page_error(
                "newsletter.history.read_error",
                locale,
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        if durable_facts is not None:
            state = context.lifecycle.get("states", {}).get(issue.value)
            recent_deaths = []
            if (
                day is None
                and not durable_facts.get("complete")
                and state not in {"published", "cancelled"}
            ):
                now = dt.datetime.now(dt.UTC)
                dashboard = self._dashboard()
                durable_facts = with_homepage_forecasts(
                    durable_facts,
                    dashboard_forecasts(dashboard),
                    now=now,
                )
                recent_deaths = preview_recent_deaths(
                    durable_facts, dashboard, now=now
                )
            value = render_issue(
                issue, durable_facts, recent_deaths=recent_deaths
            )
            generated_at = durable_facts["updated_at"]
            day = _newsletter_current_day(issue, durable_facts, dates)
        elif entry is not None:
            value = render_issue(issue, entry["facts"])
            generated_at = entry["generated_at"]
        else:
            value = render_issue(issue)
            generated_at = None
        try:
            feature_history = _newsletter_feature(
                archive,
                issue,
                day.isoformat() if day is not None else None,
                value,
                durable_facts,
                runtime=self.runtime,
            )
            generated_at = (feature_history or {}).get(
                "generated_at",
            ) or generated_at
            choices = _newsletter_choices(archive, issue, context)
        except OSError, ValueError:
            return _page_error(
                "newsletter.history.read_error",
                locale,
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        value.update(
            automatic_issue=context.automatic.value,
            issue_choices=choices,
            archive_issues=_newsletter_archives(context),
            draft_history={
                "dates": dates,
                "selected_date": day.isoformat() if day is not None else None,
                "generated_at": generated_at,
            },
        )
        return _html(
            pages.render_newsletter(
                value,
                locale,
                status=self._status()
                if browser.fallback_url() is not None
                else None,
                config=_configuration(),
                navigation=navigation,
            ),
            locale,
        )

    def _checks(
        self,
        request: Request,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
    ) -> Response:
        """Select the requested checks representation.

        Returns:
            A history fragment, full view, or verified proposal detail.
        """
        if request.headers.get("Accept") == CHECKS_HISTORY_MEDIA_TYPE:
            return self._checks_history_fragment(
                request,
                parameters,
                locale,
                navigation,
            )
        with self._title_scope(locale):
            if "repair" in parameters:
                with browser.browser_document(None):
                    return self._checks_repair_detail(
                        parameters,
                        locale,
                        navigation,
                    )
            return self._checks_page(parameters, locale, navigation)

    def _checks_inputs(self, locale: str) -> tuple[tuple, tuple, tuple]:
        """Observe file identities for the saved checks view.

        Returns:
            Identities of the projection, current talk heads and locale.
        """
        data = self.runtime / "data"
        parsed = data / "parsed"
        archive = data / "revisions"
        cache = self.runtime / "cache"
        root_id, data_id, parsed_id, cache_id, archive_id = (
            identity[:3] if identity else None
            for identity in _saved_identities(
                (self.runtime, data, parsed, cache, archive),
            )
        )
        observations = _saved_identities((
            parsed / "dashboard.json",
            parsed / "consistency-repairs.parquet",
            *dashboard_visibility.dependencies(self.runtime),
        ))
        heads = _saved_identities(repair_metadata.dependencies(self.runtime))
        labels = (
            _saved_identities((self.runtime / GAME_TITLES_PATH,))
            if locale == "zh-tw"
            else ()
        )
        return (
            (root_id, data_id, parsed_id, cache_id, *observations),
            (root_id, data_id, archive_id, *heads),
            (self._checks_revision, locale, *labels),
        )

    def _checks_view(self, locale: str) -> ChecksView:
        """Coalesce saved index and head loads across all checks routes.

        Returns:
            The grouped findings, current heads and view validator.
        """
        with self._checks_lock:
            inputs = self._checks_inputs(locale)
            saved, observed, _ = inputs
            revisions = repair_metadata.reader(self.runtime)
            if (
                self._checks_worklists is None
                or self._checks_worklists[0] != saved
            ):
                self._checks_worklists = None
                worklists = ChecksWorklists(
                    self._with_consistency_repairs(self._dashboard()),
                )
                if self._checks_inputs(locale)[0] == saved:
                    self._checks_worklists = saved, worklists
            else:
                worklists = self._checks_worklists[1]
            heads = {}
            if worklists.repair_owners:
                head_key = observed, worklists.repair_owners
                if (
                    self._checks_heads is None
                    or self._checks_heads[0] != head_key
                ):
                    self._checks_heads = None
                    heads = observed_repair_heads(
                        revisions,
                        worklists.repair_owners,
                    )
                    if self._checks_inputs(locale)[1] == observed:
                        self._checks_heads = head_key, heads
                else:
                    heads = self._checks_heads[1]
                    self._checks_heads = head_key, heads
            else:
                self._checks_heads = None
        return ChecksView(
            worklists,
            heads,
            sha256(repr(inputs).encode()).hexdigest(),
            revisions,
        )

    def _checks_history_fragment(
        self,
        request: Request,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
    ) -> Response:
        """Render the history section for the requested controls.

        Returns:
            Localized HTML, a conditional 304, or a public error.
        """
        try:
            selection = history_selection(parameters)
        except ValueError:
            return _error(HTTPStatus.BAD_REQUEST)
        inputs = self._checks_inputs(locale)
        view = self._checks_view(locale)
        if (
            not view.worklists.groups.get("history")
            or view.generation != sha256(repr(inputs).encode()).hexdigest()
        ):
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        portion: dict = view.history_page(selection)
        tag = f'W/"{portion["validator"]}"'
        headers = {
            "Content-Language": Interface(locale).language_tag,
            "ETag": tag,
            "Vary": "Accept, Accept-Language, Cookie",
        }
        if request.headers.get("If-None-Match") in {tag, tag[2:]}:
            return Response(
                status_code=HTTPStatus.NOT_MODIFIED,
                headers=headers,
            )

        def is_current() -> bool:
            """Match the saved inputs at delivery time.

            Returns:
                Whether the rendered generation is still selected.
            """
            return (
                self._checks_inputs(locale) == inputs
                and view.source_identities(portion["items"])
                == portion["sources"]
            )

        def build() -> PageDocument:
            """Render a fragment of the observed generation.

            Returns:
                Escaped fragment HTML or the unavailable status.
            """
            with self._title_scope(locale):
                content = pages.render_consistency_history_fragment(
                    view,
                    selection,
                    locale,
                    navigation,
                    portion=portion,
                )
            if content is None or len(content.encode()) > _MAX_BYTES:
                return PageDocument("", HTTPStatus.SERVICE_UNAVAILABLE)
            return PageDocument(content)

        controls = tuple(
            (key, tuple(value)) for key, value in parameters.items()
        )
        document = self.pages.render(
            ("checks-history", locale, controls),
            (view.generation, portion["sources"]),
            build,
            is_current=is_current,
        )
        if document.status != HTTPStatus.OK or not is_current():
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        return Response(
            document.content,
            media_type=CHECKS_HISTORY_MEDIA_TYPE,
            headers=headers,
        )

    def _checks_page(  # ruff: ignore[too-many-return-statements]
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
    ) -> Response:
        """Return the saved checks overview or the selected worklist.

        Returns:
            Localized HTML or an HTTP error for invalid controls,
            an unknown worklist, or unavailable check observations.
        """
        status = self._status() if browser.fallback_url() is not None else None
        if parameters.keys() <= CHECKS_QUERY_FIELDS:
            try:
                history_selection(parameters)
                view = self._checks_view(locale)
                content = pages.render_consistency_checks(
                    view,
                    status,
                    _configuration(),
                    locale,
                    navigation=navigation,
                    parameters=parameters,
                )
            except ValueError:
                return _page_error(
                    "page.not_found",
                    locale,
                    HTTPStatus.BAD_REQUEST,
                )
            return self._checks_document(view, content, locale)
        task = parameters.get("task", [])
        if len(task) != 1 or not task[0].startswith("consistency_"):
            return _page_error(
                "page.not_found",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        try:
            view = self._checks_view(locale)
            content = pages.render_maintenance(
                view,
                parameters,
                locale,
                navigation=navigation,
                status=status,
                config=_configuration(),
            )
        except ValueError:
            return _page_error(
                "page.not_found",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        except LookupError:
            return _page_error(
                "page.not_found",
                locale,
                HTTPStatus.NOT_FOUND,
            )
        except RuntimeError:
            return _page_error(
                "backlog.unavailable",
                locale,
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        return self._checks_document(view, content, locale)

    def _checks_document(
        self,
        view: ChecksView,
        content: str,
        locale: str,
    ) -> Response:
        """Deliver checks with source revisions that still match.

        Returns:
            Localized HTML or Vue data, or a retryable saved-read error.
        """
        latest = sha256(repr(self._checks_inputs(locale)).encode()).hexdigest()
        if latest != view.generation or not view.sources_are_current():
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        if browser.fallback_url() is None:
            return self._native_document(content, locale)
        return _html(content, locale)

    def _page_identity(
        self,
        path: str = "",
        now: dt.datetime | None = None,
        *,
        locale: str = "",
    ) -> tuple:
        """Identify the published inputs used by this page and locale.

        Returns:
            Saved generation metadata and any required UTC date.
        """
        if path == "/checks/":
            checks = self._checks_inputs(locale)
            return (
                (*checks, self._live_identity())
                if browser.fallback_url() is not None
                else checks
            )
        paths = []
        directories = []
        if path == article_badges.ROUTE:
            with suppress(OSError, ValueError, RecursionError):
                return badges.identity(self.runtime)
        if path in _QUALITY_HISTORY_PAGES:
            today = (now or dt.datetime.now(dt.UTC)).date()
            return self._quality_history_identity(path, today, locale)
        if path == "/":
            paths.append(self.runtime / quality_history.COUNTS_PATH)
        if path in {"", "/", "/discussions/", "/newsletter/"}:
            directories.extend(("data", "data/parsed"))
            paths.append(self.runtime / "data/parsed/dashboard.json")
            paths.extend(dashboard_visibility.dependencies(self.runtime))
        if not path:
            directories.extend(("cache", "data/revisions"))
            paths.extend((
                self.runtime / "data/parsed/consistency-repairs.parquet",
                *repair_metadata.dependencies(self.runtime),
            ))
        if locale == "zh-tw" and path in {"/", "/discussions/"}:
            directories.append("cache")
            paths.append(self.runtime / GAME_TITLES_PATH)
        identity = (
            *(
                item[:3] if item is not None else None
                for item in _saved_identities(
                    self.runtime / name for name in dict.fromkeys(directories)
                )
            ),
            *_saved_identities(paths),
        )
        if browser.fallback_url() is not None:
            identity += (self._live_identity(),)
        if path == "/":
            today = (now or dt.datetime.now(dt.UTC)).date()
            return (*identity, today)
        return identity

    def _quality_history_identity(
        self, path: str, today: dt.date, locale: str
    ) -> tuple:
        """Identify the inputs behind a quality history page.

        Returns:
            Catalog, event and regional title observations.
        """
        wiki, projection = _QUALITY_HISTORY_PAGES[path]
        catalog = None
        with suppress(OSError, ValueError):
            catalog = quality_history_directory.catalog_identity(
                self.runtime, wiki=wiki, today=today
            )
        paths = [self.runtime / projection]
        if locale == "zh-tw":
            paths.append(self.runtime / GAME_TITLES_PATH)
        return (*_saved_identities(paths), catalog)

    def _dashboard(self) -> dict[str, object] | None:
        """Read saved observations for the dashboard or newsletter.

        Returns:
            Validated data, or none when the snapshot is unavailable.
        """
        if self._warm_snapshot is not None:
            return self._warm_snapshot
        root = self.runtime / "data/parsed"
        if any(
            path.is_symlink()
            for path in (root, root.parent, root.parent.parent)
        ):
            return None
        try:
            return self._read_dashboard(root / "dashboard.json")
        except OSError, ValueError, TypeError, RecursionError, OverflowError:
            return None

    def _read_dashboard(self, path: Path) -> dict | None:
        """Validate the selected snapshot before applying row decisions.

        Returns:
            The worker input or a verified dynamic view for HTTP.
        """
        identity = file_identity(path)
        value: dict = read_snapshot(path)
        if not validate_dashboard_snapshot(value):
            # Isolate a malformed newsletter during a cold start.
            reports = value.get("reports")
            if (
                self.preparing
                or not isinstance(reports, dict)
                or "newsletter" not in reports
            ):
                return None
            value["newsletter"] = None
            value["reports"] = {
                key: item
                for key, item in reports.items()
                if key != "newsletter"
            }
            if not validate_dashboard_snapshot(value):
                return None
        value["homepage"] = homepage_observations(value["homepage"])
        if value.get("consistency") is not None:
            value["consistency"] = current_history_checks(value["consistency"])
        if self.preparing:
            return value
        return dashboard_visibility.apply(
            self.runtime, value, dashboard_identity=identity
        )

    def _with_consistency_repairs(
        self,
        snapshot: dict[str, object] | None,
    ) -> dict[str, object] | None:
        """Read complete corrections for the selected check generation.

        Returns:
            A detached snapshot with the matching prepared consistency
            result, or the compact snapshot when that result is missing,
            malformed or belongs to another check timestamp.
        """
        consistency = (snapshot or {}).get("consistency")
        if (
            not isinstance(consistency, dict)
            or (self.runtime / "cache").is_symlink()
        ):
            return snapshot
        try:
            record = consistency_cache.read(
                self.runtime / "data/parsed/consistency-repairs.parquet",
            )
        except OSError, ValueError, TypeError, RecursionError, OverflowError:
            return snapshot
        prepared = record.get("data")
        if (
            snapshot is not None
            and isinstance(prepared, dict)
            and prepared.get("checked_at") == consistency.get("checked_at")
        ):
            return {**snapshot, "consistency": prepared}
        return snapshot

    def api(self, request: Request) -> Response:
        """Return data through its runtime validation contract."""
        kind = request.scope["path"].rsplit("/", 1)[-1]
        if kind == "config":
            return _json(_configuration())
        if kind == "status":
            return _json(
                read_live_status(self.runtime, cache=self._status_cache)
            )
        if kind == "consistency-repair":
            return self._consistency_repair_api(request)
        saved = prepared_pages.lookup(
            self.prepared, request, _prepared_variant(request)
        )
        if saved is not None:
            return saved
        return prepared_pages.render_current(
            self.prepared, request, self._dashboard_api
        )

    def _dashboard_api(self) -> Response:
        """Return the public portion of the current dashboard."""
        value = current_repair_actions(
            self._dashboard(),
            repair_metadata.reader(self.runtime),
        )
        if value is None:
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        return _json({
            key: item
            for key, item in value.items()
            if key != "homepage_forecasts"
        })

    def _checks_repair_detail(
        self,
        parameters: dict[str, list[str]],
        locale: str,
        navigation: dict[str, object],
    ) -> Response:
        """Read one proposal directly from a shortened card excerpt.

        Returns:
            Native HTML comparing the two Article history versions.
        """
        selected = parameters["repair"]
        if (
            parameters.keys() != {"repair"}
            or len(selected) != 1
            or re.fullmatch(r"[0-9a-f]{64}", selected[0]) is None
        ):
            return _page_error(
                "page.not_found", locale, HTTPStatus.BAD_REQUEST
            )
        repair, plan, status = self._saved_repair(selected[0])
        content = pages.render_consistency_repair(
            repair,
            plan,
            locale,
            navigation,
            expired=status == HTTPStatus.GONE,
        )
        return _html(content, locale, status)

    def _saved_repair(
        self, identity: str
    ) -> tuple[dict | None, dict | None, HTTPStatus]:
        """Resolve one proposal and check its exact revision.

        Returns:
            The selected action, checked plan and availability status.
        """
        snapshot = self._with_consistency_repairs(self._dashboard())
        result = (snapshot or {}).get("consistency")
        if not isinstance(result, dict):
            return None, None, HTTPStatus.NOT_FOUND
        repair = review_repair(result, identity)
        if repair is None:
            return None, None, HTTPStatus.NOT_FOUND
        if not repair_is_current(
            repair,
            repair_metadata.reader(self.runtime),
        ):
            return None, None, HTTPStatus.GONE
        plans = result.get("repair_inputs")
        plan = plans.get(identity) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            return None, None, HTTPStatus.NOT_FOUND
        return repair, plan, HTTPStatus.OK

    def _consistency_repair_api(
        self,
        request: Request,
    ) -> Response:
        """Return one saved correction without source acquisition.

        Returns:
            The section-zero edit action assigned to a proposal digest.
        """
        try:
            parameters = parse_qs(
                request.scope.get("query_string", b"").decode("ascii"),
                keep_blank_values=True,
                errors="strict",
                max_num_fields=1,
            )
        except ValueError, UnicodeError:
            return _error(HTTPStatus.BAD_REQUEST)
        selected = parameters.get("aranami-action-id", [])
        if (
            len(selected) != 1
            or re.fullmatch(r"[0-9a-f]{64}", selected[0]) is None
        ):
            return _error(HTTPStatus.BAD_REQUEST)
        repair, _, status = self._saved_repair(selected[0])
        if repair is None:
            return _error(status)
        return _json(repair_payload(repair))

    def article_assessment_history(self, request: Request) -> Response:
        """Serve saved chart inputs for the requested article dialog.

        Returns:
            Cacheable grade spans and revision observations.
        """
        locale = request.path_params["locale"]
        value = request.path_params["page_id"]
        if (
            request.scope.get("query_string")
            or locale not in {"en", "zh-hans", "zh-hant"}
            or re.fullmatch(r"[1-9][0-9]{0,18}", value) is None
            or int(value) >= 2**63
        ):
            return _error(HTTPStatus.NOT_FOUND)
        page_id = int(value)
        try:
            asset = self._article_history(page_id, locale)
        except OSError, ValueError, RecursionError, PolarsError:
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        return _asset_response(
            request,
            asset,
            "application/json; charset=utf-8",
            {
                "Cache-Control": "public, max-age=0, must-revalidate",
                "Content-Language": Interface(locale).language_tag,
            },
        )

    def _article_history(self, page_id: int, locale: str) -> Asset:
        """Get the same chart data for the detail and the JSON resource.

        Returns:
            An asset keyed to saved history and visibility inputs.
        """
        return self.assessment_histories.read_generated(
            assessment_history.path_for(self.runtime, page_id),
            locale,
            lambda: chart_data(self.runtime, page_id, locale),
            dependency=(
                revision_timeline.path_for(self.runtime, page_id),
                revision_timeline.prose_path_for(self.runtime, page_id),
                self.runtime / "data/revisions/restricted-epoch",
                RevisionStore.local(
                    self.runtime,
                    "zhwiki",
                ).talk_visibility_path(),
            ),
        )

    def quality_directory(self, request: Request) -> Response:
        """Read one bounded view of the saved directory.

        Returns:
            A page, summary, or error from the requested preset.
        """
        query = request.query_params.getlist("q")
        match = _DIRECTORY_RESOURCE.fullmatch(request.scope["path"])
        if match is None:
            return _error(HTTPStatus.NOT_FOUND)
        if set(request.query_params) != {"q"} or len(query) != 1:
            return _error(HTTPStatus.BAD_REQUEST)
        wait = request.headers.getlist("Prefer") == [_CONTRIBUTOR_PREFERENCE]
        if wait:
            try:
                wait = decode_query(query[0])["view"] == "authors"
            except ValueError:
                return _error(HTTPStatus.BAD_REQUEST)
        return self._quality_directory_response(
            match,
            query[0],
            html=request.headers.get("Accept", "").startswith("text/html"),
            wait=wait,
        )

    def _quality_directory_response(
        self,
        match: re.Match[str],
        query: str,
        *,
        html: bool,
        wait: bool = False,
    ) -> Response:
        """Read the requested view from a private saved directory.

        Returns:
            Bounded HTML, JSON or an error from the requested preset.
        """
        locale, cohort, name = match.groups()
        path = quality_pages.path_for(
            self.runtime,
            locale,
            all_grades=cohort == "all",
        )
        if not self._acquire_directory(wait=wait):
            return _error(HTTPStatus.TOO_MANY_REQUESTS)
        try:
            result = read_directory(
                path,
                name,
                locale,
                query,
                runtime=self.runtime,
                html=html,
            )
        except (DirectorySearchError, QuerySyntaxError) as error:
            return _directory_query_error(error)
        except LookupError:
            return _error(HTTPStatus.NOT_FOUND)
        except (ValueError, OSError, PolarsError) as error:
            return _error(
                HTTPStatus.BAD_REQUEST
                if isinstance(error, ValueError)
                else HTTPStatus.SERVICE_UNAVAILABLE,
            )
        finally:
            self.directory_lock.release()
        if "controls" in result:
            controls = result["controls"]
            if (
                controls["view"] == "article"
                and controls["value"] == "details"
            ):
                history = None
                with suppress(
                    OSError,
                    ValueError,
                    RecursionError,
                    PolarsError,
                ):
                    history = json.loads(
                        self._article_history(
                            controls["page_id"],
                            locale,
                        ).content,
                    )
                result["article"]["details"]["history"] = history
            parameters = {"lang": locale}
            if cohort == "0":
                parameters["all_grades"] = "0"
            return _html(
                pages.render_quality_table_page(
                    result,
                    match[0],
                    Interface(locale),
                    local_url("/article-list/", **parameters, render="html"),
                    status=(
                        self._footer_status()
                        if result["controls"]["view"]
                        in {"article", "author", "authors"}
                        else None
                    ),
                ),
                locale,
            )
        return _json(result)

    def article_query(self, request: Request) -> Response:
        """Parse editor text and optionally check referenced titles.

        Returns:
            A tree, advisory preview, or structured error.
        """
        parameters = request.query_params
        if (
            "expression" not in parameters
            or set(parameters)
            - {"expression", "preview", "redirects", "variants"}
            or len(parameters) != len(parameters.multi_items())
            or any(
                parameters.get(key, "1") not in {"0", "1"}
                for key in ("preview", "redirects", "variants")
            )
        ):
            return _error(HTTPStatus.BAD_REQUEST)
        subject = (
            "en"
            if request.scope["path"] == enwiki_articles.QUERY_ROUTE
            else "zh"
        )
        try:
            tree = parse(parameters["expression"], subject_site=subject)
        except QuerySyntaxError as error:
            return _json(
                {"query_error": str(error), "offset": error.offset},
                HTTPStatus.UNPROCESSABLE_CONTENT,
            )
        preview = parameters.get("preview") == "1"
        if not preview or (tree is not None and not uses_wiki(tree)):
            result = {"tree": tree}
            if preview:
                result.update(checks=[], generation=None, observed_at=None)
            return _json(result)
        options = QueryOptions(
            redirects=parameters.get("redirects") != "0",
            variants=parameters.get("variants") != "0",
        )
        if not self._acquire_directory():
            return _error(HTTPStatus.TOO_MANY_REQUESTS)
        try:
            index = query_index.load(self.runtime, subject_site=subject)
            observed = {
                "checks": ArticleQuery(
                    tree, index, options, subject_site=subject
                ).preview(),
                "generation": index.generation if index is not None else None,
                "observed_at": index.observed_at
                if index is not None
                else None,
            }
        except OSError, PolarsError, ValueError:
            return _error(HTTPStatus.SERVICE_UNAVAILABLE)
        finally:
            self.directory_lock.release()
        return _json({"tree": tree, **observed})

    def quality_resource(self, request: Request) -> Response:
        """Deliver a saved catalog or standalone author detail.

        Returns:
            Saved bytes, a conditional response, or a missing URL.
        """
        match = re.fullmatch(
            r"/article-list/resources/(en|zh-hans|zh-hant)/"
            r"(0|all)/current/"
            r"((?:catalog-[0-9a-f]{64}\.json|"
            rf"{quality_pages.HASHED_AUTHOR_DETAIL_NAME.pattern}|"
            rf"{quality_pages.AUTHOR_DETAIL_NAME.pattern}))",
            request.scope["path"],
        )
        if match is None or request.scope.get("query_string"):
            return _error(HTTPStatus.NOT_FOUND)
        locale, cohort, name = match.groups()
        path = quality_pages.path_for(
            self.runtime,
            locale,
            all_grades=cohort == "all",
        )
        try:
            asset = self.quality_resources.read_quality(path, name)
        except FileNotFoundError:
            if quality_pages.AUTHOR_DETAIL_NAME.fullmatch(name):
                return self._bookmarked_author(path, name)
            return _error(HTTPStatus.NOT_FOUND)
        except OSError, ValueError, PolarsError:
            return _error(HTTPStatus.NOT_FOUND)
        headers = {
            "Cache-Control": "public, max-age=0, must-revalidate",
            "Content-Language": locale,
        }
        content_type = (
            "application/json; charset=utf-8"
            if name.endswith(".json")
            else "text/html; charset=utf-8"
        )
        return _asset_response(request, asset, content_type, headers)

    def _bookmarked_author(self, path: Path, name: str) -> Response:
        """Resolve a stable author bookmark against the current preset.

        Returns:
            The requested author's default page or a missing response.
        """
        try:
            saved = quality_pages.read(path)
            model = browser.read_quality_data(saved) if saved else {}
            analysis = model.get("context", {}).get("quality_analysis", {})
            match = _DIRECTORY_RESOURCE.fullmatch(
                analysis.get("directory_url", ""),
            )
            selection = default_selection(analysis["matrix"]) if match else {}
        except OSError, ValueError, KeyError, TypeError, PolarsError:
            return _error(HTTPStatus.NOT_FOUND)
        if match is None or not analysis.get("html_pages"):
            return _error(HTTPStatus.NOT_FOUND)
        user_id, _, kind = (
            name
            .removeprefix("author-")
            .removesuffix(
                ".html",
            )
            .partition("-")
        )
        encoded = encode_directory_query({
            **selection,
            "view": "author",
            "value": f"quality-author-user-{user_id}",
            "significant": kind == "significant",
        })
        return self._quality_directory_response(match, encoded, html=True)

    def newsletter_chart(self, request: Request) -> Response:
        """Serve annual charts, their sources, file pages, and fonts.

        Returns:
            A publication asset or a missing-file response.
        """
        name = request.path_params["name"]
        generation = request.path_params.get("generation")
        media_type = FONT_ASSETS.get(name) if generation is None else None
        if media_type is None:
            location = _newsletter_chart_path(self.runtime, name, generation)
            if location is None:
                return _error(HTTPStatus.NOT_FOUND)
            media_type = {
                ".png": "image/png",
                ".py": "text/plain; charset=utf-8",
                ".wikitext": "text/plain; charset=utf-8",
                ".svg": "image/svg+xml",
            }[location.suffix]
            cache_control = "public, max-age=31536000, immutable"
        else:
            location = Path(__file__).with_name(name)
            if name in SOURCE_HAN_FONT_FILES:
                return _newsletter_font(request, location, media_type)
            cache_control = "public, max-age=3600"
        try:
            asset = self.asset_cache.read(location)
        except OSError, ValueError:
            return _error(HTTPStatus.NOT_FOUND)
        return _AssetResponse(
            asset.content,
            media_type=media_type,
            headers={
                "Cache-Control": cache_control,
                "ETag": asset.etag,
            },
        )

    def asset(self, request: Request) -> Response:
        """Revalidate cached source assets without directory listings.

        Returns:
            Negotiated bytes, an unchanged response, or a missing error.
        """
        path = request.scope["path"].lstrip("/")
        relative = Path(path)
        if (
            path.startswith("api/")
            or relative.suffix not in _CONTENT_TYPES
            or relative.is_absolute()
        ):
            return _error(HTTPStatus.NOT_FOUND)
        location = self.assets / relative
        if any(parent.is_symlink() for parent in location.parents):
            return _error(HTTPStatus.NOT_FOUND)
        try:
            asset = self.asset_cache.read(location)
        except OSError, ValueError:
            return _error(HTTPStatus.NOT_FOUND)
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable"
            if request.query_params.getlist("v") == [asset.digest]
            else "public, max-age=0, must-revalidate",
        }
        return _asset_response(
            request,
            asset,
            _CONTENT_TYPES[relative.suffix],
            headers,
        )

    def dataset(
        self,
        request: Request,
        *,
        locale: str,
    ) -> Response:
        """Show one saved project capture without live source requests.

        Returns:
            A localized preview, selection help or a bounded error page.
        """
        try:
            parameters = parse_qs(
                request.scope.get("query_string", b"").decode("ascii"),
                keep_blank_values=True,
                errors="strict",
                max_num_fields=4,
            )
        except ValueError, UnicodeError:
            return _page_error(
                "data.invalid",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        page_value = parameters.get("page", ["1"])[0]
        page_size = parameters.get("size", [str(PAGE_SIZE)])[0]
        invalid_paging = (
            not page_value.isascii()
            or not page_value.isdigit()
            or len(page_value) > len(str(20_000_000))
            or int(page_value) < 1
            or page_size not in {str(size) for size in PAGE_SIZES}
        )
        if (
            set(parameters) - {"file", "lang", "page", "size"}
            or any(len(values) != 1 for values in parameters.values())
            or ("file" in parameters and not parameters["file"][0])
            or invalid_paging
        ):
            return _page_error(
                "data.invalid",
                locale,
                HTTPStatus.BAD_REQUEST,
            )
        value = None
        if "file" in parameters:
            try:
                value = read_dataset(
                    parameters["file"][0],
                    self.runtime,
                    int(page_value),
                    int(page_size),
                )
            except DatasetSelectionError:
                return _page_error(
                    "data.invalid",
                    locale,
                    HTTPStatus.BAD_REQUEST,
                )
            except LookupError:
                return _page_error(
                    "data.missing",
                    locale,
                    HTTPStatus.NOT_FOUND,
                )
            except OSError, ValueError, PolarsError:
                return _page_error(
                    "data.unavailable",
                    locale,
                    HTTPStatus.SERVICE_UNAVAILABLE,
                )
        return _html(
            pages.render_dataset(
                value,
                locale,
                navigation=_navigation(request, locale),
                status=self._status(),
                config=_configuration(),
            ),
            locale,
        )

    def monitor(
        self,
        request: Request,
        *,
        locale: str,
    ) -> Response:
        """Read operational status, report history or its details.

        Returns:
            A localized monitor or details page, or a validation error.
        """
        query = request.query_params
        report = query.get("report")
        run_id = query.get("run_id")
        if len(query.getlist("report") + query.getlist("run_id")) > 1 or (
            run_id is not None and not re.fullmatch(r"[0-9a-f]{32}", run_id)
        ):
            return _page_error(
                "reports.invalid", locale, HTTPStatus.BAD_REQUEST
            )
        history_page = query.get("page", "1")[:5]
        size = query.get("size", "")
        history_size = (
            int(size)
            if size in {str(limit) for limit in REPORTS_PAGE_SIZES}
            else REPORTS_PAGE_SIZE
        )
        content = pages.render_monitor(
            self._status(),
            locale,
            config=_configuration(),
            navigation=_navigation(request, locale),
            history_page=int(history_page)
            if history_page.isascii() and history_page.isdecimal()
            else 1,
            history_size=history_size,
            report=report,
            run_id=run_id,
        )
        if content is None:
            return _page_error(
                "reports.not_found", locale, HTTPStatus.NOT_FOUND
            )
        return _html(content, locale)

    def logs(
        self,
        request: Request,
        *,
        locale: str | None = None,
    ) -> Response:
        """Read bounded activity or view a saved log segment.

        Returns:
            Structured JSON, a localized page, or bounded plain text.
            Explicit download requests retain attachment behavior.
        """
        directory = self.runtime / "logs"
        files = available_logs(directory)
        try:
            parameters = parse_qs(
                request.scope.get("query_string", b"").decode("ascii"),
                keep_blank_values=True,
                errors="strict",
                max_num_fields=7,
            )
            if locale is not None:
                parameters.pop("lang", None)
            selection = log_selection(parameters, files)
        except ValueError, UnicodeError:
            return (
                _error(HTTPStatus.BAD_REQUEST)
                if locale is None
                else _page_error(
                    "logs.invalid_query",
                    locale,
                    HTTPStatus.BAD_REQUEST,
                )
            )
        if selection["filename"] is not None or selection["download"]:
            filename = selection["filename"]
            if filename is None or not any(
                row["name"] == filename
                and row["stream"] == selection["stream"]
                for row in files
            ):
                return _error(HTTPStatus.NOT_FOUND)
            return _download(
                request,
                directory,
                selection["stream"],
                filename,
                attachment=selection["download"],
            )
        activity = (
            read_activity(
                directory,
                selection["date"],
                run_id=selection["run_id"],
                query=selection["q"],
            )
            if selection["stream"] == "activity"
            else {
                "events": [],
                "truncated": False,
                "availability": "available"
                if any(
                    row["stream"] == "diagnostics"
                    and row["date"] == selection["date"]
                    for row in files
                )
                else "missing",
            }
        )
        value = {
            "schema": 1,
            "observed_at": dt.datetime.now(dt.UTC).isoformat(),
            "files": files,
            "date": selection["date"],
            "stream": selection["stream"],
            "query": selection["q"],
            "run_id": selection["run_id"],
            **activity,
        }
        return (
            _json(value)
            if locale is None
            else _html(
                pages.render_logs(
                    value,
                    locale,
                    status=self._status(),
                    config=_configuration(),
                    navigation=_navigation(request, locale),
                ),
                locale,
            )
        )

    async def live_api(self, request: Request) -> Response:
        """Return the ordered snapshot shared with WebSocket clients."""
        locale = _request_locale(request)
        try:
            frame = await self.live_feed.snapshot(locale)
        except OSError, ValueError:
            return _json(
                {"error": "status_unavailable"},
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
        etag = f'"{frame["instance"]}:{frame["sequence"]}:{locale}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(
                status_code=HTTPStatus.NOT_MODIFIED,
                headers={
                    "ETag": etag,
                    "Content-Language": Interface(locale).language_tag,
                    "Vary": "Accept-Language, Cookie",
                },
            )
        response = _json(frame)
        response.headers["ETag"] = etag
        response.headers["Content-Language"] = Interface(locale).language_tag
        response.headers["Vary"] = "Accept-Language, Cookie"
        return response

    def api_logs(self, request: Request) -> Response:
        """Return the log API with its fixed presentation contract."""
        return self.logs(request)

    def _live_identity(self) -> tuple[dt.datetime, tuple]:
        """Watch inputs that affect the live status view.

        Returns:
            UTC cycle and metadata for saved status and schedule inputs.
        """
        paths = (
            self.runtime / name
            for name in (
                "state/observability/status.json",
                f"state/observability/{WEB_STATUS_NAME}",
                ACTIVE_PATH,
                GROUPED_PATH,
                SCHEDULES_PATH,
            )
        )
        return article_data_cycle(dt.datetime.now(dt.UTC)), _saved_identities((
            *paths,
            new_pages_completion_path(self.runtime),
            workload_receipt_path(self.runtime, PAGEVIEWS),
        ))

    async def live_socket(self, websocket: LiveSocket) -> None:
        """Push saved-status changes until the client disconnects.

        Args:
            websocket: Connection requesting a supported locale.
        """
        locale = _socket_locale(websocket)
        if locale is None or not _socket_origin(websocket):
            await websocket.close(code=1008)
            return
        if self.socket_clients >= _SOCKET_CLIENTS:
            await websocket.close(code=1013)
            return
        self.socket_clients += 1
        receiver = None
        close_code = 1000
        try:
            await websocket.accept()
            receiver = asyncio.create_task(_socket_receive(websocket))
            close_code = await self._watch_live(websocket, locale, receiver)
        except SocketDisconnectError, TimeoutError, OSError:
            pass
        finally:
            self.socket_clients -= 1
            if receiver is not None:
                receiver.cancel()
                with suppress(asyncio.CancelledError, SocketDisconnectError):
                    await receiver
            if websocket.connected:
                with suppress(
                    SocketDisconnectError,
                    RuntimeError,
                    TimeoutError,
                ):
                    await asyncio.wait_for(
                        websocket.close(code=close_code),
                        timeout=1,
                    )

    async def _watch_live(
        self,
        websocket: LiveSocket,
        locale: str,
        receiver: asyncio.Task[int],
    ) -> int:
        """Watch saved metadata while one task owns all outgoing frames.

        Returns:
            The close code observed by the read-only message receiver.
        """
        async with self.live_feed.subscribe(locale) as subscription:
            while not receiver.done():
                pending = asyncio.create_task(subscription.receive())
                try:
                    done, _ = await asyncio.wait(
                        (pending, receiver),
                        timeout=_SOCKET_HEARTBEAT_SECONDS,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if receiver in done:
                        return receiver.result()
                    frame = (
                        pending.result()
                        if pending in done
                        else {
                            "schema": 1,
                            "type": "heartbeat",
                            "instance": self.live_feed.instance,
                            "sequence": self.live_feed.sequence,
                        }
                    )
                    await asyncio.wait_for(
                        websocket.send_json(frame),
                        timeout=_SOCKET_SEND_SECONDS,
                    )
                finally:
                    if not pending.done():
                        pending.cancel()
                        with suppress(asyncio.CancelledError):
                            await pending
            return receiver.result()


def _socket_locale(websocket: LiveSocket) -> str | None:
    """Validate the exact socket path and locale query.

    Returns:
        A supported locale, or None for an invalid request.
    """
    try:
        raw_path = websocket.scope["raw_path"].decode("ascii")
        query = websocket.scope.get("query_string", b"")
        if raw_path != "/api/live/ws" or len(query) > _SOCKET_MESSAGE_BYTES:
            return None
        parameters = parse_qs(
            query.decode("ascii"),
            keep_blank_values=True,
            errors="strict",
            max_num_fields=2,
        )
    except ValueError, UnicodeError:
        return None
    locale = parameters.get("lang", ["en"])
    return (
        {"zh-hant-tw": "zh-tw", "zh-hant-hk": "zh-hk"}.get(
            locale[0],
            locale[0],
        )
        if set(parameters) <= {"lang", "previous"}
        and (
            "previous" not in parameters
            or (
                len(parameters["previous"]) == 1
                and re.fullmatch(
                    r"(?:none|[0-9a-f]{64})",
                    parameters["previous"][0],
                )
            )
        )
        and len(locale) == 1
        and locale[0]
        in {
            "en",
            "zh",
            "zh-hans",
            "zh-hant",
            "zh-tw",
            "zh-hk",
            "zh-hant-tw",
            "zh-hant-hk",
        }
        else None
    )


def _socket_origin(websocket: LiveSocket) -> bool:
    """Check the actual host origin and Toolforge TLS termination.

    Returns:
        Whether the caller is non-browser or has the matching origin.
    """
    origins = websocket.headers("origin")
    if not origins:
        return True
    hosts = websocket.headers("host")
    if (
        len(origins) != 1
        or len(hosts) != 1
        or len(origins[0]) > _SOCKET_MESSAGE_BYTES
    ):
        return False
    try:
        origin = urlsplit(origins[0])
    except ValueError:
        return False
    host = hosts[0].lower()
    scheme = (
        "https"
        if websocket.scope["scheme"] == "wss"
        or host == "aranami.toolforge.org"
        else "http"
    )
    return (
        origin.scheme == scheme
        and origin.netloc.lower() == host
        and not any((
            origin.path,
            origin.query,
            origin.fragment,
            origin.username,
        ))
    )


async def _socket_receive(websocket: LiveSocket) -> int:
    """Observe disconnects and validate bounded ping frames.

    Returns:
        A normal close code or a protocol-policy rejection.
    """
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return 1000
        text = message.get("text")
        if (
            not isinstance(text, str)
            or len(text.encode()) > _SOCKET_MESSAGE_BYTES
        ):
            return 1008
        try:
            value = json.loads(text)
        except ValueError, RecursionError:
            value = None
        if value != {"type": "ping"}:
            return 1008


def _routing_error(
    request: Request,
    exception: Exception,
) -> Response:
    """Return sanitized errors with the shared response policy."""
    status = (
        HTTPStatus.NOT_FOUND
        if isinstance(exception, HTTPException)
        and exception.status_code == HTTPStatus.NOT_FOUND
        else HTTPStatus.SERVICE_UNAVAILABLE
        if isinstance(
            exception,
            (OSError, ValueError, TypeError, RecursionError, OverflowError),
        )
        else HTTPStatus.INTERNAL_SERVER_ERROR
    )
    return _response_policy(request, _error(status))


def _route(handler: Callable) -> Callable:
    """Apply response policy and sanitize errors around a public view.

    Returns:
        A synchronous or asynchronous view matching the supplied reader.
    """
    if iscoroutinefunction(handler):

        async def async_view(request: Request) -> Response:
            """Render an asynchronous saved-status response.

            Returns:
                A bounded response with public error and header policy.
            """
            try:
                return _response_policy(request, await handler(request))
            except Exception as error:  # ruff: ignore[blind-except] - Sanitize the public boundary.
                return _routing_error(request, error)

        return async_view

    def view(request: Request) -> Response:
        """Render a saved page in the request worker pool.

        Returns:
            A bounded response with public error and header policy.
        """
        try:
            return _response_policy(request, handler(request))
        except Exception as error:  # ruff: ignore[blind-except] - Sanitize the public boundary.
            return _routing_error(request, error)

    return view


@asynccontextmanager
async def _website_lifecycle(app: FastAPI) -> AsyncIterator[None]:
    """Record web lifecycle and heartbeats outside request handling.

    Yields:
        The active application lifetime with one bounded heartbeat task.
    """
    started = dt.datetime.now(dt.UTC).isoformat()
    sequence = 0

    async def observe(lifecycle: str) -> None:
        """Persist one actual service observation."""
        nonlocal sequence
        sequence += 1
        now = dt.datetime.now(dt.UTC).isoformat()
        await asyncio.to_thread(
            save_status,
            "services",
            "web",
            {
                "service_id": "web",
                "boot_id": get_boot_id(),
                "lifecycle": lifecycle,
                "started_at": started,
                "heartbeat_at": now,
                "updated_at": now,
                "sequence": sequence,
                "config_id": None,
                "schedules": {"routines": {}, "collections": {}},
                "resources": None,
            },
            runtime=app.state.runtime,
        )

    async def heartbeat() -> None:
        """Refresh service freshness until lifespan shutdown."""
        while True:
            await asyncio.sleep(_WEB_HEARTBEAT_SECONDS)
            app.state.page_cache.expire()
            await observe("running")

    await observe("starting")
    _LOGGER.info(
        "Aranami web application started.",
        extra=event_extra("service_started", service="web"),
    )
    await observe("running")
    task = asyncio.create_task(heartbeat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await app.state.live_feed.close()
        await observe("stopped")
        _LOGGER.info(
            "Aranami web application stopped.",
            extra=event_extra("service_stopped", service="web"),
        )


def _health(_request: Request) -> Response:
    """Confirm that the private website can accept requests.

    Returns:
        The readiness response.
    """
    return _json({"ready": True})


def prepare_pages(
    runtime: Path,
    cycle: dt.datetime,
    *,
    expected_epoch: tuple[int, ...] | None = None,
) -> None:
    """Prepare all public variants from one visible saved generation."""
    _PublicViews(runtime, _ASSETS).prepare(
        cycle, expected_epoch=expected_epoch
    )


def create_app(runtime: Path, assets: Path = _ASSETS) -> Website:
    """Create an isolated FastAPI website without starting any jobs.

    Args:
        runtime: Tool home containing saved data, state, and logs.
        assets: Source directory containing public browser assets.

    Returns:
        Read-only FastAPI application ready for ASGI serving or tests.
    """
    views = _PublicViews(runtime, assets)
    page_routes = (
        "/quality-authorship/",
        article_badges.ROUTE,
        enwiki_articles.ROUTE,
        *_PAGE_ROUTES["pages"],
        *_PAGE_ROUTES["native_pages"],
        *_ATTRIBUTION_PATHS,
    )
    buffered_api = ("/api/status", "/api/dashboard", "/api/consistency-repair")
    http = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        lifespan=_website_lifecycle,
    )
    http.state.runtime = runtime
    http.state.live_feed = views.live_feed
    http.state.page_cache = views.pages
    routes = (
        *((route, views.page) for route in page_routes),
        *((route, views.api) for route in ("/api/config", *buffered_api)),
        ("/healthz", _health),
        (
            "/article-list/assessment-history/{locale}/{page_id}.json",
            views.article_assessment_history,
        ),
        (_ARTICLE_QUERY_PATH, views.article_query),
        (enwiki_articles.QUERY_ROUTE, views.article_query),
        ("/api/live", views.live_api),
        ("/api/logs", views.api_logs),
        (CHART_ROUTE + "{name}", views.newsletter_chart),
        (CHART_ROUTE + "{generation}/{name}", views.newsletter_chart),
        (
            "/article-list/resources/{locale}/{cohort}/{basis}/directory-{name}",
            views.quality_directory,
        ),
        (enwiki_articles.DIRECTORY_ROUTE + "{locale}", views.enwiki_directory),
        ("/article-list/resources/{resource:path}", views.quality_resource),
        ("/{asset:path}", views.asset),
    )
    for route, view in routes:
        http.add_api_route(
            route,
            _route(view),
            methods=["GET", "HEAD"],
            response_class=Response,
            response_model=None,
        )
    buffered = {*page_routes, *buffered_api, "/api/live"} - {"/logs/"}

    def buffering(request: Request) -> Buffering:
        """Select the delivery limit for a validated request.

        Returns:
            Which buffer limits apply before dispatch.
        """
        if request.scope["path"] not in buffered:
            return Buffering.NONE
        if _prepared_variant(request) is not None:
            return Buffering.PREPARED
        return Buffering.CUSTOM

    return Website(
        http,
        buffering=buffering,
        validate=_validate_request,
        policy=_response_policy,
        socket=views.live_socket,
    )


def main(argv: Sequence[str] | None = None) -> None:
    """Run Uvicorn with explicit runtime paths and bounded resources.

    Args:
        argv: Optional command-line arguments for offline verification.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=Path.cwd())
    parser.add_argument("--host", default="0.0.0.0")  # ruff: ignore[hardcoded-bind-all-interfaces]
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args(argv)
    if not 0 <= options.port <= _MAX_PORT:
        parser.error("--port must be between 0 and 65535")
    with open_run_log(options.runtime / "logs"), suppress(KeyboardInterrupt):
        uvicorn.run(
            create_app(options.runtime),
            host=options.host,
            port=options.port,
            limit_concurrency=64,
            ws="websockets-sansio",
            ws_max_size=_SOCKET_MESSAGE_BYTES,
            ws_max_queue=16,
            ws_ping_interval=_SOCKET_HEARTBEAT_SECONDS,
            ws_ping_timeout=_SOCKET_HEARTBEAT_SECONDS,
            timeout_keep_alive=15,
            h11_max_incomplete_event_size=64 * 1024,
            proxy_headers=False,
            access_log=False,
            server_header=False,
            log_level="info",
        )


if __name__ == "__main__":
    main()
