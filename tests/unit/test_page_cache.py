"""Verify concurrent rendered-page reuse, expiry, and memory bounds."""

from concurrent.futures import ThreadPoolExecutor, wait
from http import HTTPStatus
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import Mock, patch

from webservice.page_cache import PageCache, PageDocument

_KEY = ("/", "en")
_INPUT = ("snapshot",)
_WAIT_SECONDS = 5.0


def _current() -> bool:
    """Confirm that the test's saved input is unchanged.

    Returns:
        The current result for a fixed input fixture.
    """
    return True


class TestPageCache(TestCase):
    """Keep observation freshness independent of request frequency."""

    @staticmethod
    def test_expiry_does_not_slide_when_a_page_is_read() -> None:
        """Expire a popular page sixty seconds after rendering."""
        cache = PageCache()
        with patch(
            "webservice.page_cache.time.monotonic",
            return_value=0,
        ):
            cache.put(("/", "en"), ("snapshot",), "first")
        with patch(
            "webservice.page_cache.time.monotonic",
            return_value=59,
        ):
            assert cache.get(("/", "en"), ("snapshot",)) == "first"
        with patch(
            "webservice.page_cache.time.monotonic",
            return_value=60,
        ):
            assert cache.get(("/", "en"), ("snapshot",)) is None

    @staticmethod
    def test_inputs_and_locales_keep_independent_html() -> None:
        """Invalidate changed observations and keep locales distinct."""
        cache = PageCache()
        cache.put(("/", "en"), ("before",), "old")
        cache.put(("/", "zh-hant"), ("before",), "舊")
        assert cache.get(("/", "en"), ("after",)) is None
        assert cache.get(("/", "zh-hant"), ("before",)) == "舊"

    @staticmethod
    def test_memory_bounds_count_utf8_bytes_and_evict_oldest() -> None:
        """Bound both cached documents and their total encoded size."""
        cache = PageCache()
        with (
            patch("webservice.page_cache._MAX_BYTES", 6),
            patch("webservice.page_cache._MAX_ENTRIES", 2),
        ):
            cache.put(("first",), (), "甲")
            cache.put(("second",), (), "乙")
            assert cache.get(("first",), ()) == "甲"
            cache.put(("third",), (), "丙")
            assert cache.get(("second",), ()) is None
            assert cache.get(("first",), ()) == "甲"
            cache.put(("first",), (), "too large")
            assert cache.get(("first",), ()) is None
            cache.put(("fourth",), (), "a")
            cache.put(("fifth",), (), "b")
            assert cache.get(("third",), ()) is None

    @staticmethod
    def test_idle_expiry_releases_all_old_documents() -> None:
        """Release stale pages without another request."""
        cache = PageCache()
        with patch("webservice.page_cache.time.monotonic", return_value=0):
            cache.put(("old",), (), "甲")
        with patch("webservice.page_cache.time.monotonic", return_value=30):
            cache.put(("newer",), (), "乙")
        with patch("webservice.page_cache.time.monotonic", return_value=60):
            cache.expire()
            assert cache.get(("old",), ()) is None
            assert cache.get(("newer",), ()) == "乙"
        with patch("webservice.page_cache.time.monotonic", return_value=90):
            cache.expire()
        # A dead cache must retain neither page strings nor byte counts.
        assert vars(cache)["_entries"] == {}
        assert vars(cache)["_bytes"] == 0

    @staticmethod
    def test_concurrent_requests_render_once() -> None:
        """Serve eight cold requests with one Redis read and render."""
        shared = Mock()
        shared.read.return_value = None
        cache = PageCache(shared)
        entered = Event()
        release = Event()
        count = 8
        waiting = Barrier(count)
        document = PageDocument("prepared")

        def build() -> PageDocument:
            entered.set()
            assert release.wait(timeout=4)
            return document

        def join(*args: object, **kwargs: object) -> tuple:
            waiting.wait(timeout=4)
            return wait(*args, **kwargs)

        render = Mock(side_effect=build)
        with (
            ThreadPoolExecutor(max_workers=count) as pool,
            patch("webservice.page_cache.wait", side_effect=join),
        ):
            owner = pool.submit(
                cache.render,
                _KEY,
                _INPUT,
                render,
                is_current=_current,
                shared=True,
            )
            try:
                assert entered.wait(timeout=4)
                readers = [
                    pool.submit(
                        cache.render,
                        _KEY,
                        _INPUT,
                        render,
                        is_current=_current,
                        shared=True,
                    )
                    for _ in range(count - 1)
                ]
                waiting.wait(timeout=4)
            finally:
                release.set()
            assert all(
                reader.result(timeout=4) == document
                for reader in (owner, *readers)
            )
        assert (
            cache.render(
                _KEY,
                _INPUT,
                render,
                is_current=_current,
            )
            == document
        )
        render.assert_called_once_with()
        shared.read.assert_called_once_with(_KEY, _INPUT)
        shared.put.assert_called_once_with(_KEY, _INPUT, document.content)

    @staticmethod
    def test_generations_and_representations_render_independently() -> None:
        """Accept newer work while an obsolete render is still open."""
        cache = PageCache()
        entered = Event()
        release = Event()
        latest = _INPUT

        def old_build() -> PageDocument:
            entered.set()
            assert release.wait(timeout=4)
            return PageDocument("old")

        def new_build() -> PageDocument:
            return PageDocument("new")

        with ThreadPoolExecutor(max_workers=1) as pool:
            old = pool.submit(
                cache.render,
                _KEY,
                _INPUT,
                old_build,
                is_current=lambda: latest == _INPUT,
            )
            try:
                assert entered.wait(timeout=4)
                latest = ("replaced",)
                assert cache.render(
                    _KEY,
                    latest,
                    new_build,
                    is_current=_current,
                ) == PageDocument("new")
                assert cache.render(
                    ("/", "zh-hant"),
                    _INPUT,
                    new_build,
                    is_current=_current,
                ) == PageDocument("new")
            finally:
                release.set()
            assert old.result(timeout=4).content == "old"
        assert cache.get(_KEY, _INPUT) is None
        assert cache.get(_KEY, latest) == "new"

    def test_failed_build_wakes_waiters_and_retries(self) -> None:
        """Distinguish a renderer timeout from a wait timeout."""
        cache = PageCache()
        entered = Event()
        release = Event()
        waiting = Barrier(2)

        def build() -> PageDocument:
            entered.set()
            assert release.wait(timeout=4)
            message = "render failed"
            raise TimeoutError(message)

        def join(*args: object, **kwargs: object) -> tuple:
            waiting.wait(timeout=4)
            return wait(*args, **kwargs)

        render = Mock(side_effect=build)
        with (
            ThreadPoolExecutor(max_workers=2) as pool,
            patch("webservice.page_cache.wait", side_effect=join),
        ):
            first = pool.submit(
                cache.render,
                _KEY,
                _INPUT,
                render,
                is_current=_current,
            )
            try:
                assert entered.wait(timeout=4)
                second = pool.submit(
                    cache.render,
                    _KEY,
                    _INPUT,
                    render,
                    is_current=_current,
                )
                waiting.wait(timeout=4)
            finally:
                release.set()
            for reader in (first, second):
                with self.assertRaisesRegex(  # ruff: ignore[pytest-unittest-raises-assertion] - Use the project's unittest runner.
                    TimeoutError,
                    "render failed",
                ):
                    reader.result(timeout=4)
        render.assert_called_once_with()
        assert vars(cache)["_flights"] == {}
        render.side_effect = None
        render.return_value = PageDocument("retry")
        assert (
            cache.render(
                _KEY,
                _INPUT,
                render,
                is_current=_current,
            ).content
            == "retry"
        )

    @staticmethod
    def test_error_status_is_never_stored() -> None:
        """Retry HTTP errors even when the saved files are unchanged."""
        cache = PageCache()
        missing = PageDocument("missing", HTTPStatus.NOT_FOUND)
        render = Mock(return_value=missing)
        assert (
            cache.render(
                _KEY,
                _INPUT,
                render,
                is_current=_current,
            )
            == missing
        )
        assert cache.get(_KEY, _INPUT) is None

    @staticmethod
    def test_flight_count_and_wait_are_bounded() -> None:
        """Allow a request to proceed when it cannot join a render."""
        cache = PageCache()
        entered = Event()
        release = Event()

        def build() -> PageDocument:
            entered.set()
            assert release.wait(timeout=4)
            return PageDocument("owner")

        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch("webservice.page_cache._MAX_FLIGHTS", 1),
            patch(
                "webservice.page_cache.wait",
                return_value=(set(), set()),
            ) as wait_for_render,
        ):
            owner = pool.submit(
                cache.render,
                _KEY,
                _INPUT,
                build,
                is_current=_current,
            )
            try:
                assert entered.wait(timeout=4)
                fallback = Mock(return_value=PageDocument("direct"))
                assert (
                    cache.render(
                        _KEY,
                        ("other",),
                        fallback,
                        is_current=_current,
                    ).content
                    == "direct"
                )
                assert (
                    cache.render(
                        _KEY,
                        _INPUT,
                        fallback,
                        is_current=_current,
                    ).content
                    == "direct"
                )
                wait_for_render.assert_called_once()
                timeout = wait_for_render.call_args.kwargs["timeout"]
                assert 0 < timeout <= _WAIT_SECONDS
                assert len(vars(cache)["_flights"]) == 1
                assert vars(cache)["_entries"] == {}
            finally:
                release.set()
            assert owner.result(timeout=4).content == "owner"

    @staticmethod
    def test_expired_flight_cannot_replace_its_successor() -> None:
        """Retire an expired render while its owner remains blocked."""
        cache = PageCache()
        entered = Event()
        release = Event()
        clock = 0.0

        def build() -> PageDocument:
            entered.set()
            assert release.wait(timeout=4)
            return PageDocument("expired")

        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch(
                "webservice.page_cache.time.monotonic",
                side_effect=lambda: clock,
            ),
        ):
            owner = pool.submit(
                cache.render,
                _KEY,
                _INPUT,
                build,
                is_current=_current,
            )
            try:
                assert entered.wait(timeout=4)
                clock = _WAIT_SECONDS
                cache.expire()
                assert vars(cache)["_flights"] == {}
                cache.render(
                    _KEY,
                    _INPUT,
                    Mock(return_value=PageDocument("current")),
                    is_current=_current,
                )
            finally:
                release.set()
            assert owner.result(timeout=4).content == "expired"
            assert cache.get(_KEY, _INPUT) == "current"
