"""Cache rendered pages briefly without writing runtime files."""

from __future__ import annotations

import time
from collections import OrderedDict
from concurrent.futures import Future, wait
from dataclasses import dataclass
from http import HTTPStatus
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from webservice.redis_page_cache import RedisPageCache

_MAX_BYTES = 8 * 1024 * 1024
_MAX_ENTRIES = 32
_MAX_AGE = 60
_MAX_FLIGHTS = 16
_FLIGHT_AGE = 5.0
type _Slot = tuple[tuple, tuple]


@dataclass(frozen=True, slots=True)
class PageDocument:
    """A rendered response that can be shared across request threads."""

    content: str
    status: int = HTTPStatus.OK


@dataclass(frozen=True, slots=True)
class _Entry:
    """Retain one document and its expiry."""

    expires_at: float
    content: str
    size: int


@dataclass(frozen=True, slots=True)
class _Flight:
    """Share a render outcome until its monotonic deadline."""

    result: Future[PageDocument]
    expires_at: float


class PageCache:
    """Reuse rendered documents until expiry or input changes."""

    def __init__(self, shared: RedisPageCache | None = None) -> None:
        """Start a local cache with optional shared storage."""
        self._shared = shared
        self._entries: OrderedDict[_Slot, _Entry] = OrderedDict()
        self._flights: dict[_Slot, _Flight] = {}
        self._bytes = 0
        self._lock = Lock()

    def get(
        self,
        key: tuple,
        identity: tuple,
        *,
        shared: bool = False,
    ) -> str | None:
        """Return a fresh document for the exact current input identity.

        Args:
            key: Page route, normalized query, and selected locale.
            identity: Current metadata of all saved input files.
            shared: Permit Redis reuse for a bounded prepared variant.

        Returns:
            Cached HTML, or None when it must be rendered again.
        """
        slot = key, identity
        with self._lock:
            self._expire(time.monotonic())
            entry = self._read_local(slot)
            if entry is not None:
                return entry.content
        if shared and self._shared is not None:
            cached = self._shared.read(key, identity)
            if cached is not None:
                content, seconds = cached
                self._remember(slot, content, seconds)
                return content
        return None

    def put(
        self,
        key: tuple,
        identity: tuple,
        content: str,
        *,
        shared: bool = False,
    ) -> None:
        """Retain a document within fixed byte and entry bounds.

        Args:
            key: Page route, normalized query, and selected locale.
            identity: Input metadata captured before rendering.
            content: Fully escaped document ready for delivery.
            shared: Store this bounded prepared variant in Redis.
        """
        self._remember((key, identity), content, _MAX_AGE)
        if shared and self._shared is not None:
            self._shared.put(key, identity, content)

    def render(
        self,
        key: tuple,
        identity: tuple,
        build: Callable[[], PageDocument],
        *,
        is_current: Callable[[], bool],
        shared: bool = False,
    ) -> PageDocument:
        """Reuse or coalesce rendering for one saved generation.

        Args:
            key: Route, controls, locale, and representation.
            identity: Exact saved inputs observed before opening them.
            build: Render with the current request's presentation scope.
            is_current: Confirm the saved inputs still match.
            shared: Allow this prepared representation to use Redis.

        Returns:
            A cached or rendered result. Callers that exceed the flight
            bounds build directly and skip cache installation.
        """
        slot = key, identity
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            entry = self._read_local(slot)
            if entry is not None:
                return PageDocument(entry.content)
            flight = self._flights.get(slot)
            owner = flight is None and len(self._flights) < _MAX_FLIGHTS
            if owner:
                flight = _Flight(Future(), now + _FLIGHT_AGE)
                self._flights[slot] = flight
        if flight is None:
            return build()
        if not owner:
            remaining = max(0.0, flight.expires_at - time.monotonic())
            ready, _ = wait((flight.result,), timeout=remaining)
            return flight.result.result() if ready else build()
        try:
            result = self._render(
                slot,
                flight,
                build,
                is_current,
                shared=shared,
            )
        except BaseException as error:
            flight.result.set_exception(error)
            raise
        else:
            flight.result.set_result(result)
            return result
        finally:
            with self._lock:
                if self._flights.get(slot) is flight:
                    del self._flights[slot]

    def _render(
        self,
        slot: _Slot,
        flight: _Flight,
        build: Callable[[], PageDocument],
        is_current: Callable[[], bool],
        *,
        shared: bool,
    ) -> PageDocument:
        """Complete one shared miss and publish valid results.

        Returns:
            The Redis result or the response produced in this process.
        """
        shared_cache = self._shared if shared else None
        if shared_cache is not None:
            cached = shared_cache.read(*slot)
            if cached is not None:
                content, seconds = cached
                received = time.monotonic()
                if is_current():
                    seconds -= time.monotonic() - received
                    if seconds > 0:
                        self._remember(slot, content, seconds, flight=flight)
                        return PageDocument(content)
        result = build()
        if (
            result.status == HTTPStatus.OK
            and is_current()
            and self._remember(slot, result.content, _MAX_AGE, flight=flight)
            and shared_cache is not None
        ):
            shared_cache.put(*slot, result.content)
        return result

    def _read_local(self, slot: _Slot) -> _Entry | None:
        """Update recency with the cache lock held.

        Returns:
            The matching entry after the caller has expired old entries.
        """
        entry = self._entries.get(slot)
        if entry is not None:
            self._entries.move_to_end(slot)
        return entry

    def _remember(
        self,
        slot: _Slot,
        content: str,
        seconds: float,
        *,
        flight: _Flight | None = None,
    ) -> bool:
        """Publish within local limits.

        Returns:
            Whether the result is still eligible to publish.
        """
        size = len(content.encode("utf-8"))
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            if flight is not None and self._flights.get(slot) is not flight:
                return False
            old = self._entries.pop(slot, None)
            if old is not None:
                self._bytes -= old.size
            if size > _MAX_BYTES:
                return True
            while self._entries and (
                self._bytes + size > _MAX_BYTES
                or len(self._entries) >= _MAX_ENTRIES
            ):
                self._bytes -= self._entries.popitem(last=False)[1].size
            self._entries[slot] = _Entry(now + seconds, content, size)
            self._bytes += size
        return True

    def close(self) -> None:
        """Release the shared cache's connections."""
        if self._shared is not None:
            self._shared.close()

    def expire(self) -> None:
        """Release expired documents even when no page is requested."""
        with self._lock:
            self._expire(time.monotonic())

    def _expire(self, now: float) -> None:
        """Drop expired documents and flights under the cache lock."""
        expired = [
            key
            for key, entry in self._entries.items()
            if now >= entry.expires_at
        ]
        for key in expired:
            self._bytes -= self._entries.pop(key).size
        for slot, flight in tuple(self._flights.items()):
            if now >= flight.expires_at:
                del self._flights[slot]
