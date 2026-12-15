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

from data.articles import quality_pages as pages
from data.revision_invalidations import notify

if TYPE_CHECKING:
    from typing import BinaryIO

_AUTHOR = "author-1.html"
_TIMEOUT = 5
_MODEL = '{"model":1}'
_UPDATED = '{"model":2}'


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
                _MODEL,
                (1,),
                resources={old: "old catalog", _AUTHOR: "old author"},
            )
            assert pages.read(self.path) == _MODEL
            assert pages.read_resource(self.path, old) == "old catalog"
            assert pages.read_resource(self.path, _AUTHOR) == "old author"
            decode.assert_called_once()

            pages.save(
                self.path,
                _UPDATED,
                (2,),
                resources={fresh: "new catalog"},
            )
            assert pages.read(self.path) == _UPDATED
            assert pages.read_resource(self.path, fresh) == "new catalog"
            assert pages.read_resource(self.path, old) == "old catalog"
            assert pages.read_resource(self.path, _AUTHOR) is None
            assert decode.call_count == 2

    def test_replacement_completes_while_a_previous_read_is_in_flight(
        self,
    ) -> None:
        """Keep in-flight results tied to their open file."""
        pages.save(self.path, _MODEL, (), resources={_AUTHOR: "old author"})
        updated = pages.path_for(self.root / "updated", "en")
        pages.save(updated, _UPDATED, (), resources={_AUTHOR: "new author"})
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
                updated.replace(self.path)
                new = pool.submit(pages.read_resource, self.path, _AUTHOR)
                assert new.result(_TIMEOUT) == "new author"
            finally:
                release.set()
            assert old.result(_TIMEOUT) == "old author"
            assert pages.read_resource(self.path, _AUTHOR) == "new author"

    def test_same_generation_shares_an_in_flight_decode(self) -> None:
        """Join an active decode when another reader opens the file."""
        pages.save(self.path, _MODEL, ())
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
            assert first.result(_TIMEOUT) == second.result(_TIMEOUT) == _MODEL
            decode.assert_called_once()

    def test_absence_and_invalid_generation_can_be_retried(self) -> None:
        """Retry validation and observe a subsequent valid write."""
        assert pages.read(self.path) is None
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"schema":4,"model":[]}', encoding="utf-8")
        with patch.object(
            pages,
            "_decode_bundle",
            wraps=pages._decode_bundle,
        ) as decode:
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "Invalid prepared"):
                    pages.read(self.path)
            assert decode.call_count == 2
            pages.save(self.path, _MODEL, (1,))
            decode.reset_mock()
            assert pages.read(self.path) == _MODEL
            decode.assert_called_once()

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
                _MODEL,
                (1,),
                resources={name: content},
            )
            assert pages.read_resource(self.path, name) == content
            with self.assertRaisesRegex(ValueError, "resource exceeds"):
                pages.save(
                    self.path,
                    _UPDATED,
                    (2,),
                    resources={_resource(content): content},
                )
            assert pages.read(self.path) == _MODEL
        with (
            patch.object(pages, "_MAX_DIRECTORY_BYTES", 128),
            self.assertRaisesRegex(ValueError, "Invalid compressed"),
        ):
            pages.read_resource(self.path, name)

    def test_directory_loads_bounded_metadata_from_one_bundle(self) -> None:
        """Read large metadata across individually bounded shards."""
        metadata = {
            str(key): {"public_editors": ["Editor"] * 60}
            for key in range(1, 4)
        }
        resources = {}
        references = []
        for shard in pages.metadata_shards(metadata):
            if not shard:
                references.append(None)
                continue
            content = dumps(shard)
            name = _resource(content).replace("catalog-", "metadata-", 1)
            resources[name] = content
            references.append(name)
        directory = dumps({"metadata_shards": references})
        name = _resource(directory).replace("catalog-", "directory-", 1)
        resources[name] = directory
        assert len(directory) < 512 < len(dumps(metadata))
        with patch.multiple(
            pages, _MAX_DIRECTORY_BYTES=512, _MAX_METADATA_BYTES=768
        ):
            pages.save(self.path, _MODEL, (), resources=resources)
            with patch.object(
                pages, "_read_bundle", wraps=pages._read_bundle
            ) as read:
                assert pages.read_directory(self.path, name) == {
                    "article_metadata": metadata
                }
                read.assert_called_once_with(self.path)
        with (
            patch.object(pages, "_MAX_METADATA_BYTES", 128),
            self.assertRaisesRegex(ValueError, "Invalid compressed"),
        ):
            pages.read_directory(self.path, name)
        body = dumps({"1": {"creator": "a" * 200}})
        oversized = _resource(body).replace("catalog-", "metadata-", 1)
        with (
            patch.object(pages, "_MAX_METADATA_BYTES", 128),
            self.assertRaisesRegex(ValueError, "resource exceeds"),
        ):
            pages.save(
                self.path,
                _UPDATED,
                (),
                resources={oversized: body},
            )
        assert pages.read(self.path) == _MODEL

    def test_directory_rejects_invalid_metadata_references(self) -> None:
        """Reject partial shards, misplaced pages and foreign names."""
        content = dumps({"1": {"creator": "Editor"}})
        name = _resource(content).replace("catalog-", "metadata-", 1)
        catalog = _resource(content)
        missing = _resource("{}").replace("catalog-", "metadata-", 1)
        pages.save(self.path, _MODEL, ())
        for references in (
            [],
            [None, catalog] + [None] * 6,
            [None, missing] + [None] * 6,
            [name] + [None] * 7,
            [None, name, name] + [None] * 5,
        ):
            with self.subTest(references=references):
                body = dumps({"metadata_shards": references})
                directory = _resource(body).replace(
                    "catalog-", "directory-", 1
                )
                resources = {
                    directory: body,
                    name: content,
                    catalog: content,
                }
                with self.assertRaisesRegex(ValueError, "metadata shards"):
                    pages.save(self.path, _UPDATED, (), resources=resources)
                assert pages.read(self.path) == _MODEL
                damaged = pages._Bundle(
                    self.path.name, "", "", _UPDATED, resources, {}
                )
                with (
                    patch.object(pages, "_read_bundle", return_value=damaged),
                    self.assertRaisesRegex(ValueError, "metadata shards"),
                ):
                    pages.read_directory(self.path, directory)
        with self.assertRaisesRegex(ValueError, "metadata entry"):
            pages.metadata_shards({"001": {}})

    def test_entry_and_byte_budgets_evict_oldest_bundles(self) -> None:
        """Enforce both cache limits and favor recent entries."""
        paths = [self.root / f"{index}.json" for index in range(3)]
        model = dumps({"content": "a" * 1500})
        for path in paths:
            pages.save(path, model, (1,))
        for limit, maximum in (
            ("_MAX_CACHED_BUNDLES", 2),
            ("_MAX_CACHED_BYTES", 4096),
        ):
            with (
                self.subTest(limit=limit),
                patch.object(pages, "_BUNDLES", pages._BundleCache()),
                patch.object(pages, limit, maximum),
                patch.object(
                    pages,
                    "_decode_bundle",
                    wraps=pages._decode_bundle,
                ) as decode,
            ):
                for index in (0, 1, 0, 2, 0, 1):
                    assert pages.read(paths[index]) == model
                assert decode.call_count == 4

    def test_cache_hit_still_requires_a_safe_parent(self) -> None:
        """Reject a symlink to a previously read file's parent."""
        pages.save(self.path, _MODEL, ())
        assert pages.read(self.path) == _MODEL
        moved = self.path.parent.rename(self.root / "moved")
        self.path.parent.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(OSError):
            pages.read(self.path)

    def test_corrupt_or_different_generation_requires_rebuild(self) -> None:
        """Validate content before considering a preset reusable."""
        pages.save(self.path, _MODEL, (12,))
        assert pages.matches(self.path, (12,))
        assert not pages.matches(self.path, (13,))
        self.path.write_bytes(self.path.read_bytes().replace(b":1", b":8"))
        assert not pages.matches(self.path, (12,))
        with self.assertRaisesRegex(ValueError, "digest"):
            pages.read(self.path)
        pages.save(self.path, _UPDATED, (13,))
        assert pages.matches(self.path, (13,))

    def test_restriction_retires_prior_resources_and_views(self) -> None:
        """Expire warm directory URLs when visibility changes."""
        prior = _resource("prior")
        fresh = _resource("fresh")
        pages.save(self.path, _MODEL, (), resources={prior: "prior"})
        before = pages.identity(self.path)
        assert pages.read_resource(self.path, prior) == "prior"
        notify(self.root)
        assert pages.identity(self.path) != before
        assert pages.read_resource(self.path, prior) is None
        assert pages.read(self.path) is None
        assert not pages.matches(self.path, ())
        with self.assertRaisesRegex(ValueError, "visibility changed"):
            pages.save(self.path, _MODEL, (), expected_epoch=())
        pages.save(self.path, _UPDATED, (), resources={fresh: "fresh"})
        assert pages.read_resource(self.path, prior) is None
        assert pages.read_resource(self.path, fresh) == "fresh"

    def test_other_preset_cannot_replace_a_generation(self) -> None:
        """Reject intact files copied from a different cohort."""
        alternate = pages.path_for(self.root, "en", all_grades=False)
        pages.save(alternate, _MODEL, (1,))
        alternate.replace(self.path)
        assert not pages.matches(self.path, (1,))
        with self.assertRaisesRegex(ValueError, "preset"):
            pages.read(self.path)

    def test_reuse_immutable_packed_resources(self) -> None:
        """Preserve exact bytes without compressing stable resources."""
        content = "zlib:abc"
        name = _resource(content)
        pages.save(self.path, _MODEL, (1,), resources={name: content})
        with patch.object(
            pages, "_pack_resource", wraps=pages._pack_resource
        ) as pack:
            pages.save(self.path, _UPDATED, (2,), resources={name: content})
            pack.assert_called_once_with(_UPDATED, pages._MAX_RESOURCE_BYTES)
        assert pages.read_resource(self.path, name) == content

    def test_invalid_replacement_keeps_complete_preset(self) -> None:
        """Check new payloads and digests before selecting a model."""
        pages.save(self.path, _MODEL, ())
        with self.assertRaises(ValueError):
            pages.save(self.path, "<html>", ())
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            pages.save(
                self.path,
                _UPDATED,
                (),
                resources={_resource("expected"): "actual"},
            )
        assert pages.read(self.path) == _MODEL
