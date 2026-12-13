"""Reuse the plotted density for unchanged article length histograms."""

from __future__ import annotations

import logging
from hashlib import sha256
from typing import TYPE_CHECKING

from shared.support.files import atomic_json, encode_json, read_json_object

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import TypeGuard

type Curve = list[dict[str, float]]
type Sampler = Callable[[list[int], list[int], float], Curve]

_LOGGER = logging.getLogger(__name__)
_MAX_BYTES = 1024 * 1024
_SCHEMA = 1


def _valid_curves(value: object) -> TypeGuard[dict[str, Curve]]:
    """Check coordinates before sharing samples between presets.

    Returns:
        Whether every saved curve has the expected point format.
    """
    return isinstance(value, dict) and all(
        isinstance(key, str)
        and isinstance(points, list)
        and all(
            isinstance(point, dict)
            and isinstance(point.get("position"), float)
            and isinstance(height := point.get("density"), float)
            and 0 <= height <= 1
            for point in points
        )
        for key, points in value.items()
    )


def _load(path: Path) -> dict[str, Curve]:
    """Check the whole cache before selecting a histogram.

    Returns:
        Verified curves or an empty mapping on a disposable miss.
    """
    try:
        record = read_json_object(path, _MAX_BYTES)
        checksum = record.pop("sha256", None)
        curves = record.get("curves")
        if (
            record.get("schema") == _SCHEMA
            and _valid_curves(curves)
            and checksum == sha256(encode_json(record)).hexdigest()
        ):
            return curves
    except OSError, ValueError, RecursionError:
        return {}
    return {}


class DensityCache:
    """Share sampled curves across the two Chinese article presets."""

    def __init__(self, runtime: Path) -> None:
        """Pin the preceding chart samples under the projection lock."""
        self._path = runtime / "cache/zhwiki-article-density.json"
        self._previous = _load(self._path)
        self._current: dict[str, Curve] = {}

    def sample(
        self,
        lengths: list[int],
        counts: list[int],
        mean: float,
        *,
        calculate: Sampler,
        algorithm: str,
    ) -> Curve:
        """Calculate one curve per distinct weighted histogram.

        Returns:
            Verified samples for the selected algorithm and inputs.
        """
        key = sha256(
            encode_json({
                "algorithm": algorithm,
                "lengths": lengths,
                "counts": counts,
                "mean": mean,
            })
        ).hexdigest()
        if key not in self._current:
            self._current[key] = (
                self._previous[key]
                if key in self._previous
                else calculate(lengths, counts, mean)
            )
        return self._current[key]

    def save(self) -> None:
        """Retain only the samples used in the accepted generation."""
        if self._previous == self._current:
            return
        record = {"schema": _SCHEMA, "curves": self._current}
        try:
            record["sha256"] = sha256(encode_json(record)).hexdigest()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self._path, record, max_bytes=_MAX_BYTES)
        except OSError, ValueError:
            _LOGGER.warning(
                "Could not retain the density cache.", exc_info=True
            )
