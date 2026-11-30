"""Draw a Video Games WikiProject newsletter figure as a PNG.

These layouts follow the January 2026 figures by SuperGrey and
contributors on Chinese Wikipedia, under CC BY-SA 4.0 and the GFDL.

- Annual additions of good articles: https://zh.wikipedia.org/wiki/Special:PermaLink/90959434#製圖代碼
- Cumulative DYK recommendations: https://zh.wikipedia.org/wiki/Special:PermaLink/90959511#製圖代碼
- End-of-year assessment distribution: https://zh.wikipedia.org/wiki/Special:PermaLink/90940353#製圖代碼

Aranami refreshes the counts and extends the annual bar chart to other
grades. Each edition uses its regional Source Han Sans font.

The downloadable source retains the selected chart's data, drawing code,
upstream attribution, and font license.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from functools import cache, partial
from inspect import getsource
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from matplotlib import dates, font_manager, rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.text import Text
from matplotlib.ticker import MaxNLocator

if TYPE_CHECKING:
    from collections.abc import Callable

    from data.newsletter.figures import AnnualFigure


_FONT_FILES = {
    "zh-cn": "SourceHanSansSC-Regular.otf",
    "zh-tw": "SourceHanSansTC-Regular.otf",
    "zh-hk": "SourceHanSansHC-Regular.otf",
}
_LABEL_THRESHOLD = 5
_QUALITY_HISTORY_FIGURE = 1
_DYK_FIGURE = 2
_DISTRIBUTION_FIGURE = 3
_INLINE_LITERAL_LIMIT = 50
ORIGINAL_REVISIONS = {1: 90959434, 2: 90959511, 3: 90940353}
_LABELS = {
    "条目数": "條目數",
    "典范级": "典範級",
    "典范级 / 特色列表级": "典範級 / 特色列表級",
    "特色列表级": "特色列表級",
    "甲级": "甲級",
    "甲级 / 甲级列表级": "甲級 / 甲級列表級",
    "甲级列表级": "甲級列表級",
    "优良级": "優良級",
    "乙上级": "乙上級",
    "乙级": "乙級",
    "乙级列表级": "乙級列表級",
    "丙级": "丙級",
    "丙级列表级": "丙級列表級",
    "初级": "初級",
    "列表级": "列表級",
    "小作品级": "小作品級",
    "小列表级": "小列表級",
    "未评级": "未評級",
}


@dataclass(frozen=True, slots=True)
class QualityYear:
    """Keep one year's quality counts together.

    Attributes:
        year: Calendar year of the recognition cohort.
        fa: Combined featured article and featured list count.
        a: Combined A-class article and A-class list count.
        ga: Good article count.
        bplus: Bplus-class article count.
    """

    year: int
    fa: int | None
    a: int | None
    ga: int | None
    bplus: int | None


def _label(label: str, variant: str) -> str:
    """Look up authored labels for the chart.

    Returns:
        The selected simplified or traditional wording.
    """
    return label if variant == "zh-cn" else _LABELS[label]


def localized_title(chart: AnnualFigure, variant: str) -> str:
    """Return the same localized figure title used for the PNG."""
    if chart.number == _QUALITY_HISTORY_FIGURE:
        return (
            "各年新增、晋级高品质条目数量"
            if variant == "zh-cn"
            else "各年新增、晉級高品質條目數量"
        )
    if chart.number == _DYK_FIGURE:
        return (
            "首页“新条目推荐”数量"
            if variant == "zh-cn"
            else "首頁「新條目推薦」數量"
        )
    year = chart.title.split("年", 1)[0]
    return year + (
        "年年终条目品质概况" if variant == "zh-cn" else "年年終條目品質概況"
    )


def font_file(variant: str) -> Path:
    """Return the exact font path for a Chinese chart edition."""
    return Path(__file__).with_name(_FONT_FILES[variant])


@cache
def _font_family(path: Path) -> str:
    """Register the selected Source Han Sans font for this process.

    Returns:
        The font family name registered with Matplotlib.
    """
    font_manager.fontManager.addfont(path)
    return font_manager.FontProperties(fname=path).get_name()


def _pin_text_fonts(figure: Figure, path: Path) -> None:
    """Keep imported fonts from replacing the selected chart font."""
    for axes in figure.axes:
        axes.xaxis.get_ticklabels(which="both")
        axes.yaxis.get_ticklabels(which="both")
    for label in figure.findobj(Text):
        properties = label.get_fontproperties().copy()
        properties.set_file(path)
        label.set_fontproperties(properties)


def _quality_history(
    figure: Figure,
    labels: dict[str, str],
    quality_years: list[QualityYear],
    colors: dict[str, str],
) -> None:
    """Draw the annual quality cohorts with an integer stacked total."""
    axes = figure.subplots()
    axes.set_title(
        labels["title"],
        fontsize=16,
        fontweight="bold",
    )
    years = [row.year for row in quality_years]
    bottom = [0] * len(years)
    legend = []
    for grade, color in colors.items():
        values = [getattr(row, grade) for row in quality_years]
        counts = [count or 0 for count in values]
        bars = axes.bar(
            years,
            counts,
            bottom=bottom,
            color=color,
            label=labels[grade],
        )
        if not all(count == 0 for count in values):
            legend.append(bars)
        bottom = [
            base + count for base, count in zip(bottom, counts, strict=True)
        ]
    axes.set_ylim(0, max(1, max(bottom) * 1.08))
    axes.bar_label(
        axes.containers[-1],
        labels=[str(count) for count in bottom],
    )
    axes.set_xticks(years[::4])
    axes.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    axes.set_ylabel(labels["y_label"], fontsize=14)
    if legend:
        axes.legend(
            handles=legend,
            loc="upper center",
            bbox_to_anchor=(0.5, -0.10),
            ncols=len(legend),
            fontsize=11,
            frameon=False,
        )


def _dyk_history(
    figure: Figure,
    labels: dict[str, str],
    days: tuple[str, ...],
    counts: tuple[int | None, ...],
    color: str,
) -> None:
    """Draw cumulative recommendations at their observed dates."""
    axes = figure.subplots()
    observed = [dt.date.fromisoformat(day) for day in days]
    axes.plot(observed, counts, color=color)
    axes.fill_between(observed, counts, color=color, alpha=0.5)
    axes.xaxis.set_major_locator(dates.YearLocator(4))
    axes.xaxis.set_major_formatter(dates.DateFormatter("%Y"))
    axes.yaxis.set_major_locator(MaxNLocator(nbins=5))
    if observed[0] != observed[-1]:
        axes.set_xlim(observed[0], observed[-1])
    axes.set_ylim(bottom=0)
    axes.set_xlabel(labels["x_label"], fontsize=14)
    axes.set_ylabel(labels["y_label"], fontsize=14)
    axes.set_title(
        labels["title"],
        fontsize=16,
        fontweight="bold",
    )


def _percentages(counts: tuple[int, ...]) -> tuple[str, ...]:
    """Label slices whose exact share exceeds the threshold.

    Returns:
        Rounded percentages with blanks for slices below the threshold.
    """
    total = sum(counts)
    return tuple(
        f"{count / total:.1%}"
        if count * 100 > _LABEL_THRESHOLD * total
        else ""
        for count in counts
    )


def _quality_distribution(
    figure: Figure,
    labels: dict[str, str],
    slices: tuple[tuple[str, str, int], ...],
) -> None:
    """Draw the current distribution with exact counts in the legend."""
    counts = tuple(count for _, _, count in slices)
    percentages = _percentages(counts)
    axes = figure.subplots()
    axes.pie(
        counts,
        colors=[color for _, color, _ in slices],
        explode=[0.05 if label else 0 for label in percentages],
        labels=percentages,
        labeldistance=0.5,
        startangle=90,
        textprops={"ha": "center", "va": "center", "rotation_mode": "anchor"},
    )
    axes.legend(
        handles=[
            Line2D(
                [],
                [],
                marker="o",
                linestyle="",
                markersize=10,
                markerfacecolor=color,
                markeredgecolor="white",
                label=(f"{name}\N{FULLWIDTH COLON}{count}"),
            )
            for name, color, count in slices
        ],
        loc="upper left",
        bbox_to_anchor=(0.95, 0.8),
        frameon=False,
    )
    figure.text(
        0.705,
        0.76,
        labels["title"],
        fontsize=12,
        verticalalignment="top",
        weight="bold",
        backgroundcolor="white",
    )


def save_feature_png(chart: AnnualFigure, variant: str, path: Path) -> None:
    """Draw a localized figure and atomically replace its PNG.

    Args:
        chart: Prepared counts, labels, and coverage for one figure.
        variant: Chinese variant of its publication file.
        path: Destination in an existing directory.
    """
    draw, labels, inputs = _drawing(chart, variant)
    _save_png(
        partial(draw, labels=labels, **inputs),
        labels["title"],
        font_file(variant),
        path,
    )


def _save_png(
    draw: Callable[[Figure], None],
    title: str,
    path_to_font: Path,
    path: Path,
) -> None:
    """Draw one chart with the selected font and atomically save it."""
    family = _font_family(path_to_font)
    temporary = None
    try:
        with (
            rc_context({
                "font.family": [family],
                "text.usetex": False,
                "axes.formatter.use_mathtext": False,
            }),
            NamedTemporaryFile(dir=path.parent, delete=False) as stream,
        ):
            temporary = Path(stream.name)
            figure = Figure(
                figsize=(10, 5),
                facecolor="white",
                dpi=300,
            )
            draw(figure)
            _pin_text_fonts(figure, path_to_font)
            FigureCanvasAgg(figure)
            figure.savefig(
                stream,
                format="png",
                bbox_inches="tight",
                metadata={"Title": title, "FontFamily": family},
            )
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _drawing(
    chart: AnnualFigure,
    variant: str,
) -> tuple[Callable[..., None], dict[str, str], dict[str, object]]:
    """Resolve one layout and its localized text before drawing.

    Returns:
        The selected drawing function, labels and plotted inputs.
    """
    labels = {"title": localized_title(chart, variant)}
    if chart.number == _DYK_FIGURE:
        series = chart.series[0]
        labels.update(
            x_label="年分" if variant == "zh-tw" else "年份",
            y_label=_label("条目数", variant),
        )
        return (
            _dyk_history,
            labels,
            {
                "days": tuple(str(day) for day in chart.axis),
                "counts": series.counts,
                "color": series.color,
            },
        )
    if chart.number == _DISTRIBUTION_FIGURE:
        return (
            _quality_distribution,
            labels,
            {
                "slices": tuple(
                    (_label(row.label, variant), row.color, row.counts[0])
                    for row in chart.series
                ),
            },
        )
    labels["y_label"] = _label("条目数", variant)
    colors = {}
    for grade, row in zip(
        ("fa", "a", "ga", "bplus"),
        chart.series,
        strict=True,
    ):
        labels[grade] = _label(row.label, variant)
        colors[grade] = row.color
    quality_years = [
        QualityYear(int(year), fa, a, ga, bplus)
        for year, fa, a, ga, bplus in zip(
            chart.axis,
            *(row.counts for row in chart.series),
            strict=True,
        )
    ]
    return (
        _quality_history,
        labels,
        {"quality_years": quality_years, "colors": colors},
    )


def _source_literal(value: object) -> str:
    """Write a readable Python literal for localized labels and counts.

    Returns:
        Stable source with double-quoted strings and trailing commas
        for expanded collections.
    """
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        rows = "".join(
            f"    {_source_literal(key)}: {_source_literal(item)},\n"
            for key, item in value.items()
        )
        return "{\n" + rows + "}"
    if isinstance(value, list):
        rows = "".join(f"    {_source_literal(item)},\n" for item in value)
        return "[\n" + rows + "]"
    if isinstance(value, tuple):
        parts = tuple(_source_literal(item) for item in value)
        compact = ", ".join(parts) + ("," if len(parts) == 1 else "")
        if len(compact) <= _INLINE_LITERAL_LIMIT and "\n" not in compact:
            return f"({compact})"
        rows = "".join(
            "    " + part.replace("\n", "\n    ") + ",\n" for part in parts
        )
        return "(\n" + rows + ")"
    return repr(value)


def _source_imports(number: int) -> str:
    """List the imports used by the selected standalone layout.

    Returns:
        The standard, Matplotlib and type-only import blocks.
    """
    dyk = number == _DYK_FIGURE
    distribution = number == _DISTRIBUTION_FIGURE
    quality_history = number == _QUALITY_HISTORY_FIGURE
    return (
        "from __future__ import annotations\n\n"
        + ("import datetime as dt\n" if dyk else "")
        + "import os\n"
        + ("from dataclasses import dataclass\n" if quality_history else "")
        + "from functools import cache, partial\n"
        "from pathlib import Path\n"
        "from tempfile import NamedTemporaryFile\n"
        "from typing import TYPE_CHECKING\n\n"
        "from matplotlib import "
        + ("dates, " if dyk else "")
        + "font_manager, rc_context\n"
        "from matplotlib.backends.backend_agg import FigureCanvasAgg\n"
        "from matplotlib.figure import Figure\n"
        + ("from matplotlib.lines import Line2D\n" if distribution else "")
        + "from matplotlib.text import Text\n"
        + (
            ""
            if distribution
            else "from matplotlib.ticker import MaxNLocator\n"
        )
        + "\nif TYPE_CHECKING:\n"
        "    from collections.abc import Callable"
    )


def figure_source(chart: AnnualFigure, variant: str, filename: str) -> str:
    """Build a standalone script for one localized figure.

    Args:
        chart: Retained data for one chart.
        variant: Chinese edition of the image.
        filename: PNG basename to write beside the script.

    Returns:
        Python source for the selected drawing function and data.
    """
    draw, labels, inputs = _drawing(chart, variant)
    font = font_file(variant).name
    revision = ORIGINAL_REVISIONS[chart.number]
    attribution = f'''"""Draw a Video Games WikiProject newsletter figure.

