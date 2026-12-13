"""Retain English Video games recognition events from exact talks."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from time import monotonic
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from pywikibot.exceptions import Error
from pywikibot.site import Namespace
from sqlalchemy.exc import SQLAlchemyError

from data.articles import history_store
from data.articles.quality_history import ENGLISH_GRADES, prepare_directory
from data.articles.storage import ENGLISH_HISTORY_PATH
from data.caching.quality_dates import former_quality_candidates
from data.paths import flat_path
from shared.config import ARTICLE_REFRESH_MINUTES
from shared.sources.assessment_history import HistoryBudget
from shared.sources.quarry.projects import category_observations
from shared.sources.revisions import read_revision_contents
from shared.sources.wiki import template_aliases
from shared.support.dates import parse_complete_date
from shared.support.templates import (
    active_templates,
    normalize_oldid,
    normalize_param_name,
    template_get_param,
    template_page,
)
from tasks.enwiki.quality_dates import PROFILE, QUALITY_TARGETS
from tasks.quality_milestones import normalize_action_name, normalize_result

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from mwparserfromhell.nodes import Template
    from pywikibot import Page
    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)
_BATCH_SIZE = 32
_BUDGET_SECONDS = 14
_MAX_TEXT_BYTES = 2 * 1024 * 1024
_MAX_REVISION_ID = (1 << 63) - 1
_FIRST_DAY = dt.date(2001, 1, 1)
_NUMBERED_ACTION = re.compile(r"action[1-9][0-9]{0,2}")
_TEMPLATES = {
    "history": "Template:Article history",
    "ga": "Template:GA",
    "delistedga": "Template:DelistedGA",
}
_FORMER_CATEGORIES = (
    "Wikipedia former featured articles",
    "Wikipedia former featured lists",
    "Delisted good articles",
)
# The historical RBP review was a bulk featured article candidacy.
_PROMOTIONS = {
    action: (grade, PROFILE.success_results[action])
    for grade, target in QUALITY_TARGETS.items()
    for action in target.action_names
} | {"RBP": ("FA", {"kept", "keep", "pass", "passed"})}
_DEMOTED = {
    "demoted",
    "fail",
    "failed",
    "remove",
    "removed",
    "merged",
    "merge",
}
_WITHDRAWALS = {
    "FAR": ("FA", _DEMOTED),
    "FLR": ("FL", _DEMOTED),
    "GAR": ("GA", {"delisted", "fail", "failed"}),
}
_STATUS_ACTIONS = {"ga": "added", "delistedga": "removed"}


def _outcome(action: str, result: str) -> tuple[str, str] | None:
    """Resolve explicit action outcomes using the English vocabulary.

    Returns:
        Grade and operation for a documented change of recognition.
    """
    for kind, outcomes in (("added", _PROMOTIONS), ("removed", _WITHDRAWALS)):
        if action in outcomes:
            grade, values = outcomes[action]
            if result in values:
                return grade, kind
    return None


def _event(
    template: Template,
    parameter: str,
    outcome: tuple[str, str],
    cutoff: dt.date,
) -> dict:
    """Project an outcome with nullable date and revision evidence.

    Returns:
        Fields matching the durable Article history event schema.
    """
    grade, action = outcome
    if parameter.startswith("action"):
        date_field, oldid_field = f"{parameter}date", f"{parameter}oldid"
    else:
        date_field = "1" if template.has("1") else "date"
        oldid_field = "oldid"
    day = parse_complete_date(template_get_param(template, date_field))
    raw_oldid = template_get_param(template, oldid_field)
    oldid = (
        int(normalize_oldid(raw_oldid) or "0")
        if raw_oldid and len(raw_oldid) <= len(str(_MAX_REVISION_ID))
        else 0
    )
    return {
        "kind": "quality",
        "date": day if day and _FIRST_DAY <= day <= cutoff else None,
        "grade": grade,
        "action": action,
        "parameter": parameter,
        "oldid": oldid if 0 < oldid <= _MAX_REVISION_ID else None,
    }


def _history_events(template: Template, cutoff: dt.date) -> Iterator[dict]:
    """Read numbered outcomes for past and current award holders.

    Yields:
        Explicit recognitions or withdrawals in source parameter order.
    """
    actions = dict.fromkeys(
        normalize_param_name(p.name) for p in template.params
    )
    for parameter in actions:
        if not _NUMBERED_ACTION.fullmatch(parameter):
            continue
        action = normalize_action_name(
            template_get_param(template, parameter) or "", PROFILE
        )
        result = normalize_result(
            template_get_param(template, f"{parameter}result") or ""
        )
        if outcome := _outcome(action, result):
            yield _event(template, parameter, outcome, cutoff)


def _extract_events(
    text: str, site: BaseSite, templates: dict[Page, str], cutoff: dt.date
) -> list[dict]:
    """Read active lead templates with fallback standalone GA markers.

    Returns:
        Distinct recorded outcomes with dated and undated evidence.
    """
    lead = mwparserfromhell.parse(text).get_sections(include_headings=False)[0]
    history = []
    standalone = []
    for template in active_templates(lead):
        role = templates.get(template_page(template.name, site))
        if role == "history":
            history.extend(_history_events(template, cutoff))
        elif role in _STATUS_ACTIONS:
            standalone.append(
                _event(template, role, ("GA", _STATUS_ACTIONS[role]), cutoff)
            )
    known_ga = {row["action"] for row in history if row["grade"] == "GA"}
    events = history + [
        row for row in standalone if row["action"] not in known_ga
    ]
    distinct = {
        (row["date"], row["grade"], row["action"], row["oldid"]): row
        for row in events
    }
    return list(distinct.values())


def _template_roles(
    site: BaseSite, budget: HistoryBudget
) -> tuple[dict[Page, str], str] | None:
    """Resolve template redirects within the English stage's budget.

    Returns:
        Template roles with a digest of the versioned parser inputs.
    """
    aliases = {}
    for role, title in _TEMPLATES.items():
        if not budget.admit():
            return None
        aliases[role] = sorted({title, *template_aliases(site, title)})
    templates = {
        page: role
        for role, names in aliases.items()
        for name in names
        if (page := template_page(name, site)) is not None
    }
    identity = hashlib.sha256(json.dumps(aliases, sort_keys=True).encode())
    return templates, f"enwiki-quality-history:1:{identity.hexdigest()}"


def _category_candidates(site: BaseSite) -> pl.DataFrame:
    """Find subject IDs in the audited former-recognition categories.

    Returns:
        Candidate identities. Each underlying talk still needs evidence.
    """
    return (
        category_observations(site, _FORMER_CATEGORIES)
        .filter(
            pl.col("page_namespace").is_in([Namespace.MAIN, Namespace.TALK])
        )
        .select(
            pl
            .when(pl.col("page_namespace") == Namespace.TALK)
            .then(pl.col("article_page_id"))
            .otherwise(pl.col("page_id"))
            .alias("page_id")
        )
    )


def _former_members(
    site: BaseSite, runtime: Path, now: dt.datetime
) -> pl.DataFrame:
    """Read cached replica candidates independently of current grades.

    Returns:
        Candidate IDs or typed absence when replica discovery fails.
    """
    try:
        return former_quality_candidates(
            runtime, now.date(), lambda: _category_candidates(site)
        )
    except (
        Error,
        OSError,
        SQLAlchemyError,
        ValueError,
        pl.exceptions.PolarsError,
    ):
        _LOG.warning(
            "English former-recognition discovery pending.", exc_info=True
        )
        return pl.DataFrame(schema={"page_id": pl.Int64})


def _pending_heads(
    members: pl.DataFrame,
    saved: pl.DataFrame,
    former: pl.DataFrame,
    contract: str,
) -> pl.DataFrame:
    """Select exact English project heads needing a source observation.

    Returns:
        The ordered current or former recognition candidates.
    """
    candidates = pl.concat([
        former,
        saved.filter(pl.col("events").list.len() > 0).select("page_id"),
    ]).unique("page_id")
    return (
        members
        .join(
            candidates.with_columns(pl.lit(value=True).alias("former")),
            on="page_id",
            how="left",
            validate="m:1",
        )
        .filter(
            pl.col("page_namespace") == Namespace.MAIN,
            pl.col("page_is_redirect") == 0,
            pl.col("talk_page_id") > 0,
            pl.col("talk_page_rev") > 0,
            pl.col("pa_class").is_in(ENGLISH_GRADES) | pl.col("former"),
        )
        .select(
            "page_id",
            pl.col("page_title").str.replace_all("_", " ").alias("title"),
            "talk_page_id",
            pl.col("talk_page_rev").alias("revision_id"),
        )
        .join(
            saved.filter(pl.col("contract") == contract).select(
                "page_id", "title", "talk_page_id", "revision_id"
            ),
            on=["page_id", "title", "talk_page_id", "revision_id"],
            how="anti",
        )
        .sort("page_id")
    )


def _batch(pending: pl.DataFrame, now: dt.datetime) -> pl.DataFrame:
    """Vary the scan sample by UTC slot so inaccessible heads can yield.

    Returns:
        A bounded cohort for this UTC collection slot.
    """
    if pending.height <= _BATCH_SIZE:
        return pending
    slot = int(now.timestamp()) // (60 * ARTICLE_REFRESH_MINUTES)
    return pending.sample(n=_BATCH_SIZE, seed=slot)


def _collect(
    site: BaseSite,
    batch: pl.DataFrame,
    templates: dict[Page, str],
    contract: str,
    scope_at: dt.datetime,
) -> pl.DataFrame:
    """Parse complete public bodies matching the selected talk heads.

    Returns:
        Bounded exact observations, including proven empty histories.
    """
    bodies = read_revision_contents(site, batch["revision_id"])
    observed_at = dt.datetime.now(dt.UTC)
    rows = []
    for row in batch.iter_rows(named=True):
        revision = row["revision_id"]
        body = bodies[revision]
        if (
            body is None
            or body.page_id != row["talk_page_id"]
            or body.revision_id != revision
            or body.timestamp > scope_at
            or len(body.text.encode()) > _MAX_TEXT_BYTES
        ):
            continue
        rows.append({
            **row,
            "observed_at": observed_at,
            "contract": contract,
            "events": _extract_events(
                body.text, site, templates, scope_at.date()
            ),
        })
    return pl.DataFrame(rows, schema=history_store.SCHEMA)


def refresh(
    site: BaseSite,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Checkpoint English quality observations and prepare history.

    Raises:
        ValueError: The supplied site is outside the English scope.
    """
    if site.dbName() != "enwiki":
        message = "English quality history requires enwiki."
        raise ValueError(message)
    budget = HistoryBudget(monotonic() + _BUDGET_SECONDS, should_yield)
    now = dt.datetime.now(dt.UTC)
    path = flat_path(runtime / ENGLISH_HISTORY_PATH)
    try:  # ruff: ignore[too-many-statements-in-try-clause] - Repair the projection even when acquisition yields.
        template_roles = _template_roles(site, budget)
        if template_roles is None or not budget.admit():
            return
        templates, contract = template_roles
        former = _former_members(site, runtime, now)
        pending = _pending_heads(
            members, history_store.load(path), former, contract
        )
        if pending.is_empty() or not budget.admit():
            return
        fresh = _collect(
            site, _batch(pending, now), templates, contract, scope_at
        )
        if not fresh.is_empty():
            history_store.merge_save(path, fresh, wiki="enwiki")
    except Error:
        _LOG.warning(
            "Could not finish the English quality-history batch.",
            exc_info=True,
        )
    finally:
        prepare_directory(runtime, wiki="enwiki")
