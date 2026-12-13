"""Parse ISO timestamps from external and saved records."""

import datetime as dt


def parse_aware_timestamp(value: object) -> dt.datetime | None:
    """Read an ISO timestamp and preserve its explicit UTC offset.

    Args:
        value: An ISO timestamp field from an external or saved record.

    Returns:
        An aware instant, or ``None`` for missing or invalid input.
    """
    if not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.utcoffset() is not None else None


def parse_utc_timestamp(value: object) -> dt.datetime | None:
    """Read a timestamp whose recorded offset is already zero.

    Args:
        value: An ISO timestamp field from a record that requires UTC.

    Returns:
        A UTC instant, or ``None`` for invalid or non-UTC input.
    """
    stamp = parse_aware_timestamp(value)
    if stamp is None or stamp.utcoffset() != dt.timedelta():
        return None
    return stamp
