"""Read verified template identities from a pinned project capture."""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

import polars as pl
from opencc import OpenCC
from pywikibot import Page
from pywikibot.exceptions import InvalidTitleError
from pywikibot.site import Namespace

from shared.sources.cycle import selected_base

if TYPE_CHECKING:
    from pywikibot.site import BaseSite

_MAX_TITLE = 1000
_MAX_ALIASES = 5000


def _template(site: BaseSite, title: str) -> Page:
    """Normalize a local template without resolving foreign prefixes.

    Returns:
        Normalized template on the existing local site.

    Raises:
        ValueError: The identity is external, non-template or invalid.
    """
    if (
        not isinstance(title, str)
        or not title.strip()
        or len(title) > _MAX_TITLE
    ):
        message = "Template aliases require a bounded template title."
        raise ValueError(message)
    prefix, separator, _ = title.strip().partition(":")
    if separator and site.namespaces.lookup_name(prefix) != Namespace.TEMPLATE:
        message = "Template aliases require a local template namespace."
        raise ValueError(message)
    try:
        page = Page(site, title, Namespace.TEMPLATE)
        page.title()
    except InvalidTitleError as error:
        message = "Template aliases require a valid local title."
        raise ValueError(message) from error
    if (
        page.site != site
        or page.namespace() != Namespace.TEMPLATE
        or page.section() is not None
    ):
        message = "Template aliases require a local template identity."
        raise ValueError(message)
    return page


@cache
def _converter(config: str) -> OpenCC:
    """Reuse a configured Chinese script converter.

    Returns:
        An inert local converter with no source requests.
    """
    return OpenCC(config)


def _variants(site: BaseSite, aliases: tuple[str, ...]) -> tuple[str, ...]:
    """Preserve canonical-first ordering and local script variants.

    Returns:
        Unique titles accepted by existing caller alias digests.
    """
    if site.lang != "zh":
        return aliases
    return tuple(
        dict.fromkeys(
            variant
            for title in aliases
            for variant in (
                title,
                _converter("t2s").convert(title),
                _converter("s2t").convert(title),
            )
        ),
    )


def _inventory(
    site: BaseSite, title: str, frame: pl.DataFrame
) -> pl.DataFrame:
    """Select one complete root and its aliases in page ID order.

    Returns:
        Aliases including canonical and requested template names.

    Raises:
        ValueError: Canonical identity or redirect coverage is invalid.
    """
    requested = _template(site, title).title(with_ns=False).replace(" ", "_")
    rows = frame.filter(pl.col("requested") == requested)
    if (
        not 0 < rows.height <= _MAX_ALIASES
        or rows.drop_nulls().height != rows.height
        or (rows["alias_id"] <= 0).any()
        or rows["alias_id"].n_unique() != rows.height
        or rows["alias"].n_unique() != rows.height
    ):
        message = f"Template inventory is missing or invalid: {requested}."
        raise ValueError(message)
    if (
        rows["canonical"].n_unique() != 1
        or rows["revision_id"].n_unique() != 1
        or rows["revision_id"][0] <= 0
        or requested not in rows["alias"]
        or rows["canonical"][0] not in rows["alias"]
    ):
        message = f"Template root is ambiguous or incomplete: {requested}."
        raise ValueError(message)
    return rows.sort("alias_id")


def canonical_revision(site: BaseSite, title: str) -> int | None:
    """Read the template revision underlying a parser dependency.

    Returns:
        The pinned canonical revision, or none outside a source pass.
    """
    base = selected_base(site.dbName())
    if base is None:
        return None
    return _inventory(site, title, base.aliases)["revision_id"][0]


def read_aliases(site: BaseSite, title: str) -> tuple[str, ...]:
    """Normalize aliases from the same Replica capture as membership.

    Returns:
        Canonical-first aliases including Chinese script variants.

    Raises:
        ValueError: The capture is unavailable or exceeds its limits.
    """
    base = selected_base(site.dbName())
    if base is None:
        message = "Template aliases require a pinned project observation."
        raise ValueError(message)
    rows = _inventory(site, title, base.aliases)
    names = dict.fromkeys((rows["canonical"][0], *rows["alias"]))
    namespace = site.namespace(Namespace.TEMPLATE)
    aliases = _variants(
        site,
        tuple(
            _template(site, f"{namespace}:{name}").title() for name in names
        ),
    )
    if len(aliases) > _MAX_ALIASES:
        message = f"Template aliases exceed their bound: {title}."
        raise ValueError(message)
    return aliases
