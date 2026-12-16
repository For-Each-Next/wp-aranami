"""Describe and validate evidence for website consistency findings.

Findings retain observed disagreements and bounded manual suggestions.
Unavailable source revisions and timestamps remain explicitly unknown.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from operator import itemgetter
from urllib.parse import urlsplit

from data.articles.homepage_data import (
    FIELDS as HOMEPAGE_FIELDS,
    RECENT_DEATHS,
)
from shared.assessment_profiles import assessment_profile
from shared.review_sources import QUALITY_LISTS
from shared.support.dates import parse_iso_date
from shared.support.timestamps import (
    parse_aware_timestamp,
    parse_utc_timestamp,
)
from shared.template_sources import VIDEO_GAMES_BANNER

_MAX_ITEMS = 10_000
_MAX_CHECKS = 64
_MAX_TEXT = 1000
_MAX_TIMESTAMP = 64
_MAX_URL = 4096
_MAX_SUGGESTED_PARAMETERS = 3000
_MAX_LEGACY_DYK_TEMPLATES = 1000
_MAX_REPAIR_BANNERS = 256
_MAX_APPEARANCES = 1000
MAX_REPAIR_INPUTS = _MAX_ITEMS
MAX_REPAIR_INPUT_BYTES = 12 * 1024 * 1024
MAX_REPAIR_TEXT_BYTES = 128 * 1024
_MAX_EDIT_SUMMARY_BYTES = 255
_MAX_LIST_SECTIONS = 64
_MAX_SECTION_CHARS = 120
_MAX_TITLE_BYTES = 255
_MAX_SAFE_ID = 2**53 - 1
_LIST_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|\+00:00)"
)
_LIST_GRADES = {
    "fa": ("FA", "FL"),
    "acc": ("A", "AL"),
    "ga": ("GA",),
    "bpca": ("Bplus",),
}
_LIST_REPAIR_FIELDS = {
    "operation",
    "page_id",
    "timestamp",
    "sha256",
    "grade",
    "listed_title",
    "date",
    "sections",
}
_REPAIR_FIELDS = {
    "id",
    "page_id",
    "talk_page_id",
    "title",
    "revision_id",
    "timestamp",
    "original_text",
    "history_template",
    "legacy_dyk_templates",
    "parameters",
    "obsolete_parameters",
}
_FIRST_PRINTABLE = 32
_HOMEPAGE_DATE_FIELDS = {"maindateFA", "maindateGA"}
_HOMEPAGE_DATE_COMMENT = re.compile(
    r"<!-- (\d{4}-\d{2}-\d{2}(?:, \d{4}-\d{2}-\d{2})*),? --> "
    r"(\d{4}-\d{2}-\d{2})",
)
_UNNUMBERED_NOTICE_PARAMETERS = frozenset({
    "dykdate",
    "dykentry",
    "itndate",
    "itnlink",
    "otddate",
    "otdoldid",
    "otdlink",
})
# Arguments of Template:WikiProject Video games, revision 92848131.
ELECTRONIC_GAMES_BANNER = "WikiProject Electronic games"
_ELECTRONIC_GAMES_NAME = re.compile(r"[Ww]ikiProject[ _]+Electronic[ _]+games")
VIDEO_GAMES_BANNER_PARAMETERS = frozenset({
    "category",
    "listas",
    "class",
    "importance",
    "reassess",
    "Pokemon",
    "Minecraft",
    "SE",
    "SEGA",
    "NINTENDO",
    "MiHoYo",
    "needs-infobox",
    "cover",
    "screenshot",
})
_SUGGESTED_FIELDS = frozenset({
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
})
KINDS = frozenset({
    "nomination_banner",
    "award_template",
    "homepage_history",
    "banner_parameters",
    "quality_history",
    "project_list_missing",
    "project_list_extra",
    "quarterly_statistics_missing",
})


@dataclass(frozen=True, slots=True)
class Evidence:
    """Identify a source page and the revision actually observed.

    Attributes:
        title: Full source page title.
        url: Exact revision link when known, otherwise the source page.
        revision: Actual revision identifier, or none if not retained.
        timestamp: Actual revision timestamp, or none if unavailable.
    """

    title: str
    url: str
    revision: int | None
    timestamp: str | None


def _timestamp(value: object) -> bool:
    """Require an explicit aware timestamp without inventing a timezone.

    Returns:
        Whether the supplied value is a bounded aware ISO timestamp.
    """
    return (
        isinstance(value, str)
        and len(value) <= _MAX_TIMESTAMP
        and parse_aware_timestamp(value) is not None
    )


def _text(value: object, *, empty: bool = False) -> bool:
    """Require bounded text safe for escaped presentation.

    Returns:
        Whether text has no controls and meets the length bound.
    """
    return (
        isinstance(value, str)
        and len(value) <= _MAX_TEXT
        and (empty or bool(value.strip()))
        and not any(ord(character) < _FIRST_PRINTABLE for character in value)
    )


def _url(value: object) -> bool:
    """Require an ordinary supported-wiki source or revision link.

    Returns:
        Whether a bounded URL targets Chinese Wikipedia over HTTPS.
    """
    if not isinstance(value, str) or len(value) > _MAX_URL:
        return False
    parsed = urlsplit(value)
    return (
        parsed.scheme == "https"
        and parsed.netloc == "zh.wikipedia.org"
        and parsed.path.startswith(("/wiki/", "/w/index.php"))
    )


def _list_label(value: str) -> bool:
    """Return whether a single plain title or label can enter a link."""
    return (
        _text(value)
        and value == value.strip()
        and not value.startswith(":")
        and not re.search(r"[#<>\[\]{}|\x7f\ud800-\udfff]", value)
    )


def _list_target(value: str) -> bool:
    """Return whether a subject fits MediaWiki's title byte limit."""
    return _list_label(value) and len(value.encode()) <= _MAX_TITLE_BYTES


