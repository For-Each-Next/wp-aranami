"""Identify project review and discussion sources in Replica queries."""

from __future__ import annotations

import datetime as dt

from shared.config import HOMEPAGE_FORECAST_DAYS, PROJECT_TALK_PAGES

DISCUSSION_TEXT_LIMIT = 4096
DISCUSSION_VARIANTS = (
    "zh",
    "zh-cn",
    "zh-tw",
    "zh-hk",
    "zh-mo",
    "zh-sg",
    "zh-my",
)
COMMUNITY_SOURCES = {
    "fac": "Wikipedia:典范条目评选/提名区",
    "flc": "Wikipedia:特色列表评选/提名区",
    "gan": "Wikipedia:優良條目評選/提名區",
    "pr": "Wikipedia:同行评审/提案区",
    "dykc": "Wikipedia:新条目推荐/候选",
}
TALK_TEMPLATES: dict[str, tuple[str, str]] = {
    "fac": ("FAC", "Featured article candidates"),
    "far": ("FAR", "Featured article review"),
    "flc": ("FLC", "Featured list candidates"),
    "flrc": ("FLR", "Featured list removal candidates"),
    "gan": ("GAN", "GA nominee"),
    "gar": ("GAR", "GA reassessment"),
}
PROJECT_CATEGORIES = {
    "acc": "Category:请求甲级评审的电子游戏条目",
    "bpan": "Category:请求乙上级评审的电子游戏条目",
    "ppr": "Category:请求专题同侪评审的电子游戏条目",
    "reassess": "Category:请求重新评级的电子游戏条目",
}

QUALITY_LISTS = {
    "fa": "WikiProject:电子游戏/典范内容",
    "acc": "WikiProject:电子游戏/甲级内容",
    "ga": "WikiProject:电子游戏/优良条目",
    "bpca": "WikiProject:电子游戏/乙上级条目",
}
CHALLENGE_TITLE = "WikiProject:电子游戏/里程碑/基础条目扩充挑战"
GOOD_REPORT = "Wikipedia:首頁/優良條目展示報告"
MERGE_REQUESTS = "Wikipedia:合并请求"
ITN_CANDIDATES = "Wikipedia:新闻动态候选"
COPYVIO_BOARD = "Wikipedia:頁面存廢討論/疑似侵權"
AI_BOARD = "Wikipedia:頁面存廢討論/人工智能推定移除"
PAGE_BACKLOG = "Wikipedia:頁面存廢討論/積壓討論"
FILE_BACKLOG = "Wikipedia:檔案存廢討論/積壓討論"
RECENT_LOG_DAYS = 8
FEATURED_SCHEDULE_DAYS = 28
LOG_PREFIX = "Wikipedia:頁面存廢討論/記錄/"
FILE_LOG_PREFIX = "Wikipedia:檔案存廢討論/記錄/"


def deletion_log_title(day: dt.date, *, files: bool = False) -> str:
    """Return the page or file deletion log title for a UTC date."""
    prefix = FILE_LOG_PREFIX if files else LOG_PREFIX
    return prefix + day.isoformat().replace("-", "/")


def source_titles(
    wiki: str, day: dt.date | None = None
) -> tuple[tuple[int, str], ...]:
    """Return the community sources as namespace IDs and database keys.

    Chinese WikiProject talk has its own namespace, as specified by
    https://noc.wikimedia.org/wiki.php?wiki=zhwiki.
    """
    central = PROJECT_TALK_PAGES[wiki].partition(":")[2].replace(" ", "_")
    if wiki == "enwiki":
        return ((5, central),)
    boards = [
        *COMMUNITY_SOURCES.values(),
        MERGE_REQUESTS,
        ITN_CANDIDATES,
        COPYVIO_BOARD,
        AI_BOARD,
        PAGE_BACKLOG,
        FILE_BACKLOG,
        GOOD_REPORT,
    ]
    if day is not None:
        boards.extend(
            deletion_log_title(day - dt.timedelta(days=offset), files=files)
            for offset in range(RECENT_LOG_DAYS)
            for files in (True, False)
        )
        for offset in range(FEATURED_SCHEDULE_DAYS + 1):
            date = day + dt.timedelta(days=offset)
            label = f"{date.month}月{date.day}日"
            boards.extend((
                f"Wikipedia:典范条目/{date.year}年{label}",
                f"Wikipedia:优良条目/{date.year}年{label}",
            ))
            if offset <= HOMEPAGE_FORECAST_DAYS:
                boards.append(f"Wikipedia:历史上的今天/{label}")
    return (
        (103, central),
        *(
            (102, title.partition(":")[2].replace(" ", "_"))
            for title in (*QUALITY_LISTS.values(), CHALLENGE_TITLE)
        ),
        (10, "Dyk"),
        (10, "Itn"),
        (10, "Itn/Ongoing"),
        (10, "Itn/Recentdeaths"),
        *((4, title.partition(":")[2].replace(" ", "_")) for title in boards),
    )
