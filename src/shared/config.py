"""Define publication schedules and dataset refresh policy."""

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from shared.assessment_profiles import assessment_profile_configuration

if TYPE_CHECKING:
    from collections.abc import Mapping

PAGEVIEWS_START_HOUR = 19
ARTICLE_REFRESH_MINUTES = 15
REFRESH_SECONDS = ARTICLE_REFRESH_MINUTES * 60
REFRESH_MINUTE = f"*/{ARTICLE_REFRESH_MINUTES}"
ARTICLE_HISTORY_HOURS = (11, 23)
HOMEPAGE_FORECAST_DAYS = 2


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    """Configure default pages and recurring UTC execution times.

    Attributes:
        pages: Destination titles keyed by report names.
        hour: Selected UTC cron hours, or every hour.
        minute: Cron minutes within each selected hour.
        prefixes: Allowed slash-delimited PexBot subscription roots.
        misfire_grace_time: Maximum accepted scheduler delay in seconds.
        cutoff: Dataset boundary or current-source freshness contract.
        idle: Wait for ordinary scheduled work before starting.
        retry_hourly: Daily work retries at hourly checks while behind.
    """

    pages: Mapping[str, str]
    hour: str = "*"
    minute: int | str = 0
    prefixes: tuple[str, ...] = ()
    misfire_grace_time: int | None = None
    cutoff: str = "Current source observations; publication is independent."
    idle: bool = False
    retry_hourly: bool = False


TASK_DEFINITIONS: dict[str, TaskDefinition] = {
    "dyks": TaskDefinition(
        pages={"report": "WikiProject:电子游戏/新条目推荐"},
        minute=REFRESH_MINUTE,
        idle=True,
    ),
    "new_pages": TaskDefinition(
        pages={"report": "WikiProject:电子游戏/新进条目/关键词筛选"},
        hour="*",
        minute=0,
        idle=True,
        retry_hourly=True,
        cutoff="Complete UTC dates through yesterday; resume missing dates.",
    ),
    "assessment_lists": TaskDefinition(
        pages={
            "Bplus": "WikiProject:电子游戏/认证条目/Bplus",
            "BPAN": "WikiProject:电子游戏/认证条目/BPAN",
            "A": "WikiProject:电子游戏/认证条目/A",
            "AL": "WikiProject:电子游戏/认证条目/AL",
            "ACC": "WikiProject:电子游戏/认证条目/ACC",
            "PPR": "WikiProject:电子游戏/认证条目/PPR",
        },
        hour="0",
        minute=0,
        misfire_grace_time=None,
        idle=True,
    ),
    "assessment_log": TaskDefinition(
        pages={"report": "WikiProject:电子游戏/评级/日志"},
        hour="0",
        minute=0,
        idle=True,
        cutoff="First complete assessment capture for the completed UTC day.",
    ),
    "pageviews": TaskDefinition(
        pages={"report": "WikiProject:电子游戏/热门条目"},
        minute=0,
        retry_hourly=True,
        idle=True,
        misfire_grace_time=3_500,
        cutoff="Completed UTC dates after 19:00 readiness; retry hourly :00.",
    ),
    "enwp_key_articles": TaskDefinition(
        pages={
            "important": (
                "WikiProject:电子游戏/数据库报告/英文维基百科重要条目"
            ),
            "quality": "WikiProject:电子游戏/数据库报告/英文维基百科优质条目",
        },
        hour="0",
        minute=0,
        cutoff="Reuse the completed-day assessment capture, including delays.",
        idle=True,
    ),
    "pexbot": TaskDefinition(
        pages={},
        hour="0",
        minute=0,
        prefixes=("WikiProject:电子游戏/数据库报告",),
        cutoff="Skip PexBot edits within 24 hours before delegation.",
        idle=True,
    ),
}


@dataclass(frozen=True, slots=True)
class CollectionDefinition:
    """Describe a dataset owner's trigger and source-time semantics.

    Attributes:
        hour: Selected UTC cron hours, or every hour.
        minute: Cron minutes within each selected UTC hour.
        interval: Seconds between due checks for an interval job.
        cutoff: Source boundary or freshness rule, separate from the
            actual time collection finishes.
        idle: Wait outside workers until ordinary work finishes.
        idle_priority: Lower values run first within the idle queue.
        blocks_reports: Reports require this collection to finish.
    """

    cutoff: str
    hour: str = "*"
    minute: int | str = 0
    interval: float | None = None
    idle: bool = False
    idle_priority: int = 0
    blocks_reports: bool = True


# Article/list grades verified against the project's category tree.
# Category membership remains independent evidence alongside PA.
ARTICLE_GRADE_CATEGORIES = {
    "典范级电子游戏条目": "FA",
    "特色列表级电子游戏条目": "FL",
    "甲级电子游戏条目": "A",
    "甲级列表级电子游戏条目": "AL",
    "优良级电子游戏条目": "GA",
    "乙上级电子游戏条目": "Bplus",
    "乙级电子游戏条目": "B",
    "乙级列表级电子游戏条目": "BL",
    "丙级电子游戏条目": "C",
    "丙级列表级电子游戏条目": "CL",
    "初级电子游戏条目": "Start",
    "列表级电子游戏条目": "List",
    "小作品级电子游戏条目": "Stub",
    "小列表级电子游戏条目": "SL",
    "未评级电子游戏条目": "Unassessed",
}