def valid_list_repair(row: dict) -> bool:
    """Bind an optional project list change to its observed finding.

    Args:
        row: Finding carrying the article and checked list identities.

    Returns:
        Whether its proposal is bounded and matches the list and grade.
    """
    plan = row.get("list_repair")
    key = row.get("check_id", "").removeprefix("project_list_")
    revision = row.get("checked_revision")
    if not (
        isinstance(plan, dict)
        and plan.keys() == _LIST_REPAIR_FIELDS
        and re.fullmatch(r"[0-9a-f]{64}", row["id"])
        and key in _LIST_GRADES
        and row["check_id"] == f"project_list_{key}"
        and row.get("checked_title") == QUALITY_LISTS[key]
        and type(revision) is int
        and 0 < revision <= _MAX_SAFE_ID
        and row.get("checked_url")
        == f"https://zh.wikipedia.org/w/index.php?oldid={revision}"
        and type(plan["page_id"]) is int
        and 0 < plan["page_id"] <= _MAX_SAFE_ID
        and plan["page_id"] != row["page_id"]
        and plan["timestamp"] == row.get("checked_timestamp")
        and parse_utc_timestamp(plan["timestamp"]) is not None
        and _LIST_TIMESTAMP.fullmatch(plan["timestamp"])
        and isinstance(plan["sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", plan["sha256"])
        and plan["grade"] in _LIST_GRADES[key]
        and _list_target(row["title"])
    ):
        return False
    date, sections = plan["date"], plan["sections"]
    if date is not None and (
        parse_iso_date(date) is None or date.startswith("0")
    ):
        return False
    grade = assessment_profile("zhwiki", "电子游戏").code(
        row.get("assessment_class"), "class", preserve_unknown=False
    )
    if plan["operation"] == "add":
        return (
            row["kind"] == "project_list_missing"
            and plan["listed_title"] is None
            and plan["grade"] == grade
            and isinstance(sections, list)
            and len(sections) <= _MAX_LIST_SECTIONS
            and all(
                _list_label(label) and len(label) <= _MAX_SECTION_CHARS
                for label in sections
            )
            and len(set(sections)) == len(sections)
        )
    return (
        row["kind"] == "project_list_extra"
        and date is not None
        and sections == []
        and _list_target(plan["listed_title"])
        and (
            (plan["operation"] == "remove" and grade not in _LIST_GRADES[key])
            or (
                plan["operation"] == "redirect"
                and plan["grade"] == grade
                and plan["listed_title"].replace("_", " ") != row["title"]
            )
        )
    )


def _valid_issue(row: object) -> bool:
    """Validate one complete finding without consulting source clients.

    Returns:
        Whether retained identities, links, and observations are safe.
    """
    if not isinstance(row, dict):
        return False
    return (
        row.get("kind") in KINDS
        and _text(row.get("id"))
        and _text(row.get("check_id"))
        and type(row.get("page_id")) is int
        and row["page_id"] > 0
        and all(
            _text(row.get(key))
            for key in (
                "title",
                "source_title",
                "checked_title",
            )
        )
        and all(
            _url(row.get(key))
            for key in (
                "url",
                "talk_url",
                "source_url",
                "checked_url",
            )
        )
        and _timestamp(row.get("observed_at"))
        and _valid_suggestions(row)
        and _valid_homepage_details(row)
        and ("list_repair" not in row or valid_list_repair(row))
        and _text(row.get("expected_template"), empty=True)
        and all(
            row.get(key) is None or _text(row[key])
            for key in (
                "expected_field",
                "assessment_class",
                "assessment_importance",
            )
        )
        and all(
            row.get(key) is None or (type(row[key]) is int and row[key] > 0)
            for key in ("source_revision", "checked_revision")
        )
        and all(
            row.get(key) is None or _timestamp(row[key])
            for key in (
                "source_timestamp",
                "checked_timestamp",
            )
        )
        and (
            row.get("event_date") is None
            or parse_iso_date(row["event_date"]) is not None
        )
    )


def _valid_suggestions(row: dict) -> bool:
    """Keep quarterly suggestions numeric or explicitly unknown.

    Returns:
        Whether every suggested metric uses a known bounded field.
    """
    values = row.get("suggested_values")
    return values is None or (
        isinstance(values, dict)
        and set(values) <= _SUGGESTED_FIELDS
        and all(
            value is None
            or (
                type(value) in {int, float}
                and math.isfinite(value)
                and value >= 0
            )
            for value in values.values()
        )
    )


def _parameter_value(key: str, value: object) -> bool:  # ruff: ignore[too-many-return-statements]
    """Validate bounded literal suggestions for documented date slots.

    Returns:
        Whether a known parameter has an appropriate complete value.
    """
    if not isinstance(value, str) or not value.strip():
        return False
    if key.endswith("entry"):
        return len(value.encode()) <= 16 * 1024 and not any(
            ord(character) < _FIRST_PRINTABLE and character not in "\n\t"
            for character in value
        )
    if key in _HOMEPAGE_DATE_FIELDS:
        commented = _HOMEPAGE_DATE_COMMENT.fullmatch(value)
        dates = (
            [*commented[1].split(", "), commented[2]]
            if commented
            else value.split(", ")
        )
        return (
            len(value) <= 16 * 1024
            and len(dates) <= _MAX_APPEARANCES
            and dates == sorted(set(dates))
            and all(parse_iso_date(day) is not None for day in dates)
        )
    if key.endswith("date"):
        return parse_iso_date(value) is not None
    if not _text(value):
        return False
    if key.endswith("oldid"):
        return value.isascii() and value.isdecimal() and 0 < int(value) < 2**63
    return True


def format_history_parameter(name: str, value: str) -> str:
    """Render prepared FA/GA dates in a comment and an active value.

    Args:
        name: Exact Article history parameter name.
        value: Retained prepared parameter value.

    Returns:
        The value with its date comment formatted, or the original
        literal value for other parameters and unsupported comments.
    """
    if name in _HOMEPAGE_DATE_FIELDS:
        if dates := _HOMEPAGE_DATE_COMMENT.fullmatch(value):
            return f"<!-- {dates[1]}, --> {dates[2]}"
        older, separator, latest = value.rpartition(", ")
        if separator and _parameter_value(name, value):
            return f"<!-- {older}, --> {latest}"
    return value


def _valid_appearance(row: object) -> bool:
    """Require complete public provenance for one retained appearance.

    Returns:
        Whether a dated source or talk assertion is safe to present.
    """
    return (
        isinstance(row, dict)
        and row.get("field") in HOMEPAGE_FIELDS
        and parse_iso_date(row.get("date")) is not None
        and row.get("source_kind", "homepage") in {"homepage", "talk"}
        and _text(row.get("source_title"))
        and _url(row.get("source_url"))
        and _timestamp(row.get("observed_at"))
        and (
            row.get("source_timestamp") is None
            or _timestamp(row["source_timestamp"])
        )
        and all(
            row.get(key) is None
            or (type(row[key]) is int and 0 < row[key] < 2**63)
            for key in ("source_revision", "article_revision")
        )
        and (
            row.get("entry") is None
            or _parameter_value("dykentry", row["entry"])
        )
        and (row.get("link") is None or _text(row["link"]))
    )


def _valid_obsolete_parameters(row: dict) -> bool:
    """Require a dated replacement before suggesting old-key removal.

    Returns:
        Whether retained migration names are bounded and accompanied by
        a dated replacement, without accepting unrelated parameters.
    """
    names = row.get("obsolete_parameters")
    if names is None:
        return True
    if (
        row.get("kind") != "homepage_history"
        or not isinstance(names, list)
        or len(names) > len(_UNNUMBERED_NOTICE_PARAMETERS)
        or not all(
            isinstance(name, str) and name in _UNNUMBERED_NOTICE_PARAMETERS
            for name in names
        )
        or len(names) != len(set(names))
    ):
        return False
    parameters = row.get("suggested_parameters") or {}
    return not names or (
        row.get("article_history_present") is True
        and row.get("suggested_parameters_available", True) is True
        and isinstance(parameters, dict)
        and all(
            any(
                re.fullmatch(rf"{name[:3]}[1-9]\d*date", key)
                for key in parameters
            )
            for name in names
        )
    )


def _valid_homepage_details(row: dict) -> bool:
    """Validate optional manual repairs and retained appearance history.

    Returns:
        Whether new fields are bounded while older findings stay valid.
    """
    parameters = row.get("suggested_parameters")
    available = row.get("suggested_parameters_available", True)
    if (
        not _valid_obsolete_parameters(row)
        or type(available) is not bool
        or (
            not available
            and (row.get("kind") != "homepage_history" or parameters)
        )
    ):
        return False
    if parameters is not None and (
        row.get("kind") != "homepage_history"
        or not isinstance(parameters, dict)
        or len(parameters) > _MAX_SUGGESTED_PARAMETERS
        or not all(
            isinstance(key, str)
            and re.fullmatch(
                r"maindate(?:FA|GA)|(?:dyk(?:[1-9]\d*)?(?:date|entry)|"
                r"itn(?:[1-9]\d*)?(?:date|link)|"
                r"otd(?:[1-9]\d*)?(?:date|oldid|link))",
                key,
            )
            and _parameter_value(key, value)
            for key, value in parameters.items()
        )
    ):
        return False
    if (
        "article_history_present" in row
        and type(row["article_history_present"]) is not bool
    ):
        return False
    total = row.get("legacy_dyk_template_count", 0)
    removed = row.get("removable_dyk_template_count", 0)
    if (
        type(total) is not int
        or type(removed) is not int
        or not 0 <= removed <= total <= _MAX_LEGACY_DYK_TEMPLATES
        or (not available and removed != 0)
    ):
        return False
    history = row.get("appearance_history")
    return history is None or (
        row.get("kind") == "homepage_history"
        and isinstance(history, list)
        and len(history) <= _MAX_APPEARANCES
        and all(_valid_appearance(appearance) for appearance in history)
    )


def repair_identity(record: dict) -> str:
    """Identify an exact checked lead and its prepared literal proposal.

    Args:
        record: Repair input, with its optional existing ID ignored.

    Returns:
        Stable SHA-256 identity covering source and proposal facts.
    """
    source = {key: value for key, value in record.items() if key != "id"}
    encoded = json.dumps(
        source,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def _repair_text(value: object) -> bool:
    """Bound literal lead source while allowing its actual whitespace.

    Returns:
        Whether the source is bounded text without unsafe controls.
    """
    return (
        isinstance(value, str)
        and len(value.encode()) <= MAX_REPAIR_TEXT_BYTES
        and not any(
            ord(character) < _FIRST_PRINTABLE and character not in "\n\r\t"
            for character in value
        )
    )


def _repair_span(value: object, original: str) -> bool:
    """Require an exact nonempty character span in the observed lead.

    Returns:
        Whether offsets select the complete retained literal target.
    """
    return (
        isinstance(value, dict)
        and set(value) == {"start", "end", "text"}
        and type(value["start"]) is int
        and type(value["end"]) is int
        and 0 <= value["start"] < value["end"] <= len(original)
        and isinstance(value["text"], str)
        and original[value["start"] : value["end"]] == value["text"]
    )


def _repair_banner_order(value: dict, original: str) -> bool:
    """Validate exact banner spans and the history sequence slot.

    Returns:
        Whether the bounded ordering plan refers to literal source.
    """
    banners = value.get("banner_order", [])
    return (
        isinstance(banners, list)
        and len(banners) <= _MAX_REPAIR_BANNERS
        and all(_repair_span(span, original) for span in banners)
        and (
            "history_order" not in value
            or (
                type(value["history_order"]) is int
                and 0 <= value["history_order"] <= len(banners)
            )
        )
    )


def _valid_banner_edit(edit: object, original: str) -> bool:
    """Validate a banner argument edit or the exact template rename.

    Returns:
        Whether the edit supplies a supported operation on exact source.
    """
    if not isinstance(edit, dict) or set(edit) != {
        "span",
        "name",
        "replacement",
    }:
        return False
    span, name, replacement = edit["span"], edit["name"], edit["replacement"]
    if not (
        _repair_span(span, original)
        and isinstance(name, str)
        and isinstance(replacement, str)
    ):
        return False
    if replacement == "MiHoYo":
        return name == span["text"] == "Genshin"
    if replacement == VIDEO_GAMES_BANNER:
        return (
            name == ELECTRONIC_GAMES_BANNER
            and _ELECTRONIC_GAMES_NAME.fullmatch(span["text"]) is not None
            and re.search(
                r"\{\{(?:[^{}|\n]*:)?[ \t\r\n]*$",
                original[: span["start"]],
            )
            is not None
            and re.match(r"[ \t\r\n]*(?:\||\}\})", original[span["end"] :])
            is not None
        )
    return (
        not replacement
        and name not in VIDEO_GAMES_BANNER_PARAMETERS
        and span["text"].startswith("|")
    )


def _valid_banner_edits(value: dict, original: str) -> bool:
    """Require ordered edit spans inside any ranked banner slots.

    Returns:
        Whether the edits fit the checked banner source.
    """
    if "banner_parameter_edits" not in value:
        return True
    edits = value["banner_parameter_edits"]
    if not (
        isinstance(edits, list)
        and 0 < len(edits) <= _MAX_REPAIR_BANNERS
        and all(_valid_banner_edit(edit, original) for edit in edits)
    ):
        return False
    spans = [edit["span"] for edit in edits]
    if any(left["end"] > right["start"] for left, right in pairwise(spans)):
        return False
    if "banner_order" not in value:
        return (
            value["history_template"] is None
            and not value["legacy_dyk_templates"]
            and not value.get("legacy_itn_templates")
            and not value["parameters"]
            and not value["obsolete_parameters"]
        )
    return all(
        any(
            banner["start"] <= span["start"] < span["end"] <= banner["end"]
            for banner in value["banner_order"]
        )
        for span in spans
    )


def valid_repair_input(value: object) -> bool:
    """Validate one prepared lead repair without reading source formats.

    Args:
        value: Untrusted exact-source record prepared by the collector.

    Returns:
        Whether source guards, spans and bounded literal facts agree.
    """
    if not isinstance(value, dict) or set(value) - {
        "banner_parameter_edits",
        "legacy_itn_templates",
    } not in (
        _REPAIR_FIELDS,
        _REPAIR_FIELDS | {"history_insertion"},
        _REPAIR_FIELDS | {"banner_order", "history_order"},
        _REPAIR_FIELDS
        | {"history_insertion", "banner_order", "history_order"},
        _REPAIR_FIELDS
        | {
            "history_insertion",
            "banner_order",
            "history_order",
            "archive_start",
        },
    ):
        return False
    archive_start = value.get("archive_start")
    try:
        original = value["original_text"]
        history, legacy, itn = (
            value["history_template"],
            value["legacy_dyk_templates"],
            value.get("legacy_itn_templates", []),
        )
        if not (
            _repair_text(original)
            and _repair_banner_order(value, original)
            and _valid_banner_edits(value, original)
            and _text(value["title"])
            and _timestamp(value["timestamp"])
            and all(
                type(value[key]) is int and 0 < value[key] < 2**63
                for key in ("page_id", "talk_page_id", "revision_id")
            )
            and (history is None or _repair_span(history, original))
            and isinstance(legacy, list)
            and isinstance(itn, list)
            and len(legacy) + len(itn) <= _MAX_LEGACY_DYK_TEMPLATES
            and all(_repair_span(span, original) for span in [*legacy, *itn])
            and isinstance(value["parameters"], dict)
            and isinstance(value["obsolete_parameters"], list)
            and _valid_homepage_details({
                "kind": "homepage_history",
                "suggested_parameters": value["parameters"],
                "obsolete_parameters": value["obsolete_parameters"],
                "article_history_present": history is not None,
            })
        ):
            return False
        spans = sorted(
            [
                *value.get("banner_order", []),
                *legacy,
                *itn,
                *([history] if history is not None else []),
            ],
            key=itemgetter("start"),
        )
        insertion = value.get("history_insertion")
        return (
            (
                (insertion is None and "history_insertion" not in value)
                or (
                    type(insertion) is int
                    and 0 <= insertion <= len(original)
                    and not any(
                        span["start"] < insertion < span["end"]
                        for span in spans
                    )
                )
            )
            and (
                "archive_start" not in value
                or (
                    type(archive_start) is int
                    and 0 <= insertion <= archive_start < len(original)
                    and all(
                        not span["start"] <= archive_start < span["end"]
                        for span in spans
                    )
                )
            )
            and all(
                left["end"] <= right["start"]
                for left, right in pairwise(spans)
            )
            and isinstance(value["id"], str)
            and re.fullmatch(r"[0-9a-f]{64}", value["id"]) is not None
            and value["id"] == repair_identity(value)
            and bool(
                value["parameters"]
                or value["obsolete_parameters"]
                or legacy
                or itn
                or value.get("banner_parameter_edits"),
            )
        )
    except KeyError, TypeError, ValueError, AttributeError, OverflowError:
        return False


def _valid_repair_output(value: object, original: str) -> bool:
    """Validate one complete projected lead without redoing projection.

    Returns:
        Whether bounded finished source differs from its base.
    """
    return (
        isinstance(value, dict)
        and set(value) == {"text", "edit_summary"}
        and _repair_text(value["text"])
        and bool(value["text"].strip())
        and value["text"] != original
        and _text(value["edit_summary"])
        and len(value["edit_summary"].encode()) <= _MAX_EDIT_SUMMARY_BYTES
    )


def _valid_repair_maps(result: dict) -> bool:
    """Bind optional repair maps and finding links to one checked head.

    Returns:
        Whether bounded source and output maps preserve identity.
    """
    inputs = result.get("repair_inputs", {})
    outputs = result.get("section0_repairs", {})
    if not (
        isinstance(inputs, dict)
        and isinstance(outputs, dict)
        and len(inputs) <= MAX_REPAIR_INPUTS
        and set(outputs) <= set(inputs)
        and all(
            isinstance(row, dict)
            and key == row.get("id")
            and valid_repair_input(row)
            for key, row in inputs.items()
        )
        and len(json.dumps(inputs, ensure_ascii=False).encode())
        <= MAX_REPAIR_INPUT_BYTES
        and all(
            _valid_repair_output(row, inputs[key]["original_text"])
            for key, row in outputs.items()
        )
        and len(json.dumps([inputs, outputs], ensure_ascii=False).encode())
        <= 2 * MAX_REPAIR_INPUT_BYTES
    ):
        return False
    for item in result.get("items", []):
        key = item.get("repair_id")
        if key is None:
            continue
        record = inputs.get(key)
        if record is None:
            return False
        if item["kind"] == "banner_parameters" and not record.get(
            "banner_parameter_edits",
        ):
            return False
        if (
            item["kind"] not in {"homepage_history", "banner_parameters"}
            or item["page_id"] != record["page_id"]
            or item["checked_title"] != record["title"]
            or item["checked_revision"] != record["revision_id"]
            or item["checked_timestamp"] != record["timestamp"]
        ):
            return False
    return True


def review_repair(result: dict, repair_id: str) -> dict | None:
    """Resolve one ready repair without source reads or projection.

    Args:
        result: Consistency observations already validated as a whole.
        repair_id: Digest of the exact saved repair plan.

    Returns:
        Complete projected lead and original source guards, or none.
        Only the selected source and output records are validated.
    """
    if (
        not isinstance(repair_id, str)
        or re.fullmatch(
            r"[0-9a-f]{64}",
            repair_id,
        )
        is None
    ):
        return None
    inputs, outputs = (
        result.get("repair_inputs", {}),
        result.get("section0_repairs", {}),
    )
    if not isinstance(inputs, dict) or not isinstance(outputs, dict):
        return None
    record, projected = inputs.get(repair_id), outputs.get(repair_id)
    if (
        not valid_repair_input(record)
        or record["id"] != repair_id
        or not _valid_repair_output(projected, record["original_text"])
    ):
        return None
    return {
        "id": repair_id,
        "title": record["title"],
        "revision_id": record["revision_id"],
        "timestamp": record["timestamp"],
        "talk_page_id": record["talk_page_id"],
        "original_text": record["original_text"],
        "text": projected["text"],
        "edit_summary": projected["edit_summary"],
    }


def current_history_checks(result: dict) -> dict:
    """Withhold old history plans that include recent deaths.

    Args:
        result: Validated compact or full consistency results.

    Returns:
        The saved results with each affected article's combined
        history plan retired until the collector can recompute it.
        Independent pages remain available during the transition.
    """
    affected = {
        row["page_id"]
        for row in result["items"]
        if row["kind"] == "homepage_history"
        and (
            row["source_title"] == RECENT_DEATHS
            or any(
                proof["source_title"] == RECENT_DEATHS
                for proof in row.get("appearance_history") or ()
            )
        )
    }
    if not affected:
        return result
    stale = {
        key
        for key, plan in result.get("repair_inputs", {}).items()
        if plan["page_id"] in affected
    }
    removed = Counter()
    items = []
    for row in result["items"]:
        if row["kind"] == "homepage_history" and row["page_id"] in affected:
            removed[row["check_id"]] += 1
            continue
        items.append(
            {k: v for k, v in row.items() if k != "repair_id"}
            if row.get("repair_id") in stale
            else row
        )
    return {
        **result,
        "items": items,
        "checks": [
            {
                **check,
                "status": "unavailable",
                "issue_count": max(0, check["issue_count"] - removed[key]),
            }
            if (key := check["check_id"]) in removed
            else check
            for check in result["checks"]
        ],
        "sources": [
            row for row in result["sources"] if row["label"] != RECENT_DEATHS
        ],
        **{
            name: {k: v for k, v in result[name].items() if k not in stale}
            for name in ("repair_inputs", "section0_repairs")
            if name in result
        },
    }


def valid_result(value: object) -> bool:
    """Validate saved consistency results without source reads.

    Args:
        value: Untrusted decoded report payload.

    Returns:
        Whether findings and independent check outcomes are bounded.
    """
    if not isinstance(value, dict):
        return False
    try:
        items, checks, sources = (
            value.get(key) for key in ("items", "checks", "sources")
        )
        return (
            type(value.get("schema")) is int
            and value["schema"] == 1
            and value.get("wiki") == "zhwiki"
            and value.get("project") == "电子游戏"
            and _timestamp(value.get("checked_at"))
            and isinstance(items, list)
            and len(items) <= _MAX_ITEMS
            and all(_valid_issue(row) for row in items)
            and _valid_repair_maps(value)
            and len({row["id"] for row in items}) == len(items)
            and isinstance(checks, list)
            and len(checks) <= _MAX_CHECKS
            and all(
                isinstance(check, dict)
                and _text(check.get("check_id"))
                and check.get("status")
                in {
                    "complete",
                    "unavailable",
                    "unsupported",
                }
                and all(
                    type(check.get(key)) is int and check[key] >= 0
                    for key in ("checked_count", "issue_count")
                )
                for check in checks
            )
            and isinstance(sources, list)
            and len(sources) <= _MAX_ITEMS
            and all(
                isinstance(source, dict)
                and _text(source.get("label"))
                and _url(source.get("url"))
                for source in sources
            )
        )
    except KeyError, TypeError, ValueError, AttributeError, OverflowError:
        return False