Adapted from the original by SuperGrey and contributors.
The original and this adaptation use CC BY-SA 4.0 and the GFDL.
https://zh.wikipedia.org/wiki/Special:PermaLink/{revision}#製圖代碼

This figure uses Source Han Sans under the SIL Open Font License.
https://aranami.toolforge.org/newsletter/charts/{font}
https://aranami.toolforge.org/newsletter/charts/SourceHanSans.LICENSE
"""'''
    constants = {
        "FONT_FILE": font,
        "PNG_FILE": filename,
        "LABELS": labels,
        **{name.upper(): value for name, value in inputs.items()},
    }
    if chart.number == _DISTRIBUTION_FIGURE:
        constants["_LABEL_THRESHOLD"] = _LABEL_THRESHOLD
    declarations = "\n".join(
        f"{name}{': list[QualityYear]' if name == 'QUALITY_YEARS' else ''}"
        f" = {_source_literal(value)}"
        for name, value in constants.items()
    )
    if chart.number == _QUALITY_HISTORY_FIGURE:
        declarations = f"{getsource(QualityYear).rstrip()}\n\n\n{declarations}"
    functions = [_font_family, _pin_text_fonts, draw, _save_png]
    if chart.number == _DISTRIBUTION_FIGURE:
        functions.insert(2, _percentages)
    bodies = "\n\n\n".join(
        getsource(function).rstrip() for function in functions
    )
    arguments = "".join(f"        {name}={name.upper()},\n" for name in inputs)
    entry = f'''def main() -> None:
    """Write the PNG beside this script."""
    directory = Path(__file__).resolve().parent
    draw = partial(
        {draw.__name__},
        labels=LABELS,
{arguments}    )
    _save_png(
        draw,
        LABELS["title"],
        directory / FONT_FILE,
        directory / PNG_FILE,
    )


if __name__ == "__main__":
    main()
'''
    return (
        f"{attribution}\n\n{_source_imports(chart.number)}\n\n{declarations}"
        f"\n\n\n{bodies}\n\n\n{entry}"
    )
