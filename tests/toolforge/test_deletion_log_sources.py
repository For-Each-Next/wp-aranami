"""Verify discovery of the Chinese Wikipedia deletion log inputs."""

import datetime as dt
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from pywikibot.site import Namespace
from wiki_fixtures import offline_site

from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki import deletion_log_sources

_PAGE_BOARD = "Wikipedia:頁面存廢討論"
_FILE_BOARD = "Wikipedia:檔案存廢討論"
_NOW = dt.datetime(2026, 11, 30, 4, tzinfo=dt.timezone(dt.timedelta(hours=8)))


def _backlog(board: str, text: str) -> SourcePage:
    """Build a readable backlog page fixture.

    Returns:
        The backlog page and its supplied content.
    """
    title = f"{board}/積壓討論"
    revision = RevisionContent(
        1,
        title,
        2,
        _NOW.astimezone(dt.UTC),
        "0" * 40,
        text,
    )
    return SourcePage(
        title,
        Namespace.PROJECT,
        redirect=False,
        revision=revision,
    )


class TestDeletionLogSources(TestCase):
    """Combine current UTC dates with audited active source markers."""

    @staticmethod
    def test_recent_active_and_tagged_titles_are_canonical() -> None:
        """Keep older active cases and ignore unrelated dates."""
        site = offline_site()
        member_titles = pl.DataFrame({
            "page_title": [
                "頁面存廢討論/記錄/2026/08/06",
                "檔案存廢討論/記錄/2026/10/24",
                "檔案存廢討論/記錄/2026/11/30",
                "頁面存廢討論/記錄/2026/09/31",
                "頁面存廢討論/記錄/2026/9/01",
                "頁面存廢討論/記錄",
                "Twinkle/沙盒",
            ],
        })
        backlogs = [
            _backlog(
                _PAGE_BOARD,
                "{{#lst:Wikipedia:頁面存廢討論/記錄/2026/09/19|backlog}}\n"
                "{{#lst:Wikipedia:頁面存廢討論/記錄/2026/09/21|nothing}}\n"
                "<!--{{#lst:Wikipedia:頁面存廢討論/記錄/2026/09/23|backlog}}-->",
            ),
            _backlog(
                _FILE_BOARD,
                "{{#lst:Wikipedia:檔案存廢討論/記錄/2026/10/24|backlog}}\n"
                "{{#lst:Wikipedia:檔案存廢討論/記錄/2026/11/03|backlog}}\n"
                "[[Wikipedia:檔案存廢討論/記錄/2026/11/02]]",
            ),
        ]
        tagged = ((dt.date(2026, 7, 9), True), (dt.date(2026, 12, 2), False))
        with (
            patch.object(
                deletion_log_sources,
                "category_members",
                return_value=member_titles,
            ) as category,
            patch.object(
                deletion_log_sources,
                "read_current_pages",
                return_value=backlogs,
            ) as source,
        ):
            titles = deletion_log_sources.deletion_log_titles(
                site, _NOW, tagged
            )

        category.assert_called_once_with(
            site,
            "進行中的存廢討論",
            namespace=Namespace.PROJECT,
        )
        source.assert_called_once_with(
            site,
            (f"{_PAGE_BOARD}/積壓討論", f"{_FILE_BOARD}/積壓討論"),
        )
        expected = {
            f"{board}/記錄/2026/11/{day}"
            for board in (_PAGE_BOARD, _FILE_BOARD)
            for day in range(22, 30)
        }
        expected.update({
            f"{_PAGE_BOARD}/記錄/2026/08/06",
            f"{_PAGE_BOARD}/記錄/2026/09/19",
            f"{_FILE_BOARD}/記錄/2026/07/09",
            f"{_FILE_BOARD}/記錄/2026/10/24",
            f"{_FILE_BOARD}/記錄/2026/11/03",
        })
        assert titles == tuple(sorted(expected))
