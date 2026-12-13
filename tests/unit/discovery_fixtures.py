"""Build completed-day candidate captures for report fixtures."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from shared.project_base import DISCOVERY_SCHEMA

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterable


def discovery_rows(
    day: dt.date,
    pages: Iterable[tuple[int, int, str, bool]],
) -> pl.DataFrame:
    """Build event and current-page columns for supplied identities.

    Returns:
        Ordered Replica rows with a distinct revision for each page.
    """
    stamp = day.strftime("%Y%m%d000000")
    return pl.DataFrame(
        [
            (
                identifier,
                namespace,
                title.replace(" ", "_"),
                identifier * 10,
                0,
                stamp,
                0,
                stamp,
                stamp,
                None,
                int(converted),
            )
            for identifier, namespace, title, converted in pages
        ],
        schema=DISCOVERY_SCHEMA,
        orient="row",
    )
