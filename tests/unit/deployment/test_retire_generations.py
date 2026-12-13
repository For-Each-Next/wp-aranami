"""Exercise generation retirement inside temporary tool homes."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import importlib.util
import json
import os
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import Mock, patch

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "scripts/toolforge/retire_generations.py"
)


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "retire_generations", _SCRIPT
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _generation(home: Path, index: int, previous: str = "") -> Path:
    stage = home / f"app-staging-{index:032x}"
    backup = home / f"deployment-backups/source-{index:032x}"
    env = home / f"deployment-envs/source-{index:032x}"
    backup.mkdir(parents=True)
    env.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(
        "implementation = CPython\nversion_info = 3.15.0\n"
    )
    (env / "python").symlink_to(home / "data")
    files = {
        ".python-version": b"3.15.0",
        "pyproject.toml": b'[project]\nname="aranami"\nversion="1.0.0"\n',
        "uv.lock": b"version = 1",
        "src/shared/config.py": b"",
        "src/webservice/server.py": b"",
        "src/shared/other.py": b"retained",
    }
    for name, content in files.items():
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        (stage / name).write_bytes(content)
    manifest = json.dumps({
        "schema": 1,
        "version": "1.0.0",
        "files": {
            key: hashlib.sha256(content).hexdigest()
            for key, content in files.items()
        },
    }).encode()
    (stage / "deployment.json").write_bytes(manifest)
    receipt = backup / "setup-success.json"
    receipt.write_text(
        json.dumps({
            "schema": 1,
            "version": "1.0.0",
            "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "source": str(stage),
            "python": "3.15.0",
            "environment": str(env),
        })
    )
    os.utime(receipt, (index, index))
    if previous:
        (backup / "app.before").symlink_to(previous)
    return stage


class TestGenerationRetention(TestCase):
    """Keep active sources and durable tool state through cleanup."""

    def setUp(self) -> None:
        """Seed a portable NFS alias and four verified generations."""
        self.tool = _load()
        runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        (runtime / "mount").symlink_to(runtime)
        self.home = runtime / "mount/aranami"
        self.home.mkdir()
        (self.home / "data").mkdir()
        (self.home / "data/evidence").write_text("retained")
        self.sources = []
        previous = ""
        for number in range(4):
            stage = _generation(self.home, number, previous)
            previous = stage.name
            self.sources.append(stage)
        self.selected = previous
        (self.home / "app").symlink_to(previous)
        self.env = self.home / f"deployment-envs/source-{0:032x}"
        self.backup = self.home / f"deployment-backups/source-{0:032x}"
        self.clock = Mock(wraps=dt)
        self.clock.datetime.now.return_value = dt.datetime(
            2026, 12, 13, 12, tzinfo=dt.UTC
        )
        self.enterContext(patch.object(self.tool, "dt", self.clock))

    def test_plan_and_apply(self) -> None:
        """Reclaim only named source, environment and bytecode roots."""
        ast.parse(_SCRIPT.read_text(), feature_version=(3, 11))
        copies = [
            self.home
            / "cache/pycache"
            / root.relative_to("/")
            / self.sources[0].name
            for root in (self.home, self.home.resolve())
        ]
        for path in copies:
            path.mkdir(parents=True)
        reviewed = self.tool.plan(self.home, set())
        assert set(reviewed["retire"]) == {self.sources[0].name}
        assert all(path.is_dir() for path in self.sources)
        assert not (self.home / "deployment.lock").exists()
        self.tool.apply(self.home, set(), self.selected, reviewed["sha256"])
        assert not self.env.exists()
        assert not any(path.exists() for path in copies)
        assert not self.sources[0].exists()
        assert all(path.is_dir() for path in self.sources[1:])
        assert (self.backup / "setup-success.json").is_file()
        assert (self.home / "data/evidence").read_text() == "retained"
        assert not self.tool.plan(self.home, set())["retire"]

    def test_orphans_and_active_workers(self) -> None:
        """Accept matching orphan receipts and keep active workers."""
        active = {self.sources[0].name}
        assert not self.tool.plan(self.home, active)["retire"]
        shutil.rmtree(self.sources[0])
        reviewed = self.tool.plan(self.home, set())
        assert set(reviewed["retire"]) == active
        (self.backup / "setup-success.json").unlink()
        assert not self.tool.plan(self.home, set())["retire"]

    def test_environment_version_requires_exact_setup(self) -> None:
        """Accept uv precision variants with an exact setup receipt."""
        config = self.env / "pyvenv.cfg"
        for version in ("3.15.1", "3.14", "3.15.0", "3.15"):
            config.write_text(
                f"implementation = CPython\nversion_info = {version}\n"
            )
            retired = self.tool.plan(self.home, set())["retire"]
            assert bool(retired) == (version in {"3.15", "3.15.0"})
        receipt = self.backup / "setup-success.json"
        proof = json.loads(receipt.read_text())
        proof["python"] = "3.15"
        receipt.write_text(json.dumps(proof))
        os.utime(receipt, (0, 0))
        assert not self.tool.plan(self.home, set())["retire"]

    def test_partial_source_requires_matching_inventory(self) -> None:
        """Validate all surviving files before resuming retirement."""
        source = self.sources[0]
        (source / "uv.lock").unlink()
        (source / "src/webservice/server.py").unlink()
        assert not self.tool.plan(self.home, set())["retire"]
        shutil.rmtree(self.env)
        reviewed = self.tool.plan(self.home, set())
        assert set(reviewed["retire"]) == {source.name}
        assert set(reviewed["protected"]) == {
            stage.name for stage in self.sources[1:]
        }
        code = source / "src/shared/other.py"
        code.write_text("unexpected")
        assert not self.tool.plan(self.home, set())["retire"]
        code.write_text("retained")
        assert self.tool.plan(self.home, set())["retire"]
        (source / "src/extra.py").touch()
        assert not self.tool.plan(self.home, set())["retire"]
        (source / "src/extra.py").unlink()
        (source / "pyproject.toml").unlink()
        assert not self.tool.plan(self.home, set())["retire"]

    def test_partial_upload_validates_missing_paths(self) -> None:
        """Reject unsafe manifest entries for files already gone."""
        shutil.rmtree(self.env)
        shutil.rmtree(self.backup)
        current = (
            self.home
            / f"deployment-backups/source-{3:032x}/setup-success.json"
        )
        timestamp = time.time() + 60
        os.utime(current, (timestamp, timestamp))
        source = self.sources[0]
        (source / "uv.lock").unlink()
        (source / "src/webservice/server.py").unlink()
        assert self.tool.plan(self.home, set())["retire"]
        record = source / "deployment.json"
        manifest = json.loads(record.read_text())
        for path in ("src/../data", "src//bad", "/absolute", "src/./bad"):
            manifest["files"][path] = "0" * 64
            record.write_text(json.dumps(manifest))
            assert not self.tool.plan(self.home, set())["retire"]
            del manifest["files"][path]
        record.unlink()
        assert not self.tool.plan(self.home, set())["retire"]

    def test_source_only_upload(self) -> None:
        """Check unpromoted inventories and protect unexpected data."""
        shutil.rmtree(self.env)
        shutil.rmtree(self.backup)
        assert not self.tool.plan(self.home, set())["retire"]
        current = (
            self.home
            / f"deployment-backups/source-{3:032x}/setup-success.json"
        )
        timestamp = time.time() + 60
        os.utime(current, (timestamp, timestamp))
        assert self.tool.plan(self.home, set())["retire"]
        code = self.sources[0] / "src/shared/config.py"
        code.write_text("changed")
        assert not self.tool.plan(self.home, set())["retire"]
        code.write_text("")
        (self.sources[0] / "data").mkdir()
        (self.sources[0] / "data/facts").write_text("unexpected")
        assert not self.tool.plan(self.home, set())["retire"]

    def test_stale_plan_and_wrong_selector(self) -> None:
        """Require the reviewed digest and unchanged active selector."""
        digest = self.tool.plan(self.home, set())["sha256"]
        with self.assertRaises(ValueError):
            self.tool.apply(self.home, set(), self.sources[0].name, digest)
        (self.sources[0] / "tmp").symlink_to(self.home / "data")
        with self.assertRaises(ValueError):
            self.tool.apply(self.home, set(), self.selected, digest)
        assert all(path.is_dir() for path in self.sources)
        assert not (self.home / "deployment.lock").exists()

    def test_untrusted_aliases(self) -> None:
        """Reject selector tricks and hold redirected directories."""
        self.env.rename(self.home / "relocated")
        self.env.symlink_to(self.home / "data")
        assert not self.tool.plan(self.home, set())["retire"]
        with self.assertRaises(ValueError):
            self.tool.plan(self.home, {"../" + self.sources[0].name})
        (self.home / "app").unlink()
        (self.home / "app").symlink_to("./" + self.selected)
        with self.assertRaises(ValueError):
            self.tool.plan(self.home, set())

    def test_redirected_receipt(self) -> None:
        """Keep environments referenced by a protected setup record."""
        receipt = (
            self.home
            / f"deployment-backups/source-{1:032x}/setup-success.json"
        )
        proof = json.loads(receipt.read_text())
        proof["environment"] = str(self.env)
        receipt.write_text(json.dumps(proof))
        with self.assertRaises(ValueError):
            self.tool.plan(self.home, set())
        assert self.env.is_dir()

    def test_lock_and_midnight(self) -> None:
        """Keep preexisting locks and reserve the collection window."""
        digest = self.tool.plan(self.home, set())["sha256"]
        lock = self.home / "deployment.lock"
        lock.mkdir()
        with self.assertRaises(FileExistsError):
            self.tool.apply(self.home, set(), self.selected, digest)
        lock.rmdir()
        for hour, minute in ((23, 59), (0, 0), (0, 1)):
            self.clock.datetime.now.return_value = dt.datetime(
                2026, 12, 13, hour, minute, tzinfo=dt.UTC
            )
            with self.assertRaises(RuntimeError):
                self.tool.apply(self.home, set(), self.selected, digest)
        assert all(path.is_dir() for path in self.sources)
