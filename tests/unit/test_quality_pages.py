"""Verify reuse and isolation for prepared Article List bundles."""

# Exercise cache internals with fixed limits and unittest assertions.
# ruff: file-ignore[magic-value-comparison,private-member-access,pytest-unittest-raises-assertion]

from concurrent.futures import Future, ThreadPoolExecutor
from hashlib import sha256
from json import dumps
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import patch

import polars as pl

from data.articles import quality_pages as pages
from shared.support.cache import ParquetCache
from shared.support.files import atomic_json

if TYPE_CHECKING:
    from typing import BinaryIO

_AUTHOR = "author-1.html"
_TIMEOUT = 5


def _resource(content: str) -> str:
    """Give a fixture the name of a digest-addressed resource.

    Returns:
        The public filename with the fixture's SHA-256 digest.
    """
    return f"catalog-{sha256(content.encode()).hexdigest()}.json"


class TestPreparedQualityPages(TestCase):
    """Serve one saved generation to page and resource requests."""

    def setUp(self) -> None:
        """Isolate the storage and process cache for each case."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = pages.path_for(self.root, "en")
        self.enterContext(
            patch.object(pages, "_BUNDLES", pages._BundleCache()),
        )

    def test_page_and_resource_reads_reuse_the_validated_bundle(self) -> None:
        """Share a decode across distinct resources and views."""
        old = _resource("old catalog")
        fresh = _resource("new catalog")
        with patch.object(
            pages,
            "_decode_bundle",
            wraps=pages._decode_bundle,
        ) as decode:
            pages.save(
                self.path,
                "<main>Saved</main>",
                (1,),
                resources={old: "old catalog", _AUTHOR: "old author"},
                browser='{"model":1}',
            )
            assert pages.read(self.path) == "<main>Saved</main>"
            assert pages.read(self.path, browser=True) == '{"model":1}'
            assert pages.read_resource(self.path, old) == "old catalog"
            assert pages.read_resource(self.path, _AUTHOR) == "old author"
            decode.assert_called_once()

            pages.save(
                self.path,
                None,
                (2,),
                resources={fresh: "new catalog"},
                browser='{"model":2}',
            )
            assert pages.read(self.path, browser=True) == '{"model":2}'
            assert pages.read_resource(self.path, fresh) == "new catalog"
            assert pages.read_resource(self.path, old) == "old catalog"
            assert pages.read_resource(self.path, _AUTHOR) is None
            assert decode.call_count == 2

    def test_replacement_completes_while_a_previous_read_is_in_flight(
        self,
    ) -> None:
        """Keep in-flight results tied to their open file."""
        pages.save(self.path, "old", (), resources={_AUTHOR: "old author"})
        entered, release = Event(), Event()
        decode_bundle = pages._decode_bundle

        def delayed_decode(stream: BinaryIO) -> pages._Bundle:
            if not entered.is_set():
                entered.set()
                assert release.wait(_TIMEOUT)
            return decode_bundle(stream)

        with (
            patch.object(pages, "_decode_bundle", side_effect=delayed_decode),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            old = pool.submit(pages.read_resource, self.path, _AUTHOR)
            try:
                assert entered.wait(_TIMEOUT)
                atomic_json(
                    self.path,
                    {
                        "schema": 3,
                        "browser": "new",
                        "resources": {_AUTHOR: "new author"},
                    },
                    max_bytes=pages.MAX_BYTES,
                )
                new = pool.submit(pages.read_resource, self.path, _AUTHOR)
                assert new.result(_TIMEOUT) == "new author"
            finally:
                release.set()
            assert old.result(_TIMEOUT) == "old author"
            assert pages.read_resource(self.path, _AUTHOR) == "new author"

    def test_same_generation_shares_an_in_flight_decode(self) -> None:
        """Join an active decode when another reader opens the file."""
        pages.save(self.path, "saved", ())
        entered, waiting, release = Event(), Event(), Event()
        decode_bundle = pages._decode_bundle
        pending: Future[pages._Bundle] = Future()
        pending_result = pending.result

        def delayed_decode(stream: BinaryIO) -> pages._Bundle:
            entered.set()
            assert release.wait(_TIMEOUT)
            return decode_bundle(stream)

        def wait_for_result() -> pages._Bundle:
            waiting.set()
            return pending_result(_TIMEOUT)

        with (
            patch.object(pending, "result", side_effect=wait_for_result),
            patch.object(pages, "Future", return_value=pending),
            patch.object(
                pages,
                "_decode_bundle",
                side_effect=delayed_decode,
            ) as decode,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(pages.read, self.path)
            try:
                assert entered.wait(_TIMEOUT)
                second = pool.submit(pages.read, self.path)
                assert waiting.wait(_TIMEOUT)
            finally:
                release.set()
            assert first.result(_TIMEOUT) == second.result(_TIMEOUT) == "saved"
            decode.assert_called_once()

    def test_absence_and_invalid_generation_can_be_retried(self) -> None:
        """Retry validation and observe a subsequent valid write."""
        assert pages.read(self.path) is None
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"schema":3,"browser":[]}', encoding="utf-8")
        with patch.object(
            pages,
            "_decode_bundle",
            wraps=pages._decode_bundle,
        ) as decode:
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "Invalid prepared"):
                    pages.read(self.path, browser=True)
            assert decode.call_count == 2
            pages.save(self.path, None, (1,), browser="valid")
            assert pages.read(self.path, browser=True) == "valid"
            assert decode.call_count == 3

    def test_full_directory_has_its_own_bounded_payload(self) -> None:
        """Read private directories within their own size limit."""
        content = dumps({"articles": [{"page_id": 1}] * 16})
        name = _resource(content).replace("catalog-", "directory-", 1)
        with patch.multiple(
            pages,
            _MAX_RESOURCE_BYTES=128,
            _MAX_DIRECTORY_BYTES=512,
        ):
            pages.save(
                self.path,
                None,
                (1,),
                resources={name: content},
                browser="saved",
            )
            assert pages.read_resource(self.path, name) == content
            with self.assertRaisesRegex(ValueError, "resource exceeds"):
                pages.save(
                    self.path,
                    None,
                    (2,),
                    resources={_resource(content): content},
                    browser="replacement",
                )
            assert pages.read(self.path, browser=True) == "saved"
        with (
            patch.object(pages, "_MAX_DIRECTORY_BYTES", 128),
            self.assertRaisesRegex(ValueError, "Invalid compressed"),
        ):
            pages.read_resource(self.path, name)

    def test_entry_and_byte_budgets_evict_oldest_bundles(self) -> None:
        """Enforce both cache limits and favor recent entries."""
        paths = [self.root / f"{index}.json" for index in range(3)]
        for path in paths:
            atomic_json(
                path,
                {"schema": 3, "browser": "a" * 1500},
                max_bytes=pages.MAX_BYTES,
            )
        for limits in (
            {"_MAX_CACHED_BUNDLES": 2},
            {"_MAX_CACHED_BYTES": 4096},
        ):
            with (
                self.subTest(limits=limits),
                patch.multiple(pages, _BUNDLES=pages._BundleCache(), **limits),
                patch.object(
                    pages,
                    "_decode_bundle",
                    wraps=pages._decode_bundle,
                ) as decode,
            ):
                for index in (0, 1, 0, 2, 0, 1):
                    assert pages.read(paths[index], browser=True) == "a" * 1500
                assert decode.call_count == 4

    def test_cache_hit_still_requires_a_safe_parent(self) -> None:
        """Reject a symlink to a previously read file's parent."""
        pages.save(self.path, "saved", ())
        assert pages.read(self.path) == "saved"
        moved = self.path.parent.rename(self.root / "moved")
        self.path.parent.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(OSError):
            pages.read(self.path)

    def test_legacy_parquet_yields_to_a_json_generation(self) -> None:
        """Continue serving retained presets while JSON has priority."""
        self.path.parent.mkdir(parents=True)
        ParquetCache(
            schema={"payload": pl.String},
            contract="prepared-values:1",
            max_rows=1,
            max_bytes=pages.MAX_BYTES,
        ).write(
            self.path.with_suffix(".parquet"),
            pl.DataFrame({"payload": ['{"schema":1,"html":"legacy"}']}),
        )
        assert pages.read(self.path, browser=True) == "legacy"
        pages.save(self.path, None, (), browser="fresh")
        assert pages.read(self.path, browser=True) == "fresh"
