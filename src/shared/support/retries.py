"""Interpret server retry deadlines for Wikimedia source reads."""

import datetime as dt
from email.utils import parsedate_to_datetime
from math import ceil

_BACKOFF = 5


def retry_delay(header: str | None, attempt: int) -> float:
    """Interpret either form of Retry-After with exponential backoff.

    Returns:
        Seconds to wait before another request.
    """
    delay = _BACKOFF * 2**attempt
    if not header:
        return delay
    try:
        if header.isascii() and header.isdecimal():
            return max(delay, int(header))
        deadline = parsedate_to_datetime(header)
        remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
    except TypeError, ValueError, OverflowError:
        return delay
    return max(delay, remaining)


class RetryLaterError(TimeoutError):
    """Carry the first eligible UTC second across worker runs."""

    def __init__(self, header: str | None) -> None:
        """Translate a Retry-After header into an absolute deadline."""
        until = dt.datetime.now(dt.UTC).timestamp() + retry_delay(header, 0)
        self.retry_at = ceil(until)
        super().__init__("The source requested a delay before retry.")
