"""Shared attribution token facts and Wikimedia editor-name lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

from shared.sources.quarry.users import user_names
from shared.sources.revisions import has_revision_cache

if TYPE_CHECKING:
    from pywikibot.site import BaseSite

_MAX_NAME = 1000
_TOKEN_SCHEMA = {"editor": pl.String, "origin": pl.Int64, "text": pl.String}
TOKEN_ID_SCHEMA = {**_TOKEN_SCHEMA, "token_id": pl.String}


@dataclass(frozen=True, slots=True)
class RevisionSource:
    """Retain an exact historical source and its actual parent identity.

    Attributes:
        revision_id: Revision whose original wikitext was read.
        parent_revision: Actual parent, or zero for page creation.
        text: Exact original source without rendering or conversion.
    """

    revision_id: int
    parent_revision: int
    text: str


def usernames(site: BaseSite, identifiers: list[str]) -> dict[str, str]:
    """Resolve registered IDs and preserve anonymous identities.

    Args:
        site: Wikipedia edition that owns the editor identifiers.
        identifiers: WikiWho editor identifiers.

    Returns:
        Safe names for the public users that could be resolved.
    """
    result = {
        value: value[2:] for value in identifiers if value.startswith("0|")
    }
    registered = [value for value in identifiers if value.isdecimal()]
    if has_revision_cache():
        result.update(user_names(site, [int(value) for value in registered]))
        registered = []
    for offset in range(0, len(registered), 50):
        response = site.simple_request(
            action="query",
            list="users",
            ususerids="|".join(registered[offset : offset + 50]),
        ).submit()
        for user in response.get("query", {}).get("users", []):
            if "missing" not in user and "invalid" not in user:
                result[str(user.get("userid"))] = user.get("name")
    return {
        key: name
        for key, name in result.items()
        if isinstance(name, str)
        and 0 < len(name.encode()) <= _MAX_NAME
        and name.strip()
        and not re.search(r"[\[\]{}|<>\x00-\x1f\x7f]", name)
    }
