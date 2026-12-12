"""Prepare data for Article List presets after each update.

Runtime calls this background output step after metadata is committed.
HTTP handlers only read the resulting frontend JSON documents.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

from data.articles import quality_history, quality_pages
from data.articles.current_quality import (
    current_quality_identity,
    read_quality_presets,
)
from data.runtime.status import read_status
from shared.config import routine_configuration
from shared.deployment import project_version
from webservice import pages
from webservice.presentation import local_url

_LANGUAGES = {"en": "English", "zh-hans": "简体中文", "zh-hant": "繁體中文"}


def prepare_quality_pages(runtime: Path) -> None:
    """Prepare all default presets from one complete saved generation.

    Each file replaces its predecessor only after successful rendering.
    Source acquisition and calculations have already finished.
    """
    source = current_quality_identity(runtime)
    if source == (None,):
        return
    status = read_status(runtime)
    config = {
        "version": project_version(),
        "routines": routine_configuration(),
    }
    totals = {}
    for all_grades, data in read_quality_presets(runtime):
        coverage = data.get("analysis", {}).get("coverage") or {}
        if type(total := coverage.get("total")) is int:
            totals[all_grades] = total
        query = {} if all_grades else {"all_grades": "0"}
        for locale in _LANGUAGES:
            navigation = {
                "path": "/article-list/",
                "languages": [
                    {
                        "label": label,
                        "tag": {
                            "zh-hans": "zh-Hans",
                            "zh-hant": "zh-Hant",
                        }.get(language, language),
                        "url": local_url(
                            "/article-list/",
                            **query,
                            lang=language,
                        ),
                        "current": language == locale,
                    }
                    for language, label in _LANGUAGES.items()
                ],
            }
            cohort = "all" if all_grades else "0"
            client, resources = pages.prepare_quality_view(
                data,
                status,
                config,
                locale,
                navigation=navigation,
                resource_prefix=(
                    f"/article-list/resources/{locale}/{cohort}/current/"
                ),
            )
            if current_quality_identity(runtime) != source:
                return
            quality_pages.save(
                quality_pages.path_for(
                    runtime,
                    locale,
                    all_grades=all_grades,
                ),
                None,
                source,
                resources=resources,
                browser=client,
            )
    if (
        totals.keys() == {False, True}
        and current_quality_identity(runtime) == source
    ):
        quality_history.save_counts(
            runtime, total=totals[True], high_quality=totals[False]
        )
