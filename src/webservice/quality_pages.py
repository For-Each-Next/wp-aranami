"""Prepare data for Article List presets after each update.

Runtime calls this background output step after metadata is committed.
HTTP handlers only read the resulting frontend JSON documents.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

from data.articles import assessment_comparison, quality_history, quality_pages
from data.articles.current_quality import (
    current_quality_identity,
    read_quality_presets,
)
from data.revision_invalidations import restriction_identity
from data.runtime.status import read_status
from shared.deployment import project_revision, project_version
from webservice import pages
from webservice.presentation import local_url

_LANGUAGES = {"en": "English", "zh-hans": "简体中文", "zh-hant": "繁體中文"}


def _preset_source(runtime: Path, build: str) -> tuple:
    """Identify all inputs shared by the six Article List presets.

    Returns:
        The quality report, comparison and frontend build identities.
    """
    return (
        current_quality_identity(runtime),
        assessment_comparison.identity(runtime, wiki="zhwiki"),
        build,
    )


def _missing_presets(
    runtime: Path, source: tuple
) -> Iterator[tuple[tuple[str, bool], Path]]:
    """Validate all grade and language presets against their inputs.

    Yields:
        The path of each missing, stale or corrupt preset.
    """
    # Check in reverse render order so the first views stay cached.
    for locale in reversed(_LANGUAGES):
        for all_grades in (False, True):
            path = quality_pages.path_for(
                runtime, locale, all_grades=all_grades
            )
            if not quality_pages.matches(path, source):
                yield (locale, all_grades), path


def _saved_counts(runtime: Path, source: tuple[int, ...]) -> dict | None:
    """Check the dashboard projection before reusing it.

    Returns:
        Valid article counts, or none when rebuilding is necessary.
    """
    try:
        counts = quality_history.read_counts(runtime)
    except OSError, ValueError, RecursionError:
        return None
    return counts if counts and counts.get("source") == list(source) else None


def _navigation(locale: str, *, all_grades: bool) -> dict:
    """Generate equivalent language links for one grade scope.

    Returns:
        The active language and its localized alternate routes.
    """
    query = {} if all_grades else {"all_grades": "0"}
    return {
        "path": "/article-list/",
        "languages": [
            {
                "label": label,
                "tag": {"zh-hans": "zh-Hans", "zh-hant": "zh-Hant"}.get(
                    language, language
                ),
                "url": local_url("/article-list/", **query, lang=language),
                "current": language == locale,
            }
            for language, label in _LANGUAGES.items()
        ],
    }


def quality_pages_ready(runtime: Path) -> bool:
    """Check whether the saved Article List can be served unchanged.

    Returns:
        Whether all six presets match the same current inputs and
        restriction epoch throughout validation.
    """
    build = project_revision() or project_version()
    source = _preset_source(runtime, build)
    return (
        source[0] != (None,)
        and next(_missing_presets(runtime, source), None) is None
        and _preset_source(runtime, build) == source
    )


def prepare_quality_pages(runtime: Path) -> None:
    """Prepare all default presets from one complete saved generation.

    Each file replaces its predecessor only after successful rendering.
    Source acquisition and calculations have already finished.
    """
    version = project_version()
    build = project_revision() or version
    epoch = restriction_identity(runtime)

    source = _preset_source(runtime, build)
    if source[0] == (None,):
        return
    missing = dict(_missing_presets(runtime, source))
    counts = _saved_counts(runtime, source[0])
    if not missing and counts is not None:
        return
    status = read_status(runtime)
    totals = {}
    for all_grades, data in read_quality_presets(runtime):
        coverage = data.get("analysis", {}).get("coverage") or {}
        if type(total := coverage.get("total")) is int:
            totals[all_grades] = total
        for locale in _LANGUAGES:
            path = missing.get((locale, all_grades))
            if path is None:
                continue
            cohort = "all" if all_grades else "0"
            client, resources = pages.prepare_quality_view(
                data,
                status,
                {"version": version},
                locale,
                navigation=_navigation(locale, all_grades=all_grades),
                resource_prefix=(
                    f"/article-list/resources/{locale}/{cohort}/current/"
                ),
            )
            if _preset_source(runtime, build) != source:
                return
            quality_pages.save(
                path, client, source, resources=resources, expected_epoch=epoch
            )
    if (
        totals.keys() == {False, True}
        and (
            not counts
            or counts["total"] != totals[True]
            or counts["high_quality"] != totals[False]
        )
        and _preset_source(runtime, build) == source
    ):
        quality_history.save_counts(
            runtime,
            total=totals[True],
            high_quality=totals[False],
            source=source[0],
        )