COLLECTION_DEFINITIONS: dict[str, CollectionDefinition] = {
    "project-data": CollectionDefinition(
        hour="0",
        cutoff="First complete project observation at the UTC day boundary.",
    ),
    "project-refresh": CollectionDefinition(
        minute=REFRESH_MINUTE,
        cutoff="Capture memberships and page revisions from each replica.",
    ),
    "newsletter-history": CollectionDefinition(
        minute=REFRESH_MINUTE,
        cutoff="Current evidence; revisions retain historical cutoffs.",
    ),
    "newsletter-daily": CollectionDefinition(
        hour="0",
        idle=True,
        cutoff=(
            "Refresh daily metadata and generate the completed-day "
            "newsletter from saved facts, independently of prior text."
        ),
    ),
    "website": CollectionDefinition(
        minute=REFRESH_MINUTE,
        blocks_reports=False,
        cutoff="Refresh due datasets independently after their last success.",
    ),
    "website-pageviews": CollectionDefinition(
        blocks_reports=False,
        cutoff="Retry the latest eligible homepage top list each UTC hour.",
    ),
    "website-badges": CollectionDefinition(
        minute=REFRESH_MINUTE,
        blocks_reports=False,
        cutoff="Join live project assessments to daily Wikidata badges.",
    ),
    "web-query": CollectionDefinition(
        minute=REFRESH_MINUTE,
        blocks_reports=False,
        cutoff="Refresh the Article List query index from the saved cohort.",
    ),
    "page-cache": CollectionDefinition(
        minute=REFRESH_MINUTE,
        blocks_reports=False,
        cutoff="Publish validated default pages from the saved datasets.",
    ),
    "quality-analysis": CollectionDefinition(
        minute=f"2-59/{ARTICLE_REFRESH_MINUTES}",
        idle=True,
        idle_priority=1,
        cutoff=(
            "Current quality membership and exact changed article revisions; "
            "retain precomputed Parquet summaries for saved-data web reads."
        ),
    ),
    "quality-authorship": CollectionDefinition(
        minute=f"2-59/{ARTICLE_REFRESH_MINUTES}",
        idle=True,
        idle_priority=1,
        cutoff=(
            "Article/list rating histories and exact attribution cutoffs; "
            "resume all-grade authorship after regular work finishes."
        ),
    ),
}


def idle_priority(name: str) -> int:
    """Order optional article statistics after regular idle reports.

    Args:
        name: Configured collection or report identifier.

    Returns:
        Collection priority, or the regular report priority of zero.
    """
    definition = COLLECTION_DEFINITIONS.get(name)
    return definition.idle_priority if definition is not None else 0


PROJECT_DATA_SCOPES: tuple[tuple[str, str], ...] = (
    ("zh", "电子游戏"),
    ("en", "Video games"),
)
PROJECT_TALK_PAGES = {
    "zhwiki": "WikiProject talk:电子游戏",
    "enwiki": "Wikipedia talk:WikiProject Video games",
}

PROJECT_DATA_TASKFORCE_FLAGS = {
    "电子游戏/宝可梦工作组": "pa_taskforce_pokemon",
    "电子游戏/我的世界": "pa_taskforce_minecraft",
    "电子游戏/史克威尔艾尼克斯工作组": "pa_taskforce_square_enix",
    "电子游戏/世嘉工作组": "pa_taskforce_sega",
    "电子游戏/任天堂工作组": "pa_taskforce_nintendo",
    "电子游戏/米哈游工作组": "pa_taskforce_mihoyo",
}
PROJECT_DATA_TASKFORCES: dict[tuple[str, str], tuple[str, ...]] = {
    ("zhwiki", "电子游戏"): tuple(PROJECT_DATA_TASKFORCE_FLAGS),
}

WEBSITE_REFRESH_INTERVALS: dict[str, float] = {
    "reviews": REFRESH_SECONDS,
    "project_alerts": REFRESH_SECONDS,
    "consistency": REFRESH_SECONDS,
    "recognized": REFRESH_SECONDS,
    "dyk": REFRESH_SECONDS,
    "pageviews": 86400,
    "news_history": REFRESH_SECONDS,
    "newsletter": 86400,
}


def routine_configuration() -> dict[str, object]:
    """Return the serializable destination and UTC schedule contract.

    Returns:
        Versioned metadata shared with the read-only website.
    """
    return {
        "schema": 1,
        "routines": {
            name: asdict(definition)
            for name, definition in TASK_DEFINITIONS.items()
        },
        "collections": {
            name: asdict(definition)
            for name, definition in COLLECTION_DEFINITIONS.items()
        },
        "website_refresh_intervals": dict(WEBSITE_REFRESH_INTERVALS),
        "assessment_profiles": assessment_profile_configuration(),
        "project_data_scopes": [
            {"language": language, "project": project}
            for language, project in PROJECT_DATA_SCOPES
        ],
        "project_data_taskforces": [
            {"wiki": wiki, "project": project, "taskforces": list(children)}
            for (wiki, project), children in PROJECT_DATA_TASKFORCES.items()
        ],
    }


def configuration_id() -> str:
    """Identify configuration changes for completion and page caches.

    Returns:
        Stable hexadecimal digest of all routine definitions.
    """
    return hashlib.sha256(
        json.dumps(routine_configuration(), sort_keys=True).encode(),
    ).hexdigest()
