"""Negotiate the finite set of public views built by the refresh job."""

from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
from time import perf_counter
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from starlette.requests import Request
from starlette.responses import Response

from data.caching.http_views import RestrictedGenerationError
from webservice import (
    article_badges,
    browser,
    enwiki_articles,
    reader_observations,
)
from webservice.consistency import CHECKS_HISTORY_MEDIA_TYPE
from webservice.http import accepts_gzip
from webservice.presentation import Interface
from webservice.quality_history import ENGLISH_ROUTE, ROUTE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from data.caching.http_views import PreparedViews

DASHBOARD_API = "/api/dashboard"
_ARTICLE = "/article-list/"
_DIRECTORIES = {_ARTICLE, enwiki_articles.ROUTE}
_NATIVE = {ROUTE, ENGLISH_ROUTE, article_badges.ROUTE, enwiki_articles.ROUTE}
_PATHS = {
    *_NATIVE,
    *reader_observations.ROUTES,
    _ARTICLE,
    "/checks/",
    "/newsletter/",
    "/about/",
    "/data/",
}
_HTML = "text/html; charset=utf-8"


class PreparedResponse(Response):
    """Mark a response whose content encoding is already negotiated."""


@dataclass(frozen=True, slots=True)
class Variant:
    """Identify a credential-free public document."""

    path: str
    locale: str
    mode: str = "default"
    cohort: str = ""

    @property
    def key(self) -> str:
        """The manifest name for this public representation."""
        return f"{self.path}:{self.locale}:{self.mode}:{self.cohort}"

    def request(self) -> Request:
        """Create a canonical request for offline rendering.

        Returns:
            A local request without any user headers, cookies or host.
        """
        query = {}
        accept = _HTML
        if self.mode == "fragment":
            query["locale"] = self.locale
            accept = reader_observations.MEDIA_TYPE
        elif self.mode == "model":
            accept = browser.PAGE_DATA_TYPE
        elif self.mode not in {"default", "api"}:
            query["render"] = self.mode
        if self.cohort:
            query["all_grades"] = self.cohort
        return Request({
            "type": "http",
            "path": self.path,
            "method": "GET",
            "query_string": urlencode(query).encode("ascii"),
            "headers": [
                (b"accept", accept.encode("ascii")),
                (b"accept-language", self.locale.encode("ascii")),
            ],
        })


def variants() -> Iterator[Variant]:
    """Enumerate public representations in catalog reuse order.

    Yields:
        The HTML, browser models and reader fragments to prepare.
    """
    yield Variant(DASHBOARD_API, "en", "api")
    for path in sorted(_PATHS):
        locales = (
            reader_observations.LOCALES
            if path in reader_observations.ROUTES
            else reader_observations.PAGE_LOCALES
        )
        for locale in sorted(locales):
            for cohort in ("", "0") if path == _ARTICLE else ("",):
                yield Variant(path, locale, "default", cohort)
                if path in _DIRECTORIES:
                    yield Variant(path, locale, "html", cohort)
                if path not in _NATIVE:
                    yield Variant(path, locale, "model", cohort)
                    yield Variant(path, locale, "vue", cohort)
            if path in reader_observations.ROUTES:
                yield Variant(path, locale, "fragment")


def select(request: Request, locale: str) -> Variant | None:
    """Choose a cached variant only for identical validated controls.

    Eligibility is independent of the negotiated page locale. Admission
    can check the controls before the worker resolves the locale.

    Returns:
        A public key or none for request-specific selections.
    """
    path = request.scope["path"]
    accept = request.headers.get("Accept")
    query = request.query_params
    if path == DASHBOARD_API:
        return Variant(path, "en", "api")
    if (
        path not in _PATHS
        or len(query) != len(query.multi_items())
        or (path == "/checks/" and accept == CHECKS_HISTORY_MEDIA_TYPE)
    ):
        return None
    if (
        path in reader_observations.ROUTES
        and accept == reader_observations.MEDIA_TYPE
    ):
        return (
            Variant(path, query["locale"], "fragment")
            if set(query) == {"locale"}
            and query["locale"] in reader_observations.LOCALES
            else None
        )
    mode = query.get("render")
    cohort = query.get("all_grades", "")
    if (
        set(query) - {"lang", "render", "all_grades"}
        or (
            "all_grades" in query
            and not (path == _ARTICLE and cohort in {"0", "1"})
        )
        or mode not in {None, "html", "vue"}
    ):
        return None
    if mode == "html":
        mode = "html" if path in _DIRECTORIES else "default"
    elif path in _NATIVE:
        mode = "default"
    elif accept == browser.PAGE_DATA_TYPE:
        mode = "model"
    elif mode == "vue" and "lang" in query:
        # The embedded noscript link preserves this explicit argument.
        return None
    return Variant(
        path, locale, mode or "default", "0" if cohort == "0" else ""
    )


def _information_only(request: Request) -> bool:
    """Return whether the page needs no saved wiki observations."""
    path = request.scope["path"]
    return path == "/about/" or (
        path == "/data/" and "file" not in request.query_params
    )


def _withdrawn() -> Response:
    """Return a retryable response without withdrawn content."""
    return Response(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        headers={"Retry-After": "30"},
    )


def render_current(
    cache: PreparedViews, request: Request, render: Callable[[], Response]
) -> Response:
    """Check custom and cold views before and after rendering.

    Returns:
        A dynamic response or a retry when visibility has changed.
    """
    path = request.scope["path"]
    if path not in _PATHS and path != DASHBOARD_API:
        return render()
    if _information_only(request):
        return render()
    try:
        epoch = cache.check_visibility()
    except RestrictedGenerationError, OSError:
        return _withdrawn()
    response = render()
    try:
        if cache.check_visibility() == epoch:
            return response
    except RestrictedGenerationError, OSError:
        pass
    return _withdrawn()


def lookup(
    cache: PreparedViews, request: Request, variant: Variant | None
) -> Response | None:
    """Serve prepared bytes with the live route's negotiation policy.

    Returns:
        An immutable body, conditional response or cold cache miss.
    """
    if variant is None:
        return None
    start = perf_counter()
    compressed = accepts_gzip(request.headers.get("Accept-Encoding", ""))
    try:
        result = cache.read(
            variant.key,
            compressed=compressed,
            if_none_match=request.headers.get("If-None-Match"),
        )
    except RestrictedGenerationError, OSError:
        # Only these help views can render without any wiki evidence.
        return None if _information_only(request) else _withdrawn()
    if result is None:
        return None
    headers = {
        "Content-Language": Interface(variant.locale).language_tag,
        "Vary": "Accept, Accept-Language, Cookie, Accept-Encoding",
        "Server-Timing": f"prepared;dur={(perf_counter() - start) * 1000:.2f}",
    }
    if variant.path == DASHBOARD_API:
        headers.pop("Content-Language")
        headers["Vary"] = "Accept-Encoding"
    if result.validator:
        headers["ETag"] = result.validator
        headers["Vary"] = "Accept, Accept-Encoding"
        if not result.body:
            return PreparedResponse(
                status_code=HTTPStatus.NOT_MODIFIED,
                headers=headers,
            )
    if compressed:
        headers["Content-Encoding"] = "gzip"
    return PreparedResponse(
        result.body,
        media_type={
            "api": "application/json; charset=utf-8",
            "model": browser.PAGE_DATA_TYPE,
            "fragment": reader_observations.MEDIA_TYPE,
        }.get(variant.mode, _HTML),
        headers=headers,
    )
