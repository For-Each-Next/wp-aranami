"""Retain newsletter PNGs, Python sources, and wikitext file pages."""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
from contextlib import suppress
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from data.newsletter.archive import DEFAULT_PATH, NewsletterDraftArchive
from data.newsletter.figures import (
    CHART_VARIANTS,
    FIRST_PNG_ISSUE,
    annual_figures,
    figure_filename,
)
from data.newsletter.historical import with_canonical_dyk_series
from data.newsletter.observations import OBSERVATIONS_PATH
from data.newsletter.schema import read_newsletter_data
from shared.newsletter import Issue
from shared.support.files import atomic_writer, encode_json, file_sha256
lazy from webservice.newsletter_png import (
    ORIGINAL_REVISIONS,
    figure_source,
    font_file,
    localized_title,
    save_feature_png,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from data.newsletter.figures import AnnualFigure

CHART_DIRECTORY = Path("data/webservice/newsletter-charts")
CHART_ROUTE = "/newsletter/charts/"
SOURCE_HAN_FONT_FILES = tuple(
    f"SourceHanSans{region}-Regular.otf" for region in ("SC", "TC", "HC")
)
FONT_ASSETS = {
    **dict.fromkeys(SOURCE_HAN_FONT_FILES, "font/otf"),
    "SourceHanSans.LICENSE": "text/plain; charset=utf-8",
    "newsletter-font.otf": "font/otf",
    "newsletter-font.LICENSE": "text/plain; charset=utf-8",
}
CHART_GENERATION = re.compile(r"[0-9a-f]{16}", re.ASCII)
CHART_BASENAME = re.compile(
    r"WPVG_Newsletter_\d{4}01_Feature_Graph_[1-3]_\(zh-(?:cn|hk|tw)\)"
    r"(?:_\d{8})?\.(?:png|py|wikitext)",
    re.ASCII,
)
CHART_NAME = re.compile(
    r"Aranami-(?:newsletter-\d{4}01-[1-3]-zh-(?:cn|hk|tw)-[0-9a-f]{16}\.(?:png|py)"
    r"|quality-\d{4}-zh-(?:hans|tw|hk)-[0-9a-f]{16}\.svg)",
    re.ASCII,
)
_LOG = logging.getLogger(__name__)


def _chart_generation(issue: Issue, chart: AnnualFigure, variant: str) -> str:
    """Identify a chart by its facts, rendering code and font bytes.

    Returns:
        The digest directory shared by this figure's files.
    """
    return sha256(
        encode_json([
            issue.value,
            variant,
            chart,
            _renderer_digest(),
            _font_digest(variant),
        ]),
    ).hexdigest()[:16]


@cache
def _font_digest(variant: str) -> str:
    """Read the font identity once per immutable source generation.

    Returns:
        The SHA-256 digest of the selected chart font.
    """
    return file_sha256(font_file(variant))


@cache
def _renderer_digest() -> str:
    """Identify both the drawing code and the emitted file-page text.

    Returns:
        The SHA-256 identity of the renderer and source generator.
    """
    script = Path(__file__)
    return sha256(
        encode_json([
            file_sha256(script),
            file_sha256(script.with_name("newsletter_png.py")),
        ]),
    ).hexdigest()


def _download_filename(issue: Issue, chart: AnnualFigure, variant: str) -> str:
    """Name a plot for download.

    Returns:
        The underscored basename with a date suffix for a preview.
    """
    base = (
        figure_filename(issue.year, chart.number, variant)
        .removesuffix(".png")
        .replace(" ", "_")
    )
    date = chart.data_through
    suffix = f"_{date.replace('-', '')}" if date else ""
    return f"{base}{suffix}.png"


def _file_page(
    issue: Issue,
    chart: AnnualFigure,
    variant: str,
    drawing: str,
) -> str:
    """Prepare the Chinese Wikipedia file description and drawing code.

    Returns:
        File-page wikitext with attribution and alternate editions.
    """
    simplified = variant == "zh-cn"
    code = "制图代码" if simplified else "製圖代碼"
    license_heading = "授权协议" if simplified else "授權協議"
    description = (
        f"电子游戏专题简讯{issue.year}年1月刊专题报道插图"
        if simplified
        else f"電子遊戲專題簡訊{issue.year}年1月刊專題報導插圖"
    )
    revision = ORIGINAL_REVISIONS[chart.number]
    original = "改编自原图" if simplified else "改編自原圖"
    author = "[[User:SuperGrey|SuperGrey]], et al."
    title = localized_title(chart, variant)
    alternatives = "\n".join(
        "File:" + figure_filename(issue.year, chart.number, language)
        for language in CHART_VARIANTS
        if language != variant
    )
    return "\n".join((
        "{{Esoteric file}}",
        "",
        "== 摘要 ==",
        "",
        "{{Information",
        f"|Description={description}\N{EM DASH}\N{EM DASH}{title}",
        (
            f"|Source=[[Special:PermaLink/{revision}#製圖代碼|{original}]]、"
            f"[[#{code}]]"
        ),
        "|Date={{subst:CURRENTYEAR}}-{{subst:CURRENTMONTH}}-{{subst:CURRENTDAY2}}",
        f"|Author={author}",
        "|other_versions=",
        "<gallery>",
        alternatives,
        "</gallery>",
        "}}",
        "",
        f"== {license_heading} ==",
        "",
        "{{self|GFDL|cc-by-sa-4.0|migration=redundant",
        "|author=" + author + "}}",
        "",
        f"== {code} ==",
        "",
        "{{hidden begin|title=Python"
        + ("源代码" if simplified else "原始碼")
        + "}}",
        '<syntaxhighlight lang="python" line>',
        drawing.rstrip(),
        "</syntaxhighlight>",
        "{{hidden end}}",
        "",
        "[[Category:電子遊戲專題簡訊檔案]]",
        "",
    ))


def _uses_pngs(issue: Issue) -> bool:
    """Identify annual drafts since the published January 2026 issue.

    Returns:
        Whether the issue is eligible for locally rendered PNGs.
    """
    return issue.month == 1 and issue.year >= FIRST_PNG_ISSUE


def _prepare_chart(
    directory: Path,
    issue: Issue,
    chart: AnnualFigure,
    variant: str,
) -> None:
    """Save missing chart artifacts in their digest directory.

    Raises:
        ValueError: The digest directory is a symlink.
    """
    generation = directory / _chart_generation(issue, chart, variant)
    if generation.is_symlink():
        message = "Chart generation must be a regular path."
        raise ValueError(message)
    generation.mkdir(parents=True, exist_ok=True)
    path = generation / _download_filename(issue, chart, variant)
    source = path.with_suffix(".py")
    file_page = path.with_suffix(".wikitext")
    write_image = not path.is_symlink() and not path.is_file()
    write_source = not source.is_symlink() and not source.is_file()
    write_page = not file_page.is_symlink() and not file_page.is_file()
    if not (write_image or write_source or write_page):
        return
    if write_image:
        save_feature_png(chart, variant, path)
    if write_source or write_page:
        drawing = figure_source(chart, variant, path.name)
        if write_source:
            with atomic_writer(source) as stream:
                stream.write(drawing.encode())
        if write_page:
            wikitext = _file_page(issue, chart, variant, drawing)
            with atomic_writer(file_page) as stream:
                stream.write(wikitext.encode())
    # Cached newsletter pages watch the chart directory's timestamp.
    os.utime(directory)


def prepare_newsletter_charts(runtime: Path, data: Mapping) -> None:
    """Prepare figure downloads from saved annual facts."""
    directory = runtime / CHART_DIRECTORY
    if directory.is_symlink() or directory.parent.is_symlink():
        _LOG.warning("Annual chart directory must be a regular path.")
        return
    for value, facts in data.get("issues", {}).items():
        issue = Issue.parse(value)
        review = facts.get("year_review")
        if not _uses_pngs(issue) or not review:
            continue
        year = issue.year - 1
        try:
            review = with_canonical_dyk_series(runtime, review, year)
        except OSError, ValueError:
            _LOG.exception("Could not read DYK figure data for %s.", value)
        for chart in annual_figures(review, year).values():
            for variant in CHART_VARIANTS:
                try:
                    _prepare_chart(directory, issue, chart, variant)
                except OSError, ValueError:
                    _LOG.exception(
                        "Could not save annual newsletter chart %s.",
                        _download_filename(issue, chart, variant),
                    )


def available_charts(
    runtime: Path,
    issue: Issue,
    review: Mapping,
) -> list[dict]:
    """List saved figure files for the WikiProject.

    Returns:
        Immutable asset URLs, captions and dated preview filenames.
    """
    directory = runtime / CHART_DIRECTORY
    if (
        not _uses_pngs(issue)
        or directory.is_symlink()
        or directory.parent.is_symlink()
        or not directory.is_dir()
    ):
        return []
    charts = []
    for chart in annual_figures(review, issue.year - 1).values():
        for variant, label in CHART_VARIANTS.items():
            try:
                digest = _chart_generation(issue, chart, variant)
            except OSError:
                continue
            generation = directory / digest
            if generation.is_symlink():
                continue
            name = _download_filename(issue, chart, variant)
            path = generation / name
            if path.is_file() and not path.is_symlink():
                source = path.with_suffix(".py")
                file_page = path.with_suffix(".wikitext")
                route = f"{CHART_ROUTE}{digest}/"
                language, region = variant.split("-")
                caption = f"Chart {chart.number} ({language}-{region.upper()})"
                charts.append({
                    "url": route + name,
                    "language": variant,
                    "label": label,
                    "caption": caption,
                    "title": localized_title(chart, variant),
                    "source_url": route + source.name
                    if source.is_file() and not source.is_symlink()
                    else None,
                    "file_page_url": route + file_page.name
                    if file_page.is_file() and not file_page.is_symlink()
                    else None,
                    "filename": name,
                    "data_through": chart.data_through,
                })
    return charts


def backfill_saved_charts(runtime: Path) -> None:
    """Prepare assets from current and dated annual facts."""
    retained = read_newsletter_data(runtime / OBSERVATIONS_PATH) or {}
    prepare_newsletter_charts(runtime, retained)
    archive = NewsletterDraftArchive(runtime / DEFAULT_PATH)
    issues = {Issue.parse(value) for value in retained.get("issues", {})}
    issues.add(Issue(dt.datetime.now(dt.UTC).year, 1))
    issues.add(Issue(dt.datetime.now(dt.UTC).year + 1, 1))
    for issue in sorted(issues, key=lambda item: item.value):
        if not _uses_pngs(issue):
            continue
        for date in archive.feature_dates(issue):
            with suppress(FileNotFoundError):
                record = archive.read_feature(
                    issue,
                    dt.date.fromisoformat(date),
                )
                if record is not None:
                    prepare_newsletter_charts(
                        runtime,
                        {"issues": {issue.value: record}},
                    )


if __name__ == "__main__":
    backfill_saved_charts(Path.cwd())
