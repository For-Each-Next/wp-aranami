"""Read the container allocation used for maintenance admission."""

from pathlib import Path

_MEMORY_LIMIT = Path("/sys/fs/cgroup/memory.max")
_MAX_COUNTER_DIGITS = 19


def container_memory_limit() -> int | None:
    """Read the cgroup v2 memory limit.

    Returns:
        Allocated bytes, or none for an unknown or unlimited value.
    """
    try:
        with _MEMORY_LIMIT.open(encoding="ascii") as stream:
            value = stream.read(128).strip()
    except OSError, UnicodeError:
        return None

    if value.isdecimal() and len(value) <= _MAX_COUNTER_DIGITS:
        return int(value)
    return None
