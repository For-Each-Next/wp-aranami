"""Build both Article List indexes from the same selected quarter."""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data import project_base
from data.articles import project_links, query_index
from runtime.observability.collection_status import collection_run
from shared.article_query import PROJECTS
from shared.toolforge.jobs import WEB_QUERY
from tasks.articles.article_query import partitions

if TYPE_CHECKING:
    import datetime as dt


_LOG = logging.getLogger(__name__)


def run(cycle: dt.datetime) -> None:
    """Publish the selected quarter only after both scopes are ready.

    Raises:
        LookupError: A required base capture has not been published.
    """
    runtime = Path.cwd()
    with collection_run(WEB_QUERY, trigger="scheduled"):
        bases = {}
        links = {}
        for site in PROJECTS:
            wiki = f"{site}wiki"
            base = project_base.read(wiki, cycle=cycle, runtime=runtime)
            if base is None:
                message = f"Missing project capture for {wiki}."
                raise LookupError(message)
            bases[site] = base
            column = "zh_title" if site == "en" else "english_title"
            try:
                links[site] = project_links.counterparts(
                    runtime,
                    wiki,
                    observed_at=base.observed_at,
                    include_redirects=True,
                ).select("page_id", pl.col(column).alias("title"))
            except FileNotFoundError:
                _LOG.warning(
                    "No matching sitelinks for %s. Using common item IDs.",
                    wiki,
                )
                links[site] = pl.DataFrame(
                    schema={"page_id": pl.Int64, "title": pl.String}
                )
        query_index.publish(
            runtime,
            bases["zh"].observed_at,
            partial(partitions, bases, links),
            english_observed_at=bases["en"].observed_at,
        )
