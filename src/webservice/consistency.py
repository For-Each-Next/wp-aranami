"""Project saved consistency findings into localized check views.

These helpers preserve source evidence from validated observations.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field as dataclass_field
from functools import lru_cache
from hashlib import sha256
from itertools import chain
from typing import TYPE_CHECKING
from unicodedata import normalize
from urllib.parse import parse_qs, urlencode, urlsplit

import polars as pl

from data.consistency import (
    ELECTRONIC_GAMES_BANNER,
    VIDEO_GAMES_BANNER,
    format_history_parameter,
    review_repair,
)
from shared.support.files import encode_json
from webservice.consistency_preview import project_list_preview, repair_preview
from webservice.consistency_review import (
    project_list_review,
    repair_is_retired,
    repair_source_unavailable,
)
from webservice.presentation import (
    display_title,
    grouped_number,
    maintenance_page,
    maintenance_selection,
    wiki_link,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from markupsafe import Markup

    from data.caching.repair_metadata import RepairMetadata
    from webservice.presentation import Interface, Record

_KINDS = {
    "nomination_banner": "nomination",
    "award_template": "award",
    "homepage_history": "history",
    "quality_history": "quality_history",
    "project_list_missing": "project_list_missing",
    "project_list_extra": "project_list_extra",
    "quarterly_statistics_missing": "quarterly",
    "banner_parameters": "banner_parameters",
}
_KIND_TASKS = {**_KINDS, "banner_parameters": "history"}
CHECKS_QUERY_FIELDS = frozenset({"issue", "page", "size"})
CHECKS_HISTORY_MEDIA_TYPE = "application/vnd.aranami.checks-history+html"
_HISTORY_ACTION = "/checks/#consistency_history"
_HISTORY_PAGE_SIZES = (10, 20, 50)
_HISTORY_PREFIXES = {
    "featured": "maindateFA",
    "good": "maindateGA",
    "dyk": "dyk",
    "news": "itn",
    "anniversary": "otd",
}
_HISTORY_ISSUES = (*_HISTORY_PREFIXES, "banner", "other")
_GROUP_KEYS = tuple(dict.fromkeys(_KIND_TASKS.values()))

_METRICS = (
    "fa",
    "ga",
    "b",
    "c",
    "start",
    "stub",
    "top",
    "high",
    "total",
    "start_percentage",
    "quality_index",
    "en_total",
)


@dataclass(frozen=True, slots=True)
class HistorySelection:
    """Select one saved Homepage History result page.

    Attributes:
        page: Requested positive page number before clamping.
        size: Number of article cards on each page.
        issues: Selected issue types in display order.
    """

    page: str
    size: int
    issues: tuple[str, ...]


def history_selection(parameters: dict[str, list[str]]) -> HistorySelection:
    """Validate the Homepage History controls from an ordinary GET.

    Returns:
        Pagination and selected issue types. An empty submitted field
        lets the form represent a selection with no checked options.

    Raises:
        ValueError: A supplied control is malformed or unsupported.
    """
    issues = parameters.get("issue", list(_HISTORY_ISSUES))
    if (
        parameters.keys() - CHECKS_QUERY_FIELDS
        or not issues
        or len(issues) != len(set(issues))
        or set(issues) - {*_HISTORY_ISSUES, ""}
    ):
        message = "Invalid consistency history query."
        raise ValueError(message)
    controls = maintenance_selection({
        "task": ["consistency_history"],
        "page": parameters.get("page", ["1"]),
        "limit": parameters.get("size", [str(_HISTORY_PAGE_SIZES[0])]),
    })
    return HistorySelection(
        controls["page"],
        int(controls["limit"]),
        tuple(issue for issue in _HISTORY_ISSUES if issue in issues),
    )


def _issue_type(finding: Record) -> str:
    """Classify saved banner and Article history parameter evidence.

    Returns:
        The issue's category, including unclassified historical rows.
    """
    if finding["kind"] == "banner_parameters":
        return "banner"
    return _history_issue(finding.get("expected_field") or "")


def _history_issue(field: str) -> str:
    """Classify a retained homepage-history field.

    Returns:
        The issue filter that covers this field.
    """
    return next(
        (
            name
            for name, prefix in _HISTORY_PREFIXES.items()
            if field.startswith(prefix)
        ),
        "other",
    )


def history_section(
    selection: HistorySelection,
    interface: Interface,
    view: ChecksView,
    *,
    portion: Record | None = None,
) -> Record:
    """Page filtered article cards with links to matching native views.

    Returns:
        Complete card evidence, selected filters and pager controls.
    """
    selected = frozenset(selection.issues)
    if portion is None:
        portion = view.history_page(selection)
    count = portion["count"]
    fields = {"lang": interface.locale}
    if selection.issues != _HISTORY_ISSUES:
        fields["issue"] = selection.issues or ("",)
    paging_fields = dict(fields)
    if selection.size != _HISTORY_PAGE_SIZES[0]:
        paging_fields["size"] = selection.size
    current, total = portion["page"], portion["pages"]
    first = portion["offset"]
    return {
        "key": "consistency_history",
        "label": interface.text("consistency.task.history"),
        "ordered": True,
        "total_count": count,
        "total_label": interface.text(
            "consistency.article_count",
            count=count,
        ),
        "offset": first,
        "action": _HISTORY_ACTION,
        "fields": fields,
        "generation": view.generation,
        "validator": portion["validator"],
        "filters": [
            {
                "value": issue,
                "label": interface.text(f"consistency.history_issue.{issue}"),
                "checked": issue in selected,
            }
            for issue in _HISTORY_ISSUES
        ],
        "pagination": {
            "page": current,
            "page_count": total,
            "size": selection.size,
            "size_choices": _HISTORY_PAGE_SIZES,
            "label": interface.text(
                "backlog.range",
                start=first + bool(count),
                end=first + len(portion["items"]),
                count=grouped_number(count),
            ),
            **{
                name: "/checks/?"
                + urlencode({"page": number, **paging_fields}, doseq=True)
                + "#consistency_history"
                if available
                else None
                for name, number, available in (
                    ("first", 1, current > 1),
                    ("previous", current - 1, current > 1),
                    ("next", current + 1, current < total),
                    ("last", total, current < total),
                )
            },
        },
        "findings": list(view.findings(portion["items"], interface)),
    }


def _history_validator(
    generation: str,
    selection: HistorySelection,
    sources: tuple,
) -> str:
    """Identify a history page from its saved inputs.

    Returns:
        The opaque validator shared by the document and fragment.
    """
    return sha256(
        encode_json([
            generation,
            selection.page,
            selection.size,
            selection.issues,
            sources,
        ]),
    ).hexdigest()


def _saved_dyk_alias_only(finding: Record, plans: dict[str, Record]) -> bool:
    """Recognize the old finding emitted for a copied DYK slot.

    Returns:
        Whether the saved suggestion only moves existing DYK fields.
    """
    if (
        finding["kind"] != "homepage_history"
        or finding.get("check_id") != "homepage_parameters"
    ):
        return False
    slot = re.fullmatch(
        r"(dyk[1-9]\d*)date", finding.get("expected_field") or ""
    )
    aliases = set(finding.get("obsolete_parameters") or ())
    if slot is None or aliases not in ({"dykdate"}, {"dykdate", "dykentry"}):
        return False
    plan = plans.get(finding.get("repair_id"), {})
    return (
        not finding.get("removable_dyk_template_count")
        and not plan.get("legacy_itn_templates")
        and set(finding.get("suggested_parameters") or ())
        == {slot[1] + name.removeprefix("dyk") for name in aliases}
    )


class ChecksWorklists:
    """Index one complete saved result independent of language."""

    def __init__(self, snapshot: Record | None) -> None:
        """Keep validated findings and grouped articles."""
        result = (snapshot or {}).get("consistency")
        plans = (result or {}).get("repair_inputs", {})
        if result is not None:
            review_data = (snapshot or {}).get("reviews") or {}
            reviews = defaultdict(list)
            for review in chain(
                review_data.get("items", ()),
                review_data.get("closed_items", ()),
            ):
                if review.get("closed_at"):
                    reviews[review["title"]].append(review)
            result = {
                **result,
                "items": [
                    {
                        **finding,
                        "list_review": project_list_review(
                            finding, reviews.get(finding["title"], ())
                        ),
                    }
                    if "list_repair" in finding
                    else finding
                    for finding in result["items"]
                    if not _saved_dyk_alias_only(finding, plans)
                ],
            }
        self.snapshot = {"consistency": result} if result is not None else None
        self.groups = _group_items(result) if result is not None else {}
        self.repair_owners = frozenset(
            plan["talk_page_id"] for plan in plans.values()
        )
        history = self.groups.get("history", [])

        @lru_cache(maxsize=8)
        def history_items(issues: tuple[str, ...]) -> list[Record]:
            """Reuse recently filtered sequences across page turns.

            Returns:
                Ordered articles matching any selected issue.
            """
            if issues == _HISTORY_ISSUES:
                return history
            selected = frozenset(issues)
            return [
                item
                for item in history
                if not item["issues"].isdisjoint(selected)
            ]

        self.history_items = history_items


@dataclass(frozen=True, slots=True)
class ChecksView:
    """Use one findings index and one talk-head observation."""

    worklists: ChecksWorklists
    heads: dict[int, tuple[int, bool | None]]
    generation: str
    revisions: RepairMetadata | None = None
    _shown_sources: dict[int, tuple[int, ...] | None] = dataclass_field(
        default_factory=dict,
        repr=False,
        compare=False,
    )

    @classmethod
    def from_snapshot(cls, snapshot: Record | None) -> ChecksView:
        """Prepare the view of an already isolated saved snapshot.

        Returns:
            A direct-render view of the supplied observations.
        """
        result = (snapshot or {}).get("consistency") or {}
        generation = sha256(encode_json(result.get("checked_at"))).hexdigest()
        return cls(ChecksWorklists(snapshot), {}, generation)

    def history_page(self, selection: HistorySelection) -> Record:
        """Select one page before resolving its source evidence.

        Returns:
            Articles and a validator that includes their source inputs.
        """
        items = self.worklists.history_items(selection.issues)
        portion = maintenance_page(items, selection.page, selection.size)
        sources = self.source_identities(portion["items"])
        return {
            **portion,
            "count": len(items),
            "sources": sources,
            "validator": _history_validator(
                self.generation,
                selection,
                sources,
            ),
        }

    def source_identities(self, items: Iterable[Record]) -> tuple:
        """Observe only the exact metadata used by these proposals.

        Returns:
            Metadata identities for the distinct visible base revisions.
        """
        if self.revisions is None:
            return ()
        result = (self.worklists.snapshot or {}).get("consistency") or {}
        plans = result.get("repair_inputs", {})
        revisions = sorted({
            plans[finding["repair_id"]]["revision_id"]
            for item in items
            for finding in item["consistency"]
            if finding.get("repair_id") in plans
        })
        return tuple(
            (revision, self.revisions.metadata_identity(revision))
            for revision in revisions
        )

    def sources_are_current(self) -> bool:
        """Check source metadata after rendering the visible proposals.

        Returns:
            Whether the metadata still matches every displayed revision.
        """
        return self.revisions is None or (
            self.revisions.current()
            and all(
                self.revisions.metadata_identity(revision) == identity
                for revision, identity in self._shown_sources.items()
            )
        )

    def findings(
        self,
        items: Iterable[Record],
        interface: Interface,
    ) -> Iterator[Record]:
        """Resolve repair metadata for the requested articles.

        Yields:
            Localized finding rows with safe source and review links.
        """
        result = (self.worklists.snapshot or {}).get("consistency") or {}
        plans = result.get("repair_inputs", {})
        actions: dict[str, Record] = {}
        for item in items:
            visible = []
            for finding in item["consistency"]:
                repair_id = finding.get("repair_id")
                fields = {}
                if repair_id in plans:
                    if repair_id not in actions:
                        actions[repair_id] = self._repair(
                            result,
                            plans[repair_id],
                        )
                    fields = actions[repair_id]
                visible.append({**finding, **fields} if fields else finding)
            primary, *related = finding_details(
                {"consistency": visible}, interface
            )
            yield {**primary, "related": related}

    def _repair(self, result: Record, plan: Record) -> Record:
        """Check one proposal against saved revision observations.

        Returns:
            Verified review inputs or the proposal's expiry indicator.
        """
        if repair_is_retired(plan, self.heads):
            return {"repair_expired": True}
        if self.revisions is not None:
            revision = plan["revision_id"]
            if type(revision) is not int or revision <= 0:
                return {"repair_expired": True}
            identity = self.revisions.metadata_identity(revision)
            if repair_source_unavailable(plan, self.revisions):
                return {"repair_expired": True}
            self._shown_sources[revision] = identity
        repair = review_repair(result, plan["id"])
        if repair is None:
            return {}
        return {"review_repair": repair, "repair_input": plan}


def consistency_groups(
    snapshot: Record | None,
    interface: Interface,
    *,
    worklists: ChecksWorklists | None = None,
) -> list[Record]:
    """Group consistency evidence for its own filtered views.

    Args:
        snapshot: Validated website observations, when available.
        interface: Selected interface language.
        worklists: An existing index for this snapshot, when available.

    Returns:
        Localized groups keyed by worklist, each with its complete saved
        findings and article count. Homepage history is ordered by the
        latest affected appearance.
    """
    if worklists is None:
        worklists = ChecksWorklists(snapshot)
    return [
        {
            "key": f"consistency_{task}",
            "label": interface.text(f"consistency.task.{task}"),
            "target_type": "project" if task == "quarterly" else "article",
            "count": len(items),
            "items": items,
            "ordered": task == "history",
        }
        for task, items in worklists.groups.items()
    ]


def _group_items(result: Record) -> dict[str, list[Record]]:
    """Collect saved article groups and their filter membership.

    Returns:
        One sequence of grouped articles for each independent worklist.
    """
    tasks: dict[str, dict[int, Record]] = {task: {} for task in _GROUP_KEYS}
    for finding in result["items"]:
        task = _KIND_TASKS.get(finding["kind"])
        if task is None:
            continue
        page_id = finding["page_id"]
        article = tasks[task].setdefault(
            page_id,
            {
                "page_id": page_id,
                "title": finding["title"],
                "assessment_class": finding.get("assessment_class"),
                "assessment_importance": finding.get("assessment_importance"),
                "page_length": None,
                "oldest_issue_month": finding["observed_at"],
                "latest_event_date": None,
                "consistency": [],
            },
        )
        article["consistency"].append(finding)
        article["oldest_issue_month"] = min(
            article["oldest_issue_month"],
            finding["observed_at"],
        )
        if finding.get("event_date"):
            article["latest_event_date"] = max(
                article["latest_event_date"] or "",
                finding["event_date"],
            )
    groups = {
        task: list(articles.values()) for task, articles in tasks.items()
    }
    history = latest_history_first(groups["history"])
    for item in history:
        item["issues"] = frozenset(
            _issue_type(row) for row in item["consistency"]
        )
    groups["history"] = history
    return groups


def latest_history_first(items: list[Record]) -> list[Record]:
    """Sort complete article groups by their latest affected display.

    Args:
        items: Article groups retaining every source-backed finding.

    Returns:
        Newest affected dates first, unknown dates last, with stable
        title and page-ID ties.
    """
    if not items:
        return []
    order = (
        pl
        .from_dicts(
            items,
            schema={
                "latest_event_date": pl.String,
                "title": pl.String,
                "page_id": pl.Int64,
            },
        )
        .with_row_index("position")
        .sort(
            "latest_event_date",
            "title",
            "page_id",
            descending=[True, False, False],
            nulls_last=True,
        )["position"]
    )
    return [items[position] for position in order]


def finding_details(item: Record, interface: Interface) -> list[Record]:
    """Localize evidence without changing expected template names.

    Args:
        item: Article row containing one or more saved findings.
        interface: Selected interface language.

    Returns:
        Escaped description inputs and safe evidence/revision links.
    """
    details = []
    history = []
    banner = None
    banner_source = None
    for finding in item["consistency"]:
        if finding["kind"] == "homepage_history":
            history.append(finding)
            continue
        detail = _finding_detail(finding, interface)
        detail["evidence"] = [detail.copy()]
        if finding["kind"] in {"project_list_missing", "project_list_extra"}:
            detail["repair_preview"] = project_list_preview(
                finding, detail, interface
            )
        if finding["kind"] == "banner_parameters":
            banner = detail
            banner_source = finding
        else:
            details.append(detail)
    if history:
        detail = _history_detail(history, interface)
        if banner is not None:
            detail["suggestion_note"] = " ".join(
                note
                for note in (
                    detail.get("suggestion_note"),
                    banner["description"],
                )
                if note
            )
        sources = (
            history if banner_source is None else [*history, banner_source]
        )
        if any(row.get("repair_expired") for row in sources):
            detail.pop("code", None)
        detail["repair_preview"] = repair_preview(sources, detail, interface)
        details.append(detail)
    elif banner is not None and banner_source is not None:
        banner["repair_preview"] = repair_preview(
            [banner_source], banner, interface
        )
        details.append(banner)
    return details


def _finding_detail(finding: Record, interface: Interface) -> Record:
    """Localize one unchanged source finding and its provenance.

    Returns:
        Escaped descriptions and exact checked/source revision links.
    """
    key = _KINDS[finding["kind"]]
    field = finding.get("expected_field") or ""
    if (
        key == "banner_parameters"
        and field == f"{ELECTRONIC_GAMES_BANNER} → {VIDEO_GAMES_BANNER}"
    ):
        key = "banner_name"
    if key == "banner_parameters" and interface.locale != "en":
        field = field.replace(", ", "、")
    if key == "history" and not finding.get("expected_field"):
        key = "history_template"
    plan = finding.get("list_repair") or {}
    if plan.get("operation") == "redirect":
        key = "project_list_redirect"
    event = "consistency.event_date"
    list_name = ""
    if key.startswith("project_list_"):
        event = "consistency.source"
        list_name = display_title(
            finding["checked_title"].rpartition("/")[2], interface.locale
        )
    elif key == "quarterly":
        event = "consistency.quarter_end"
    title = display_title(finding["title"], interface.locale)
    return {
        "article": wiki_link(finding["url"], title),
        "title": title,
        "heading_id": "consistency-"
        + sha256(finding["id"].encode()).hexdigest()[:16],
        "missing_fields": [],
        "latest_date": finding.get("event_date"),
        "talk": wiki_link(
            finding["talk_url"],
            interface.text("consistency.talk"),
        ),
        "description": interface.text(
            f"consistency.finding.{key}",
            template=finding["expected_template"],
            field=field,
            listed=plan.get("listed_title"),
            article=finding["title"],
            list_name=list_name,
        ),
        "source": wiki_link(
            finding["source_url"],
            finding["source_title"],
            finding["source_title"],
        ),
        "checked": _checked_version(finding, interface),
        "event_date": finding.get("event_date"),
        "expected_field": finding.get("expected_field"),
        "event_label": interface.text(event),
        "suggestions": [
            {
                "label": interface.text(f"consistency.metrics.{metric}"),
                "value": interface.text("consistency.unknown")
                if finding["suggested_values"].get(metric) is None
                else grouped_number(finding["suggested_values"][metric])
                + ("%" if metric == "start_percentage" else ""),
                "unknown": finding["suggested_values"].get(metric) is None,
            }
            for metric in _METRICS
        ]
        if "suggested_values" in finding
        else [],
        "snapshot_date": (finding.get("suggested_snapshot") or {}).get(
            "snapshot_date",
        ),
        "observed_at": finding["observed_at"],
    }


def _checked_version(finding: Record, interface: Interface) -> Markup:
    """Link the wiki source examined by the check.

    Returns:
        The exact revision link when available, or the saved page link.
    """
    return wiki_link(
        finding["checked_url"],
        interface.text(
            "consistency.checked_revision"
            if finding.get("checked_revision") is not None
            else "consistency.checked_page",
        ),
        finding["checked_title"],
    )


def _parameter_order(name: str) -> tuple[int, int, int, str]:
    """Keep supported date slots beside their related source fields.

    Returns:
        Scalar FA/GA fields first, then numbered appearance groups.
    """
    if name in {"maindateFA", "maindateGA"}:
        return (0, 0, 0 if name == "maindateFA" else 1, name)
    match = re.fullmatch(r"(itn|dyk|otd)(\d*)(date|entry|oldid|link)", name)
    if match:
        group, slot, field = match.groups()
        return (
            {"itn": 2, "dyk": 3, "otd": 4}[group],
            int(slot or "1"),
            {"date": 0, "entry": 1, "oldid": 1, "link": 2}[field],
            name,
        )
    return 5, 0, 0, name


def _history_detail(findings: list[Record], interface: Interface) -> Record:
    """Consolidate one article's dates without discarding evidence.

    Args:
        findings: Homepage observations belonging to one article.
        interface: Selected language for surrounding labels.

    Returns:
        One article finding with distinct source evidence and code.
        Older saved rows can still supply the scalar FA/GA date updates.
    """
    ordered = sorted(
        findings,
        key=lambda finding: finding.get("event_date") or "",
        reverse=True,
    )
    detail = _finding_detail(ordered[0], interface)
    fields = sorted({
        finding["expected_field"]
        for finding in findings
        if finding.get("expected_field")
    })
    detail["missing_fields"] = fields
    detail["appearances"] = _history_evidence(ordered, interface)
    detail["latest_date"] = ordered[0].get("event_date")
    detail.update(_history_suggestion(findings, interface))
    return detail


def _history_evidence(
    findings: list[Record],
    interface: Interface,
) -> list[Record]:
    """Show the latest retained revision for each event and source page.

    Returns:
        Distinct dated homepage appearances with their source links.
    """
    evidence = {}
    for finding in findings:
        current = (
            finding.get("expected_field"),
            finding.get("event_date"),
            finding,
        )
        sources = chain(
            (current,),
            (
                (appearance["field"], appearance["date"], appearance)
                for appearance in finding.get("appearance_history", [])
            ),
        )
        for field, day, source in sources:
            identity = (
                field,
                day,
                normalize("NFC", source["source_title"].replace("_", " ")),
            )
            revision = parse_qs(urlsplit(source["source_url"]).query).get(
                "oldid",
                [],
            )
            rank = (
                int(revision[0])
                if len(revision) == 1
                and re.fullmatch(r"[1-9][0-9]{0,18}", revision[0])
                else 0,
                finding.get("checked_revision") or 0,
                source["observed_at"],
            )
            if identity in evidence and rank <= evidence[identity][0]:
                continue
            evidence[identity] = (
                rank,
                {
                    "expected_field": field,
                    "event_date": day,
                    "event_label": interface.text(
                        "consistency.history_issue."
                        + _history_issue(field or ""),
                    ),
                    "source": wiki_link(
                        source["source_url"],
                        source["source_title"],
                        source["source_title"],
                    ),
                },
            )
    return sorted(
        (row for _, row in evidence.values()),
        key=lambda item: item.get("event_date") or "",
        reverse=True,
    )


def _history_suggestion(
    findings: list[Record],
    interface: Interface,
) -> Record:
    """Prepare code when checked templates permit a safe suggestion.

    Returns:
        Literal code and conversion counts, or a manual-review note.
        Older observations retain their scalar-date fallback.
    """
    if any(
        finding.get("suggested_parameters_available") is False
        for finding in findings
    ):
        return {
            "code": "",
            "legacy_dyk_count": 0,
            "suggestion_note": interface.text("consistency.ambiguous_history"),
        }
    detail = {}
    detail["obsolete_parameters"] = sorted({
        name
        for finding in findings
        for name in finding.get("obsolete_parameters", [])
    })
    parameters: dict[str, str] = {}
    for finding in findings:
        parameters.update(finding.get("suggested_parameters", {}))
    if not parameters:
        # Older rows only prove safe scalar FA/GA field updates.
        for finding in findings:
            field = finding.get("expected_field")
            day = finding.get("event_date")
            if field in {"maindateFA", "maindateGA"} and day:
                parameters[field] = max(parameters.get(field, ""), day)
    parameter_names = sorted(parameters, key=_parameter_order)
    if parameters:
        detail["missing_fields"] = parameter_names
    detail["code"] = _parameter_code(parameters, parameter_names)
    present = {
        finding["article_history_present"]
        for finding in findings
        if type(finding.get("article_history_present")) is bool
    }
    detail["history_present"] = (
        next(iter(present)) if len(present) == 1 else None
    )
    if detail["code"] and present == {False}:
        detail["code"] = "{{Article history\n" + detail["code"] + "\n}}"
    detail["legacy_dyk_count"] = max(
        (
            finding.get("removable_dyk_template_count", 0)
            for finding in findings
        ),
        default=0,
    )
    detail["code_id"] = f"history-code-{findings[0]['page_id']}"
    return detail


def _parameter_code(parameters: dict[str, str], names: list[str]) -> str:
    """Align literal values and separate independent appearance slots.

    Returns:
        One-space-indented parameters with globally aligned equals
        signs, adjacent FA/GA fields and blank lines between notice
        slots.
        Multiline values retain their original content and whitespace.
    """
    width = max(map(len, names), default=0)
    groups: dict[tuple[int, int], list[str]] = {}
    for name in names:
        group = _parameter_order(name)[:2]
        value = format_history_parameter(name, parameters[name])
        groups.setdefault(group, []).append(
            f" | {name:<{width}} = {value}",
        )
    return "\n\n".join("\n".join(lines) for lines in groups.values())


def coverage_status(snapshot: Record | None, interface: Interface) -> Record:
    """Describe checked and unavailable coverage separately.

    Args:
        snapshot: Validated website observations, when available.
        interface: Selected interface language.

    Returns:
        Localized collection state without treating unknown as empty.
    """
    data = (snapshot or {}).get("consistency")
    if data is None:
        return {"message": interface.text("consistency.unavailable")}
    checks = data["checks"]
    return {
        "message": interface.text(
            "consistency.coverage",
            complete=sum(check["status"] == "complete" for check in checks),
            unavailable=sum(
                check["status"] == "unavailable" for check in checks
            ),
            unsupported=sum(
                check["status"] == "unsupported" for check in checks
            ),
        ),
        "empty": not data["items"],
        "incomplete": any(check["status"] != "complete" for check in checks),
        "observed_at": data["checked_at"],
    }
