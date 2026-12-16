"""Compare audited quality lists with observed project membership.

The current sections follow GA revision 94409217, FA 92059899, ACC
91872763 and BPCA 91951615. Nomination and former-content sections are
excluded. Unsupported markup never establishes emptiness.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from pywikibot import Page

from data.consistency import Evidence, valid_list_repair
from shared.assessment_profiles import assessment_profile
from shared.review_sources import QUALITY_LISTS
from tasks.consistency_evidence import (
    assessment_evidence,
    issue,
    source_evidence,
)
from tasks.zhwiki.consistency_quarters import collect_quarter_check
from tasks.zhwiki.homepage import parsed_titles

if TYPE_CHECKING:
    from pywikibot.site import BaseSite

    from shared.sources.wiki import WikiReader

_LOGGER = logging.getLogger(__name__)
_MAX_BYTES = 1024 * 1024
_MAX_ROWS = 3000
_LIST_SCHEMA = {
    "title": pl.String,
    "listed_class": pl.String,
    "listed_target": pl.String,
    "listed_date": pl.String,
    "subsection": pl.String,
}
_ICON = re.compile(
    r"\s*#\s+\{\{\s*(?:class/)?icon\s*\|\s*([a-z]+)\s*}}\s*(.+)",
    re.IGNORECASE,
)
_ENTRY = re.compile(
    r"\[\[\s*+:?\s*+([^\[\]{}|#<>]+)(?:\|[^\[\]<>|]+)?\]\]\s*"
    r"<small>\s*\uff08([1-9][0-9]{3}-[0-9]{2}-[0-9]{2})\uff09\s*</small>\s*",
    re.IGNORECASE,
)
_SUBSECTION = re.compile(r"(={3,6})([^=]+)\1")


@dataclass(frozen=True, slots=True)
class ListContract:
    """Identify an audited page and its current-grade sections.

    Attributes:
        check_id: Stable consistency check identity.
        title: Canonical source page, excluding shortcut redirects.
        sections: Exact level-two headings and their supported grade.
    """

    check_id: str
    title: str
    sections: tuple[tuple[str, str], ...]


LIST_CONTRACTS = (
    ListContract(
        "project_list_fa",
        QUALITY_LISTS["fa"],
        (("当前典范条目", "FA"), ("当前特色列表", "FL")),
    ),
    ListContract(
        "project_list_acc",
        QUALITY_LISTS["acc"],
        (("当前甲级条目", "A"), ("当前甲级列表", "AL")),
    ),
    ListContract(
        "project_list_ga",
        QUALITY_LISTS["ga"],
        (("当前优良条目", "GA"),),
    ),
    ListContract(
        "project_list_bpca",
        QUALITY_LISTS["bpca"],
        (("当前乙上级条目", "Bplus"),),
    ),
)


def _entry(
    line: str, site: BaseSite, grade: str
) -> tuple[str, str, str] | None:
    """Validate one audited row and retain its original link and date.

    Returns:
        Normalized title, original target and date, or an empty marker.

    Raises:
        ValueError: The row differs from the audited row form.
    """
    icon = _ICON.fullmatch(line)
    if icon is None or icon[1].casefold() != grade.casefold():
        message = "Unsupported project-list grade icon."
        raise ValueError(message)
    if icon[2].strip() == "\uff08無\uff09":
        return None
    match = _ENTRY.fullmatch(icon[2])
    if match is None or "{{" in icon[2] or "}}" in icon[2]:
        message = "Project-list row requires one dated subject link."
        raise ValueError(message)
    target = match[1].strip()
    page = Page(site, target)
    if (
        target.startswith(":")
        or page.namespace() != 0
        or page.section() is not None
    ):
        message = "Project-list row does not identify a subject page."
        raise ValueError(message)
    dt.date.fromisoformat(match[2])
    return page.title(), target, match[2]


def _section_rows(text: str, site: BaseSite, grade: str) -> list[tuple]:
    """Require explicit evidence for either populated or empty sections.

    Returns:
        Parsed current-content titles with their section's grade.

    Raises:
        ValueError: The heading, rows or empty marker are ambiguous.
    """
    rows, empty = [], 0
    label = None
    seen = set()
    columns = False
    for raw in text.splitlines()[1:]:
        line = raw.strip()
        if not line:
            continue
        if line == "{{div col|colwidth=22em}}" and not columns:
            columns = True
            continue
        if line == "{{div col end}}" and columns:
            columns = False
            continue
        if not columns and (heading := _SUBSECTION.fullmatch(raw.rstrip())):
            label = heading[2].strip()
            if not label or label in seen:
                message = "Ambiguous project-list subsection."
                raise ValueError(message)
            seen.add(label)
            continue
        entry = _entry(line, site, grade)
        if entry is None:
            empty += 1
        else:
            title, target, date = entry
            rows.append((title, grade, target, date, label))
    if columns or (seen and any(row[-1] is None for row in rows)):
        message = "Ambiguous project-list column or section structure."
        raise ValueError(message)
    if (not rows and (empty != 1 or seen)) or (rows and empty):
        message = "An empty project section requires its explicit marker."
        raise ValueError(message)
    return rows


def parse_current_list(
    text: str,
    site: BaseSite,
    contract: ListContract,
) -> pl.DataFrame:
    """Parse verified current-content rows and explicit empty markers.

    Args:
        text: Exact source revision text.
        site: Namespace and title configuration, without requests.
        contract: Audited current headings and grade icons.

    Returns:
        Distinct subject titles and their listed grade.

    Raises:
        ValueError: Source rows do not follow the audited contract.
    """
    if len(text.encode()) > _MAX_BYTES:
        message = "Project list exceeds its source bound."
        raise ValueError(message)
    code = mwparserfromhell.parse(text)
    sections = code.get_sections(levels=[2], include_lead=False, flat=False)
    rows = []
    for heading, grade in contract.sections:
        matches = [
            part
            for part in sections
            if str(part.filter_headings(recursive=False)[0].title).strip()
            == heading
        ]
        if len(matches) != 1:
            message = "Project list lacks one unambiguous current section."
            raise ValueError(message)
        rows.extend(_section_rows(str(matches[0]), site, grade))
    frame = pl.DataFrame(rows, schema=_LIST_SCHEMA, orient="row")
    if frame.height > _MAX_ROWS or frame["title"].n_unique() != frame.height:
        message = "Project-list identities are duplicated or oversized."
        raise ValueError(message)
    return frame


def _listed_subjects(
    read: WikiReader, text: str, contract: ListContract
) -> pl.DataFrame:
    """Reuse the verified list before resolving mutable page identities.

    Returns:
        Subjects from all validated sections in source order.
    """
    rows = parsed_titles(
        contract.title + ":current-list-2",
        read.revision_id(contract.title),
        text,
        lambda source: [
            json.dumps(row, ensure_ascii=False, separators=(",", ":"))
            for row in parse_current_list(
                source, read.site, contract
            ).iter_rows()
        ],
    )
    return pl.DataFrame(
        [json.loads(row) for row in rows], schema=_LIST_SCHEMA, orient="row"
    )


def _graded_members(
    membership: pl.DataFrame, history: pl.DataFrame | None, now: dt.datetime
) -> pl.DataFrame:
    """Attach recorded promotion dates for current public talk heads.

    Returns:
        Assessed article identities with a nullable ISO date. An
        undated decision or a later withdrawal leaves the date unknown.
    """
    members = membership.filter(pl.col("page_namespace") == 0)
    if "page_is_redirect" in members.columns:
        members = members.filter(pl.col("page_is_redirect") == 0)
    members = members.with_columns(
        member_grade=assessment_profile("zhwiki", "电子游戏").expression(
            "pa_class", "class", preserve_unknown=False
        )
    )
    if (
        history is None
        or history.is_empty()
        or not {"talk_page_id", "talk_revision", "talk_deleted"}
        <= set(members.columns)
    ):
        return members.with_columns(promotion=pl.lit(None, dtype=pl.String))
    keys = ["page_id", "talk_page_id", "talk_revision"]
    visible = members.filter(
        pl.col("talk_deleted").and_(1) == 0,
        pl.col("talk_page_id") > 0,
        pl.col("talk_revision") > 0,
    ).select(pl.col(keys).cast(pl.Int64))
    dates = (
        history
        .select(
            "page_id",
            "talk_page_id",
            "events",
            pl.col("revision_id").alias("talk_revision"),
        )
        .join(visible, on=keys, how="semi")
        .unique(subset="page_id", keep="none")
        .explode("events", empty_as_null=False)
        .unnest("events")
        .filter(pl.col("kind") == "quality")
        .group_by("page_id", member_grade=pl.col("grade"))
        .agg(
            pl.col("date").is_not_null().all().alias("dated"),
            pl
            .col("date")
            .filter(pl.col("action") == "added")
            .max()
            .alias("added"),
            pl
            .col("date")
            .filter(pl.col("action") == "removed")
            .max()
            .alias("removed"),
        )
        .filter(
            pl.col("dated"),
            pl.col("added") <= now.date(),
            pl.col("removed").is_null()
            | (pl.col("added") > pl.col("removed")),
        )
        .select(
            pl.col("page_id").cast(members.schema["page_id"]),
            "member_grade",
            pl.col("added").cast(pl.String).alias("promotion"),
        )
    )
    return members.join(dates, on=["page_id", "member_grade"], how="left")


def _resolve_entries(
    read: WikiReader, members: pl.DataFrame, listed: pl.DataFrame
) -> pl.DataFrame:
    """Resolve indirect names without discarding the original link.

    Returns:
        Listed rows with article IDs and explicit redirect evidence.

    Raises:
        ValueError: A subject has no unique stable page identity.
    """
    direct = (
        members if "page_is_redirect" in members.columns else members.head(0)
    ).select(
        pl.col("full_title").alias("listed_title"),
        "page_id",
        pl.col("full_title").alias("resolved_title"),
        pl.lit(value=False).alias("redirect"),
    )
    entries = listed.rename({"title": "listed_title"})
    names = entries.join(direct, on="listed_title", how="anti")[
        "listed_title"
    ].to_list()
    if names:
        read.resolve_many(names)
        aliases = getattr(read, "source_redirects", None)
        indirect = pl.DataFrame(
            [
                (
                    name,
                    read.resolve_page_id(name),
                    read.resolve(name),
                    isinstance(aliases, set) and name in aliases,
                )
                for name in names
            ],
            schema=direct.schema,
            orient="row",
        )
        direct = pl.concat([direct, indirect])
    actual = entries.join(direct, on="listed_title", how="left")
    if (
        actual.height != listed.height
        or actual["page_id"].null_count()
        or actual["page_id"].n_unique() != actual.height
    ):
        message = "A listed subject lacks a unique stable page identity."
        raise ValueError(message)
    return actual


def _changes(
    members: pl.DataFrame, actual: pl.DataFrame, contract: ListContract
) -> pl.DataFrame:
    """Separate missing, obsolete and redirected list entries.

    Returns:
        Distinct operations with grade and date from the relevant side.
    """
    expected = (
        pl
        .col("member_grade")
        .is_in([grade for _, grade in contract.sections])
        .fill_null(value=False)
    )
    missing = (
        members
        .filter(expected)
        .join(actual, on="page_id", how="anti")
        .with_columns(
            operation=pl.lit("add"),
            listed_class=pl.col("member_grade"),
            listed_date=pl.col("promotion"),
        )
    )
    existing = (
        actual
        .join(members, on="page_id", how="left", validate="1:1")
        .with_columns(
            full_title=pl.coalesce("full_title", "resolved_title"),
            operation=pl
            .when(~expected)
            .then(pl.lit("remove"))
            .when(
                pl.col("redirect"),
                pl.col("listed_title") != pl.col("resolved_title"),
                pl.col("resolved_title") == pl.col("full_title"),
                pl.col("listed_class") == pl.col("member_grade"),
            )
            .then(pl.lit("redirect")),
        )
        .drop_nulls("operation")
    )
    return pl.concat([missing, existing], how="diagonal_relaxed")


def _list_revision(
    read: WikiReader, title: str, text: str
) -> tuple[Evidence, dict | None]:
    """Pair a proposal with its precise, visible list revision.

    Returns:
        Checked evidence and optional source facts for native review.
    """
    checked = source_evidence(read, title)
    if checked.revision is None or checked.revision != read.revision_id(title):
        return checked, None
    stamp = getattr(read, "source_timestamps", {}).get(title)
    page_id = getattr(read, "source_page_ids", {}).get(title)
    if (
        type(page_id) is not int
        or page_id <= 0
        or not isinstance(stamp, dt.datetime)
        or stamp.utcoffset() is None
    ):
        return checked, None
    timestamp = stamp.astimezone(dt.UTC).isoformat()
    source = text.replace("\r\n", "\n").replace("\r", "\n")
    return replace(checked, timestamp=timestamp), {
        "page_id": page_id,
        "timestamp": timestamp,
        "sha256": hashlib.sha256(source.encode()).hexdigest(),
    }


def _compare(
    read: WikiReader,
    members: pl.DataFrame,
    contract: ListContract,
    text: str,
    now: dt.datetime,
) -> tuple[list[dict], int]:
    """Join identities and retain both list and assessment evidence.

    Returns:
        Findings with independently reviewable operations and row count.
    """
    listed = _listed_subjects(read, text, contract)
    actual = _resolve_entries(read, members, listed)
    sections = {
        grade: listed
        .filter(pl.col("listed_class") == grade)["subsection"]
        .drop_nulls()
        .unique(maintain_order=True)
        .to_list()
        for _, grade in contract.sections
    }
    checked, source = _list_revision(read, contract.title, text)
    result = []
    for row in _changes(members, actual, contract).iter_rows(named=True):
        adding = row["operation"] == "add"
        finding = issue(
            site=read.site,
            kind="project_list_missing" if adding else "project_list_extra",
            check_id=contract.check_id,
            title=row["full_title"],
            page_id=row["page_id"],
            source=assessment_evidence(row, read.site),
            checked=checked,
            observed_at=now.isoformat(),
            assessment_class=row.get("pa_class"),
            assessment_importance=row.get("pa_importance"),
        )
        if source:
            grade = row["listed_class"]
            finding["list_repair"] = {
                **source,
                "operation": row["operation"],
                "grade": grade,
                "listed_title": row["listed_target"],
                "date": row["listed_date"],
                "sections": sections[grade] if adding else [],
            }
            if not valid_list_repair(finding):
                del finding["list_repair"]
        if row["operation"] != "redirect" or "list_repair" in finding:
            result.append(finding)
    return result, listed.height


def collect_list_checks(
    read: WikiReader,
    membership: pl.DataFrame,
    *,
    now: dt.datetime,
    history: pl.DataFrame | None = None,
) -> tuple[list[dict], list[dict]]:
    """Check each audited list independently against current membership.

    Args:
        read: Configured read-only wiki source with revision metadata.
        membership: Complete selected project rows with stable page IDs.
        now: Actual aware UTC collection time.
        history: Current retained talk snapshots with quality events.

    Returns:
        Findings and independent source/contract statuses.
    """
    items, checks = [], []
    members = _graded_members(membership, history, now)
    for contract in LIST_CONTRACTS:
        check = {
            "check_id": contract.check_id,
            "status": "unavailable",
            "checked_count": 0,
            "issue_count": 0,
        }
        try:
            text = read(contract.title)
        except Exception:
            _LOGGER.warning(
                "Project list unavailable: %s",
                contract.title,
                exc_info=True,
            )
        else:
            try:
                found, count = _compare(read, members, contract, text, now)
            except ValueError:
                check["status"] = "unsupported"
                _LOGGER.warning(
                    "Project list contract unsupported: %s",
                    contract.title,
                    exc_info=True,
                )
            except Exception:
                _LOGGER.warning(
                    "Project list lookup unavailable: %s",
                    contract.title,
                    exc_info=True,
                )
            else:
                items.extend(found)
                check.update(
                    status="complete",
                    checked_count=count,
                    issue_count=len(found),
                )
        checks.append(check)
    # The first finding determines each article's link and position.
    items.sort(
        key=lambda row: (
            row.get("list_repair", {}).get("operation") == "redirect"
        )
    )
    quarterly, quarterly_check = collect_quarter_check(read, now=now)
    items.extend(quarterly)
    checks.append(quarterly_check)
    return items, checks
