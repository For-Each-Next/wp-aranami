"""Prepare additive matrix cells for offline quality-report selection.

Each grade, importance and year cell retains counts and a histogram.
Chart consumers combine those histograms before sampling the density.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
import polars as pl

from shared.support.files import encode_json

if TYPE_CHECKING:
    from data.caching.quality_density import DensityCache

KEY = ["grade", "importance", "year"]
_VIOLIN_POINTS = 100
_DEFAULT_VARIANTS = 2
_MIN_YEAR = 1900
LEGACY_FIRST_YEAR = 2009
_MAX_YEAR = 9999
_MAX_ARTICLES = 30_000
_HISTOGRAM = pl.List(pl.Struct({"value": pl.Int64, "count": pl.Int64}))
LENGTH_INTERVALS = {
    "central_68_low": 0.16,
    "central_68_high": 0.84,
    "central_95_low": 0.025,
    "central_95_high": 0.975,
}


def cells(articles: pl.DataFrame) -> pl.DataFrame:
    """Calculate complete additive statistics for arbitrary selections.

    Returns:
        Unique nullable-year cells with exact counts and histograms.
    """
    source = articles.rename({"creation_year": "year"})
    counts = source.group_by(KEY).agg(
        pl.len().cast(pl.Int64).alias("pages"),
        pl.col("prose_characters").count().cast(pl.Int64).alias("measured"),
    )
    samples = source.select(
        *KEY,
        pl.col("prose_characters").alias("value"),
    ).drop_nulls("value")
    histogram = (
        samples
        .group_by(*KEY, "value")
        .agg(pl.len().cast(pl.Int64).alias("count"))
        .sort(*KEY, "value")
        .group_by(KEY, maintain_order=True)
        .agg(pl.struct("value", "count").alias("histogram"))
    )
    counts = counts.join(
        histogram, on=KEY, how="left", nulls_equal=True, validate="1:1"
    ).with_columns(
        pl.col("histogram").fill_null(pl.lit([], dtype=_HISTOGRAM)),
    )
    return counts.sort(KEY)


def quartiles(  # ruff: ignore[too-many-arguments] - Independent selection bounds and sampling cache.
    saved: list[dict],
    grades: list[str],
    last_year: int,
    *,
    first_year: int = LEGACY_FIRST_YEAR,
    include_density: bool = False,
    include_intervals: bool = False,
    cache: DensityCache | None = None,
) -> list[dict]:
    """Derive cohort statistics from saved histograms.

    Args:
        saved: Cells containing counted lengths.
        grades: Assessment grades included in the cohort.
        last_year: Inclusive final year for dated observations.
        first_year: Inclusive first year for dated observations.
        include_density: Calculate the display density for each cohort.
        include_intervals: Calculate the central 68% and 95% ranges.
        cache: Share unchanged histograms during background preparation.

    Returns:
        P25, P50, P75, weighted mean and observed extrema for each grade
        and importance group, plus display density when requested.
        Missing histograms produce no percentile observations.
    """
    if not saved:
        return []
    samples = (
        pl
        .DataFrame(
            saved,
            schema={
                "grade": pl.String,
                "importance": pl.String,
                "year": pl.Int64,
                "histogram": _HISTOGRAM,
            },
        )
        .filter(
            pl.col("grade").is_in(grades)
            & (
                pl.col("year").is_null()
                | pl.col("year").is_between(first_year, last_year)
            ),
        )
        .explode("histogram")
        .unnest("histogram")
        .drop_nulls(["value", "count"])
        .filter(pl.col("count") > 0)
    )
    output = []
    intervals = (
        [
            _weighted_quantile(share).alias(name)
            for name, share in LENGTH_INTERVALS.items()
        ]
        if include_intervals
        else []
    )
    for dimension in ("grade", "importance"):
        histogram = (
            samples
            .group_by(dimension, "value")
            .agg(pl.col("count").sum())
            .sort(dimension, "value")
            .with_columns(
                pl.col("count").sum().over(dimension).alias("total"),
                pl.col("count").cum_sum().over(dimension).alias("end"),
            )
            .group_by(dimension)
            .agg(
                pl.col("value").min().alias("minimum"),
                pl.col("value").max().alias("maximum"),
                (
                    (pl.col("value").cast(pl.Float64) * pl.col("count")).sum()
                    / pl.col("count").sum()
                ).alias("mean"),
                _weighted_quantile(0.25).alias("p25"),
                _weighted_quantile(0.5).alias("p50"),
                _weighted_quantile(0.75).alias("p75"),
                *intervals,
                *(["value", "count"] if include_density else []),
            )
        )
        for row in histogram.to_dicts():
            if include_density:
                values, counts = row.pop("value"), row.pop("count")
                row["density"] = (
                    cache.sample(
                        values,
                        counts,
                        row["mean"],
                        calculate=_violin_density,
                        algorithm=f"scott-1:{_VIOLIN_POINTS}",
                    )
                    if cache is not None
                    else _violin_density(values, counts, row["mean"])
                )
            output.append({"group": dimension, **row})
    return output


def violin_groups(
    selected: list[dict],
    *,
    first_year: int,
    last_year: int,
    cache: DensityCache | None = None,
) -> dict:
    """Derive each cohort's density and marks from its histogram.

    Returns:
        The rendered violin inputs without per-cell samples.
    """
    summary = {"grade": {}, "importance": {}}
    for item in quartiles(
        selected,
        list({cell["grade"] for cell in selected}),
        last_year,
        first_year=first_year,
        include_density=True,
        cache=cache,
    ):
        dimension = item["group"]
        summary[dimension][item[dimension]] = {
            "minimum": item["minimum"],
            "maximum": item["maximum"],
            "mean": item["mean"],
            "quartiles": [item["p25"], item["p75"]],
            "quantiles": [None, None, item["p50"]],
            "density": [
                [point["position"], point["density"]]
                for point in item["density"]
            ],
        }
    return summary


def _violin_density(
    lengths: list[int],
    counts: list[int],
    mean: float,
) -> list[dict[str, float]]:
    """Sample Matplotlib's default KDE from counted observations.

    Use Scott's factor and sample variance as if each count had been
    expanded. Evaluate one position at a time to bound memory use.

    Returns:
        Peak-normalized density on 100 points from minimum to maximum,
        or an empty list when every observation is the same.
    """
    if lengths[0] == lengths[-1]:
        return []
    values = np.asarray(lengths, dtype=np.float64)
    frequencies = np.asarray(counts, dtype=np.float64)
    count = frequencies.sum()
    variance = (frequencies * np.square(values - mean)).sum() / (count - 1)
    bandwidth = np.sqrt(variance) * count**-0.2
    positions = np.linspace(values[0], values[-1], _VIOLIN_POINTS)
    density = np.array([
        (
            frequencies * np.exp(-0.5 * np.square((values - x) / bandwidth))
        ).sum()
        for x in positions
    ])
    return [
        {"position": float(x), "density": float(height)}
        for x, height in zip(positions, density / density.max(), strict=True)
    ]


def _weighted_quantile(share: float) -> pl.Expr:
    """Interpolate order statistics without expanding repeated values.

    Returns:
        A linear quantile expression for one grouped histogram.
    """
    position = (pl.col("total") - 1) * share
    lower = pl.col("value").filter(pl.col("end") > position.floor()).first()
    upper = pl.col("value").filter(pl.col("end") > position.ceil()).first()
    fraction = position.first() - position.first().floor()
    return lower + (upper - lower) * fraction


def validate(value: dict) -> None:
    """Reject an incomplete or oversized prepared selection document.

    Raises:
        ValueError: The saved catalog cannot be safely served.
    """
    if len(encode_json(value)) > 64 * 1024 * 1024:
        message = "Quality selection exceeds its size limit."
        raise ValueError(message)
    if not isinstance(value, dict) or value.keys() - {"first_year"} != {
        "articles",
        "authors",
        "cells",
        "defaults",
        "last_year",
    }:
        message = "Invalid quality selection fields."
        raise ValueError(message)
    if (
        len(value["defaults"]) != _DEFAULT_VARIANTS
        or not _MIN_YEAR
        <= value.get("first_year", LEGACY_FIRST_YEAR)
        <= value["last_year"]
        <= _MAX_YEAR
    ):
        message = "Invalid quality selection defaults."
        raise ValueError(message)
    ids = [row["page_id"] for row in value["articles"]]
    if len(ids) != len(set(ids)) or len(ids) > _MAX_ARTICLES:
        message = "Invalid quality selection page identities."
        raise ValueError(message)
    if sum(row["pages"] for row in value["cells"]) != len(ids):
        message = "Invalid quality selection coverage."
        raise ValueError(message)

    cell_keys = [
        (row["grade"], row["importance"], row["year"])
        for row in value["cells"]
    ]
    if len(cell_keys) != len(set(cell_keys)):
        message = "Quality selection cells must be unique."
        raise ValueError(message)
    _validate_cells(value["cells"])
    for preset in value["defaults"]:
        _validate_curves(preset.get("length_groups", {}))


def _validate_cells(saved: list[dict]) -> None:
    """Validate histogram counts and measured lengths.

    Raises:
        ValueError: Cell statistics are inconsistent or unsafe.
    """
    for cell in saved:
        if (
            not 0 <= cell["measured"] <= cell["pages"]
            or sum(item["count"] for item in cell["histogram"])
            != cell["measured"]
        ):
            message = "Invalid quality selection measurement counts."
            raise ValueError(message)
        if any(
            item["count"] <= 0 or item["value"] < 0
            for item in cell["histogram"]
        ):
            message = "Invalid article length histogram."
            raise ValueError(message)


def _validate_curves(groups: dict) -> None:
    """Reject nonfinite or out-of-bounds plotted values.

    Raises:
        ValueError: A curve is incomplete or invalid.
    """
    for dimension in groups.values():
        for summary in dimension.values():
            points = summary["density"]
            if len(points) not in {0, _VIOLIN_POINTS} or any(
                not math.isfinite(position)
                or not summary["minimum"] <= position <= summary["maximum"]
                or not 0 <= height <= 1
                for position, height in points
            ):
                message = "Invalid quality selection density values."
                raise ValueError(message)
