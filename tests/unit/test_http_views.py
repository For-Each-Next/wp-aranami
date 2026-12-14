"""Exercise content-addressed HTTP generation publication and repair."""

from __future__ import annotations

import datetime as dt
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from data import revision_invalidations, revision_queue
from data.caching import http_views
from data.caching.http_views import (
    Document,
    PreparedViews,
    RestrictedGenerationError,
    needs_visibility_refresh,
    prepared_for,
)
from data.collection_leases import collection_lease

_NOW = dt.datetime(2026, 12, 13, 12, 15, tzinfo=dt.UTC)
_STEP = dt.timedelta(minutes=15)


class PreparedViewsTests(TestCase):
    """Require atomic replacement and scoped reuse."""

    def setUp(self) -> None:
        """Create a fresh cache with two independent inputs."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cache = PreparedViews(self.root)
        self.inputs = {"directory": (1,), "news": (2,)}
        self.build = Mock(side_effect=self.render)
        self.publish(_NOW)

    def render(self, route: str) -> Document:
        """Return a document identifying its pinned input."""
        return Document(f"{route}:{self.inputs[route][0]}".encode())

    def publish(self, cycle: dt.datetime) -> None:
        """Render and save an isolated scheduled generation."""
        self.cache.publish(cycle, self.inputs.copy, self.build)

    def test_restart_reuses_unchanged_views(self) -> None:
        """Warm only changed presets and keep one prior generation."""
        self.build.reset_mock()
        self.cache = PreparedViews(self.root)
        self.publish(_NOW + _STEP)
        self.build.assert_not_called()
        assert prepared_for(self.root, _NOW + _STEP)
        assert not prepared_for(self.root, _NOW)
        self.inputs["news"] = (3,)
        self.publish(_NOW + _STEP * 2)
        self.build.assert_called_once_with("news")
        result = self.cache.read("news", compressed=True)
        assert result
        assert gzip.decompress(result.body) == b"news:3"
        assert self.cache.read("directory", compressed=False) == Document(
            b"directory:1"
        )
        self.inputs["news"] = (4,)
        self.publish(_NOW + _STEP * 3)
        assert {
            gzip.decompress(path.read_bytes())
            for path in self.cache.directory.glob("*.gz")
        } == {b"directory:1", b"news:3", b"news:4"}

    def test_selection_binds_replica_completions(self) -> None:
        """Guard reuse against a changed SQL observation in the slot."""
        observed_at = _NOW + dt.timedelta(seconds=35)
        with patch(
            "data.caching.http_views.project_base.observed_at",
            return_value=observed_at,
        ) as source:
            assert not prepared_for(self.root, _NOW)
            source.side_effect = ValueError
            assert not prepared_for(self.root, _NOW)
            source.side_effect = None
            self.publish(_NOW)
            assert prepared_for(self.root, _NOW)
            manifest = json.loads(self.cache.current.read_bytes())["index"]
            assert manifest["sources"] == {
                "enwiki": observed_at.isoformat(),
                "zhwiki": observed_at.isoformat(),
            }
            source.side_effect = [
                observed_at,
                observed_at,
                observed_at,
                observed_at + _STEP,
            ]
            with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
                self.publish(_NOW + _STEP)
            assert (
                json.loads(self.cache.current.read_bytes())["index"]
                == manifest
            )

    def test_changed_dependencies_and_failures_preserve_selection(
        self,
    ) -> None:
        """Keep the last success through an unstable build."""
        self.inputs["directory"] = (5,)

        def replace(route: str) -> Document:
            assert self.cache.read(route, compressed=False) == Document(
                b"directory:1"
            )
            self.inputs["directory"] = (6,)
            return self.render(route)

        self.build.side_effect = replace
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.publish(_NOW + _STEP)
        self.build.side_effect = OSError
        with self.assertRaises(OSError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.publish(_NOW + _STEP)
        assert prepared_for(self.root, _NOW)
        assert self.cache.read("directory", compressed=False) == Document(
            b"directory:1"
        )
        assert len(list(self.cache.directory.glob("*.gz"))) == len(self.inputs)

    def test_corrupt_doc_recovers_and_rebuilds(self) -> None:
        """Verify compressed bytes and repair just the affected page."""
        self.inputs["directory"] = (6,)
        self.publish(_NOW + _STEP)
        files = json.loads(self.cache.current.read_bytes())["index"]
        digest = files["documents"]["directory"]["sha256"]
        (self.cache.directory / f"{digest}.gz").write_bytes(b"broken")
        assert self.cache.read("directory", compressed=False) == Document(
            b"directory:1"
        )
        self.build.reset_mock()
        self.publish(_NOW + _STEP * 2)
        self.build.assert_called_once_with("directory")
        assert self.cache.read("directory", compressed=False) == Document(
            b"directory:6"
        )
        self.cache.current.write_text("{")
        assert self.cache.read("news", compressed=False) == Document(b"news:2")

    def test_visibility_and_build_change_block_reuse(self) -> None:
        """Restrict the selected set before prewarming it again."""
        marker = self.root / "data/revisions/restricted-epoch"
        marker.parent.mkdir(parents=True)
        marker.write_text("changed")
        with self.assertRaises(RestrictedGenerationError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.cache.read("news", compressed=True)
        assert not prepared_for(self.root, _NOW)
        self.build.reset_mock()
        self.inputs["news"] = (3,)
        self.publish(_NOW + _STEP)
        assert self.build.call_count == len(self.inputs)
        assert not self.cache.previous.exists()
        with patch(
            "data.caching.http_views.project_revision", return_value="f" * 40
        ):
            assert (
                PreparedViews(self.root).read("news", compressed=True) is None
            )
            assert not prepared_for(self.root, _NOW + _STEP)

    def test_reject_writer_contention_and_stale_replacements(self) -> None:
        """A running or newer build owns the selection."""
        with (
            collection_lease(self.root, "http-views"),
            self.assertRaises(RuntimeError),  # ruff: ignore[pytest-unittest-raises-assertion]
        ):
            self.publish(_NOW + _STEP)
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.publish(_NOW - _STEP)
        assert prepared_for(self.root, _NOW)

    def test_same_cycle_visibility_refresh_is_specific_to_its_build(
        self,
    ) -> None:
        """Allow safe recovery without replacing a newer selection."""
        assert not needs_visibility_refresh(self.root, _NOW)
        revision_invalidations.notify(self.root)
        assert not needs_visibility_refresh(self.root, _NOW - _STEP)
        assert needs_visibility_refresh(self.root, _NOW)
        assert needs_visibility_refresh(self.root, _NOW + _STEP)
        with patch(
            "data.caching.http_views.project_revision", return_value="d" * 40
        ):
            assert not needs_visibility_refresh(self.root, _NOW)
        epoch = revision_queue.drain_pending(self.root)
        self.inputs["news"] = (4,)
        self.build.reset_mock()
        self.cache.publish(
            _NOW, self.inputs.copy, self.build, expected_epoch=epoch
        )
        assert self.build.call_count == len(self.inputs)
        assert prepared_for(self.root, _NOW)
        assert not needs_visibility_refresh(self.root, _NOW)
        assert not self.cache.previous.exists()
        assert self.cache.read("news", compressed=False) == Document(b"news:4")

    def test_visibility_change_before_and_during_recovery(self) -> None:
        """Refuse stale projection inputs and racing withdrawals."""
        previous = self.cache.current.read_bytes()
        old_epoch = revision_queue.drain_pending(self.root)
        revision_invalidations.notify(self.root)
        self.build.reset_mock()
        with self.assertRaises(RestrictedGenerationError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.cache.publish(
                _NOW, self.inputs.copy, self.build, expected_epoch=old_epoch
            )
        self.build.assert_not_called()
        epoch = revision_queue.drain_pending(self.root)

        def withdraw(route: str) -> Document:
            revision_invalidations.notify(self.root)
            return self.render(route)

        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.cache.publish(
                _NOW, self.inputs.copy, withdraw, expected_epoch=epoch
            )
        assert previous == self.cache.current.read_bytes()
        assert needs_visibility_refresh(self.root, _NOW)
        with self.assertRaises(RestrictedGenerationError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.cache.read("news", compressed=True)

    def test_dynamic_visibility_survives_switches_and_cold_start(self) -> None:
        """Check the last selected visibility across builds and keys."""
        epoch = self.cache.check_visibility()
        self.publish(_NOW + _STEP)
        revision_invalidations.notify(self.root)
        with patch(
            "data.caching.http_views.project_revision", return_value="d" * 40
        ):
            other = PreparedViews(self.root)
            with self.assertRaises(RestrictedGenerationError):  # ruff: ignore[pytest-unittest-raises-assertion]
                other.check_visibility()
            self.cache.current.write_text("{")
            with self.assertRaises(RestrictedGenerationError):  # ruff: ignore[pytest-unittest-raises-assertion]
                other.check_visibility()
            self.cache.previous.unlink()
            current = other.check_visibility()
            assert current != epoch
            assert current == revision_invalidations.restriction_identity(
                self.root
            )

    def test_install_race_keeps_restriction_in_effect(self) -> None:
        """Refuse success if a new marker lands during selection."""
        install = http_views._install  # ruff: ignore[private-member-access]

        def race(path: Path, index: dict) -> None:
            if path == self.cache.current:
                revision_invalidations.notify(self.root)
            install(path, index)

        with (
            patch.object(http_views, "_install", side_effect=race),
            self.assertRaises(RestrictedGenerationError),  # ruff: ignore[pytest-unittest-raises-assertion]
        ):
            self.publish(_NOW + _STEP)
        assert needs_visibility_refresh(self.root, _NOW + _STEP)
        assert not prepared_for(self.root, _NOW + _STEP)
        with self.assertRaises(RestrictedGenerationError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.cache.read("news", compressed=True)

    def test_pending_withdrawal_rejects_even_a_matching_marker(self) -> None:
        """Never publish an active or unprocessed source transaction."""
        old = {
            "namespace": 1,
            "status": "available",
            "revision_id": 5,
            "page_id": 3,
        }
        self.build.reset_mock()
        with revision_queue.capture(self.root, "enwiki") as record:
            assert record is not None
            record([(old, old | {"status": "hidden"})])
            epoch = revision_invalidations.restriction_identity(self.root)
            with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
                self.cache.publish(
                    _NOW, self.inputs.copy, self.build, expected_epoch=epoch
                )
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            self.publish(_NOW)
        self.build.assert_not_called()
        assert needs_visibility_refresh(self.root, _NOW)
        revision_queue.drain_pending(self.root)
        self.publish(_NOW)
        assert prepared_for(self.root, _NOW)
