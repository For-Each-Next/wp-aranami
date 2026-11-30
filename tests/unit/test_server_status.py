"""Verify maintenance allocation and legacy resource validation."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from data.runtime.resources import validate_runtime
from shared.support import resources

_LEGACY = {
    "python": "3.15.0",
    "system": "Linux",
    "machine": "x86_64",
    "memory_bytes": 0,
    "memory_limit_bytes": 4_294_967_296,
    "cpu_percent": None,
    "cpu_limit": 2,
}


class TestServerStatus(TestCase):
    """Retain legacy observations and the maintenance memory gate."""

    @staticmethod
    def test_container_memory_limit() -> None:
        """Preserve known allocations and distinguish unknown limits."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "memory.max"
            with patch.object(resources, "_MEMORY_LIMIT", path):
                assert resources.container_memory_limit() is None
                for content, expected in (
                    (b"4294967296\n", 4_294_967_296),
                    (b"0", 0),
                    (b"max\n", None),
                    (b"-1", None),
                    (b"9" * 20, None),
                    (b"\xff", None),
                ):
                    path.write_bytes(content)
                    assert resources.container_memory_limit() == expected

    @staticmethod
    def test_saved_resource_shapes() -> None:
        """Read legacy and current schema 1 heartbeat resources."""
        observation = {
            **_LEGACY,
            "os_release": "Debian GNU/Linux 13",
            "aranami_version": "2026.1130.0",
            "storage_used_bytes": 1024,
            "storage_total_bytes": 4096,
        }
        assert validate_runtime(observation) == observation
        assert validate_runtime(_LEGACY) == _LEGACY
        assert validate_runtime(None) is None

    def test_invalid_saved_measurements_are_rejected(self) -> None:
        """Reject invalid fields, strings, and resource values."""
        for field, value in (
            ("memory_bytes", -1),
            ("memory_bytes", 1.5),
            ("cpu_percent", True),
            ("cpu_percent", float("nan")),
            ("cpu_limit", float("inf")),
            ("python", "x" * 81),
            ("system", []),
            ("os_release", []),
            ("kernel", ""),
            ("python_compiler", "x" * 81),
            ("environment_variables", {"secret": "private"}),
        ):
            with (
                self.subTest(field=field, value=value),
                self.assertRaises(ValueError),
            ):
                validate_runtime({**_LEGACY, field: value})
