"""Prepare verified Article history parameters without editing a wiki.

Pass the exact checked talk text, verified template aliases and complete
homepage observations. Retain populated slots and fill companions for
the same observed date. FA/GA use the latest active date and retain
earlier dates in a date-only comment in the same field.
DYK, ITN and OTD use numbered slots. Article history/config 92259335,
DYKtalk 83226002 and DYKEntry/archive 88772603. Hooks come from
historical display text or an unambiguously dated archived discussion.
"""

from __future__ import annotations

import datetime as dt
import re
from bisect import bisect_left
from dataclasses import dataclass, field, replace
from functools import cache
from operator import itemgetter
from typing import TYPE_CHECKING

import mwparserfromhell
from mwparserfromhell.nodes import Comment, Tag, Template, Text, Wikilink
from opencc import OpenCC
from pywikibot import Page
from pywikibot.exceptions import InvalidTitleError
from pywikibot.site import Namespace

from data.consistency import (
    ELECTRONIC_GAMES_BANNER,
    VIDEO_GAMES_BANNER,
    VIDEO_GAMES_BANNER_PARAMETERS,
)
from shared.support.dates import parse_complete_date, parse_date
from shared.support.wikitext import clean_value
from tasks.zhwiki import article_history, article_milestones, homepage

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

    from mwparserfromhell.nodes.extras import Parameter
    from mwparserfromhell.wikicode import Wikicode
    from pywikibot.site import BaseSite

_FIELDS = ("maindateFA", "maindateGA", "itndate", "dykdate", "otddate")
_COMPANIONS = {"itn": ("link",), "dyk": ("entry",), "otd": ("oldid", "link")}
_QUOTED_TAGS = {
    "nowiki",
    "pre",
    "source",
    "syntaxhighlight",
    "code",
    "ref",
    "gallery",
    "math",
    "templatedata",
    "blockquote",
    "q",
}
# Wikipedia:讨论页版面布局 revision 95581636 (2026-11-14).
# The collector resolves redirects and script variants for these roots.
_HISTORY_BANNER_RANK = 80
_PROJECT_BANNER_RANK = 90
_CATEGORY_RANK = 180
_MAX_LAYOUT_SPANS = 256
_BANNER_SHELL = "WikiProject banner shell"
HISTORY_BANNER_TEMPLATES = {
    **dict.fromkeys(
        (
            "Featured article candidates",
            "Featured article review",
            "Featured list candidates",
            "GA nominee",
            "GA reassessment",
            "Peer review",
            "DYK Invite",
        ),
        10,
    ),
    **dict.fromkeys(("跳至討論", "跳至頁尾"), 20),
    "討論頁重定向": 30,
    "Talk header": 40,
    **dict.fromkeys(
        ("Notice", "高風險主題/討論頁通告", "BLP others", "BLP"),
        50,
    ),
    **dict.fromkeys(("COI editnotice", "Warning"), 60),
    **dict.fromkeys(
        (
            "Censor",
            "Controversial",
            "Controversial-issues",
            "FAQ",
            "Not a forum",
            "Not-fansite",
            "Policy-civil",
            "NoteTA",
        ),
        70,
    ),
    **dict.fromkeys(
        ("Old vfd multi", "Old moves", "Old peer review", "ITN talk"),
        _HISTORY_BANNER_RANK,
    ),
    **dict.fromkeys((f"DC{edition}/talk" for edition in range(8, 25)), 81),
    "WikiProject Biography": _PROJECT_BANNER_RANK - 1,
    **dict.fromkeys(
        (_BANNER_SHELL, VIDEO_GAMES_BANNER),
        _PROJECT_BANNER_RANK,
    ),
    "Unregistered CGroup": _PROJECT_BANNER_RANK + 1,
    **dict.fromkeys(("Image requested", "Infobox requested"), 100),
    **dict.fromkeys(("Connected contributor", "Press", "High traffic"), 110),
    **dict.fromkeys(("Refideas", "To do", "Consensus"), 120),
    "Reliable sources for medical articles": 130,
    **dict.fromkeys(
        (
            "Copied",
            "ConfirmationVRT",
            "VRT-talk",
            "Split article",
            "Merged-from",
            "Merged-to",
            "Translated page",
        ),
        140,
    ),
    "Section sizes": 150,
    **dict.fromkeys(
        (
            "Archive box",
            "Archive box collapsible",
            "Archives",
            "Archive auto search",
            "Talk archive",
        ),
        170,
    ),
}
_MAX_OLDID = 2**63 - 1
_MAX_OLDID_DIGITS = len(str(_MAX_OLDID))
_DATE_SEPARATOR = r"[,\uff0c\u3001;\uff1b]"
_LITERAL_DATE = re.compile(
    r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{4}年\s*\d{1,2}月\s*\d{1,2}日)",
)


@dataclass(frozen=True, slots=True)
class HomepageAppearance:
    """Carry a proven appearance and independently known companions.

    Attributes:
        field: Verified base date parameter for this appearance kind.
        date: Complete actual display day.
        entry: Historical DYK question, retaining nested wikitext.
        article_revision: Actual article revision, not a source oldid.
        link: Proven local display or discussion link, when supplied.
    """

    field: str
    date: dt.date
    entry: str | None = None
    article_revision: int | None = None
    link: str | None = None

    def __post_init__(self) -> None:
        """Require a supported field and a complete date.

        Raises:
            ValueError: The date field or complete day is unsupported.
        """
        if self.field not in _FIELDS or type(self.date) is not dt.date:
            message = "Homepage appearances require a verified field and day."
            raise ValueError(message)


class AmbiguousArticleHistoryError(ValueError):
    """Withhold changes when more than one active history call exists.

    Attributes:
        template_count: Exact number of active destination templates.
        talk_appearances: Actual dated facts from those calls and any
            parsed legacy notices, retained without selecting a target.
    """

    def __init__(
        self,
        template_count: int,
        talk_appearances: tuple[HomepageAppearance, ...],
    ) -> None:
        """Retain observed facts without preparing parameter updates.

        Args:
            template_count: Actual number of active history calls.
            talk_appearances: Dated current metadata, not suggestions.
        """
        super().__init__(
            "Multiple active Article history templates are ambiguous.",
        )
        self.template_count = template_count
        self.talk_appearances = talk_appearances


@dataclass(frozen=True, slots=True)
class HomepageSuggestions:
    """Retain parameter changes, proofs and conversion facts.

    Attributes:
        parameters: Ordered values requiring insertion or correction.
        article_history_present: Whether an active history call exists.
        legacy_dyk_template_count: Exact active standalone DYK count.
        removable_dyk_template_count: Count safe to remove,
            or zero when legacy evidence could not be preserved safely.
        parameter_appearances: Observation for each suggested key.
        legacy_appearances: Dates and hooks read from legacy calls.
        talk_appearances: Actual dated history slots and legacy calls,
            excluding generated suggestions and external source facts.
        obsolete_parameters: Old unnumbered keys copied completely to
            a numbered group, safe to remove when applying the update.
        removable_itn_template_count: Standalone ITN notices fully
            represented by the resulting Article history.
        copied_parameters: Numbered fields carrying existing old values.
    """

    parameters: dict[str, str]
    article_history_present: bool
    legacy_dyk_template_count: int = 0
    removable_dyk_template_count: int = 0
    parameter_appearances: dict[str, HomepageAppearance] = field(
        default_factory=dict,
    )
    legacy_appearances: tuple[HomepageAppearance, ...] = ()
    talk_appearances: tuple[HomepageAppearance, ...] = ()
    obsolete_parameters: tuple[str, ...] = ()
    removable_itn_template_count: int = 0
    copied_parameters: tuple[str, ...] = ()


def _active_code(text: str) -> Wikicode:
    """Remove inert quoted source and comments from a detached parse.

    Returns:
        Active wikitext without changing the caller's original text.
    """
    code = mwparserfromhell.parse(text)
    for comment in reversed(code.filter_comments(recursive=True)):
        code.remove(comment, recursive=True)
    for tag in reversed(code.filter_tags(recursive=True)):
        if str(tag.tag).strip().casefold() in _QUOTED_TAGS:
            code.remove(tag, recursive=True)
    return code


def _matching_templates(
    code: Wikicode,
    aliases: Iterable[str],
    site: BaseSite,
) -> list[Template]:
    """Select calls only through caller-verified template identities.

    Returns:
        Matching active template calls in source order.
    """
    names = {_template_identity(name, site) for name in aliases} - {None}
    return [
        template
        for template in _active_templates(code)
        if not str(template.name)
        .strip()
        .startswith(("#", "subst:", "safesubst:"))
        and _template_identity(str(template.name), site) in names
    ]


def _template_identity(value: str, site: BaseSite) -> str | None:
    """Compare local aliases without resolving foreign-wiki prefixes.

    Returns:
        A normalized literal title, or none for another namespace.
    """
    original = value.strip()
    literal = original.lstrip(" :")
    prefix, separator, suffix = literal.partition(":")
    namespace = site.namespaces.lookup_name(prefix) if separator else None
    if namespace == Namespace.TEMPLATE:
        literal = suffix.strip()
    elif namespace is not None or original.startswith(":"):
        return None
    try:
        return Page(site, "::" + literal).title(with_section=False)
    except InvalidTitleError:
        return None


def _active_templates(code: Wikicode) -> Iterator[Template]:
    """Walk active calls while preserving their parameter markup.

    Yields:
        Template calls outside comments and quoted source contexts.
    """
    for node in code.nodes:
        if isinstance(node, Template):
            yield node
            for parameter in node.params:
                yield from _active_templates(parameter.value)
        elif (
            isinstance(node, Tag)
            and str(node.tag).strip().casefold() not in _QUOTED_TAGS
            and node.contents is not None
        ):
            yield from _active_templates(node.contents)


def _parameters(template: Template | None) -> dict[str, str]:
    """Read effective last values while retaining hook markup.

    Returns:
        Exact stripped values, including all populated companion fields.
    """
    return (
        {
            str(item.name).strip(): str(item.value).strip()
            for item in template.params
        }
        if template is not None
        else {}
    )


def _require_site(site: BaseSite) -> None:
    """Keep Chinese template semantics within their verified wiki.

    Raises:
        ValueError: The caller supplied another wiki's title rules.
    """
    if site.dbName() != "zhwiki":
        message = "Homepage parameter suggestions require zhwiki."
        raise ValueError(message)


def _date(value: str | None) -> dt.date | None:
    """Read one complete date while rejecting ambiguous date lists.

    Returns:
        One complete date, or none without a supported observation.
    """
    text = clean_value(value)
    if (
        not text
        or len(re.findall(r"\d{4}(?:-|年)\d{1,2}(?:-|月)\d{1,2}", text)) > 1
    ):
        return None
    return parse_complete_date(text)


def _homepage_value(value: str | None) -> tuple[tuple[dt.date, ...], bool]:
    """Read declared dates and whether formatting can preserve all text.

    Only literal dates in top-level comments establish older displays.
    Editorial comments remain untouched, while their active date can
    still establish an appearance. Unsupported active components retain
    the previous all-or-nothing date-list semantics.

    Returns:
        Distinct dates and whether the whole value is safe to format.
    """
    code = mwparserfromhell.parse(value or "")
    historical: set[dt.date] = set()
    safe = True
    for comment in code.filter_comments(recursive=False):
        text = str(comment.contents).strip()
        parts = re.split(_DATE_SEPARATOR, text)
        if parts and not parts[-1].strip():
            parts.pop()
        dates = [
            _date(part) if _LITERAL_DATE.fullmatch(part.strip()) else None
            for part in parts
        ]
        if dates and all(dates):
            historical.update(day for day in dates if day is not None)
        else:
            safe = False
        code.remove(comment, recursive=False)
    text = clean_value(str(code))
    parts = re.split(_DATE_SEPARATOR, text) if text else []
    dates = [_date(part) for part in parts]
    if not all(dates):
        return (), False
    safe = safe and all(
        _LITERAL_DATE.fullmatch(part.strip()) for part in parts
    )
    safe = safe and str(code).strip() == (text or "")
    return tuple(sorted(historical.union(day for day in dates if day))), safe


def homepage_dates(value: str | None) -> tuple[dt.date, ...]:
    """Read display dates from legacy lists and date-only comments.

    Args:
        value: One FA/GA history field, potentially containing repeats.

    Returns:
        Distinct dates in chronological order. Editorial comments do
        not establish dates. Unsupported active list components return
        no dates, preserving the original manual text during updates.
    """
    return _homepage_value(value)[0]


def _homepage_suggestion(
    value: str | None,
    observations: Sequence[HomepageAppearance],
    name: str,
) -> tuple[str, HomepageAppearance] | None:
    """Keep one template-supported active date and all earlier facts.

    Returns:
        A changed complete value and its latest known appearance, or
        none when the value is already correct or cannot be preserved.
    """
    current, safe = _homepage_value(value)
    wanted = sorted({*current, *(item.date for item in observations)})
    if not safe or not wanted:
        return None
    latest = wanted[-1]
    formatted = latest.isoformat()
    if len(wanted) > 1:
        older = ", ".join(day.isoformat() for day in wanted[:-1])
        formatted = f"<!-- {older}, --> {formatted}"
    if set(current) == set(wanted) and (
        len(wanted) == 1
        or (value or "").strip()
        in {
            formatted,
            formatted.replace(", --> ", " --> ", 1),
        }
    ):
        return None
    proof = next(
        (item for item in observations if item.date == latest),
        HomepageAppearance(name, latest),
    )
    return formatted, proof


def _companions(appearance: HomepageAppearance) -> dict[str, str]:
    """Retain only supplied, safe values supported by the notice kind.

    Returns:
        Known companions without placeholders for unknown facts.
    """
    values = {}
    if appearance.field == "dykdate" and appearance.entry:
        values["entry"] = appearance.entry.strip()
    if appearance.field in {"itndate", "otddate"} and appearance.link:
        link = appearance.link.strip()
        if link and not re.search(r"[\x00-\x1f\x7f\[\]{}|]|://", link):
            values["link"] = link
    oldid = appearance.article_revision
    if (
        appearance.field == "otddate"
        and type(oldid) is int
        and 0 < oldid <= _MAX_OLDID
    ):
        values["oldid"] = str(oldid)
    return values


def _notice_slots(
    parameters: Mapping[str, str],
    prefix: str,
) -> dict[str, dict[str, str]]:
    """Reserve every populated notice slot, including incomplete ones.

    Returns:
        Slot suffixes mapped to their existing fields.
    """
    slots: dict[str, dict[str, str]] = {}
    for name, value in parameters.items():
        match = re.fullmatch(
            re.escape(prefix) + r"([1-9]\d*)?(date|entry|link|oldid)",
            name,
        )
        if match and value:
            slots.setdefault(match[1] or "", {})[match[2]] = value
    return slots


def _talk_appearances(
    parameters: Mapping[str, str],
) -> tuple[HomepageAppearance, ...]:
    """Read dated current metadata independently of suggested changes.

    Companion-only slots and malformed dates remain with the caller's
    complete talk snapshot; they cannot establish an appearance day.

    Returns:
        Actual scalar and numbered dated facts in their existing order.
    """
    appearances = []
    for name in _FIELDS:
        if name.startswith("maindate"):
            appearances.extend(
                HomepageAppearance(name, day)
                for day in homepage_dates(parameters.get(name))
            )
            continue
        for values in _notice_slots(parameters, name[:-4]).values():
            day = _date(values.get("date"))
            if day is None:
                continue
            oldid = values.get("oldid", "")
            article_revision = (
                int(oldid)
                if oldid.isascii()
                and oldid.isdecimal()
                and len(oldid) <= _MAX_OLDID_DIGITS
                and 0 < int(oldid) <= _MAX_OLDID
                else None
            )
            appearances.append(
                HomepageAppearance(
                    name,
                    day,
                    entry=values.get("entry") if name == "dykdate" else None,
                    article_revision=article_revision
                    if name == "otddate"
                    else None,
                    link=values.get("link")
                    if name in {"itndate", "otddate"}
                    else None,
                ),
            )
    return tuple(appearances)


def _dyk_entries_by_date(
    appearances: Sequence[HomepageAppearance],
) -> dict[dt.date, set[str]]:
    """Group DYK dates and their already known hooks.

    Returns:
        Every known DYK day with a possibly empty set of exact hooks.
    """
    result: dict[dt.date, set[str]] = {}
    for item in appearances:
        if item.field == "dykdate":
            entries = result.setdefault(item.date, set())
            if item.entry:
                entries.add(item.entry)
    return result


def _free_slot(slots: Mapping[str, object]) -> str:
    """Choose an unused slot without shifting existing numbering.

    Returns:
        First free explicit number, independent of an unnumbered slot.
    """
    index = 1
    while str(index) in slots:
        index += 1
    return str(index)


def _migratable_notice(prefix: str, values: Mapping[str, str]) -> bool:
    """Require every populated slot field to have a known destination.

    Returns:
        Whether moving the whole old slot preserves valid companions.
    """
    if not values.keys() <= {"date", *_COMPANIONS[prefix]}:
        return False
    if prefix == "dyk":
        entry = values.get("entry")
        return bool(_LITERAL_DATE.fullmatch(values["date"])) and (
            not entry
            or article_milestones.explicit_question(entry) is not None
        )
    oldid = values.get("oldid")
    return oldid is None or (
        oldid.isascii()
        and oldid.isdecimal()
        and len(oldid) <= _MAX_OLDID_DIGITS
        and 0 < int(oldid) <= _MAX_OLDID
    )


# Keep a notice's migration and its source proof in one transaction.
def _suggestions(  # ruff: ignore[complex-structure, too-many-branches]
    parameters: Mapping[str, str],
    appearances: Sequence[HomepageAppearance],
    *,
    preserve_legacy_dyk: bool,
) -> tuple[
    dict[str, str],
    dict[str, HomepageAppearance],
    tuple[str, ...],
    tuple[str, ...],
]:
    """Prepare updates and associate each with its observation.

    Returns:
        Changes, their proofs, obsolete old fields and exact numbered
        fields receiving copied values during a complete migration.
    """
    result: dict[str, str] = {}
    proofs: dict[str, HomepageAppearance] = {}
    obsolete = []
    copied_parameters = []
    for name in _FIELDS:
        observations = sorted(
            (item for item in appearances if item.field == name),
            key=lambda item: item.date,
        )
        if name.startswith("maindate"):
            suggestion = _homepage_suggestion(
                parameters.get(name),
                observations,
                name,
            )
            if suggestion is not None:
                result[name], proofs[name] = suggestion
            continue
        prefix = name[:-4]
        slots = _notice_slots(parameters, prefix)
        unnumbered = slots.get("", {})
        if name == "dykdate" and (day := _date(unnumbered.get("date"))):
            observations.insert(
                0,
                HomepageAppearance(name, day, entry=unnumbered.get("entry")),
            )
        for appearance in observations:
            matches = [
                number
                for number, values in slots.items()
                if _date(values.get("date")) == appearance.date
            ]
            if len(matches) > 1:
                continue
            suffix = matches[0] if matches else None
            if suffix is None:
                suffix = _free_slot(slots)
                slots[suffix] = {"date": appearance.date.isoformat()}
                key = prefix + suffix + "date"
                result[key] = appearance.date.isoformat()
                proofs[key] = appearance
            values = slots[suffix]
            additions = {
                companion: value
                for companion, value in _companions(appearance).items()
                if not values.get(companion)
            }
            if not suffix and (additions or name == "dykdate"):
                if (
                    name == "dykdate" and preserve_legacy_dyk
                ) or not _migratable_notice(prefix, values):
                    continue
                suffix = _free_slot(slots)
                copied = {
                    **values,
                    **additions,
                    "date": appearance.date.isoformat(),
                }
                for field in ("date", *_COMPANIONS[prefix]):
                    key = prefix + suffix + field
                    if values.get(field):
                        obsolete.append(prefix + field)
                        copied_parameters.append(key)
                    if copied.get(field):
                        result[key] = copied[field]
                        proofs[key] = appearance
                slots[suffix] = copied
                del slots[""]
            else:
                for companion, value in additions.items():
                    key = prefix + suffix + companion
                    values[companion] = result[key] = value
                    proofs[key] = appearance
    return result, proofs, tuple(obsolete), tuple(copied_parameters)


def _legacy_dyk_facts(
    legacy: Sequence[Template],
) -> tuple[list[HomepageAppearance], bool]:
    """Read dated DYKtalk notices before deciding if they can be moved.

    Returns:
        Known legacy appearances and whether every value is understood.
    """
    retained = []
    complete = True
    for template in legacy:
        values = _parameters(template)
        if any(
            str(parameter.value).strip()
            and str(parameter.name).strip() not in {"date", "1", "2", "entry"}
            for parameter in template.params
        ):
            complete = False
        day = _date(values.get("date")) or _date(
            values.get("1", "") + values.get("2", ""),
        )
        if day is None:
            complete = False
            continue
        retained.append(
            HomepageAppearance(
                "dykdate",
                day,
                entry=values.get("entry") or None,
            ),
        )
    return retained, complete


def prepare_history_suggestions(  # ruff: ignore[too-many-arguments]
    talk_text: str,
    appearances: Sequence[HomepageAppearance],
    *,
    aliases: Iterable[str],
    site: BaseSite,
    legacy_dyk_aliases: Iterable[str] = (),
    legacy_itn_aliases: Iterable[str] = (),
    article_title: str | None = None,
    dyk_archive_aliases: Iterable[str] = (),
) -> HomepageSuggestions:
    """Prepare history updates and safe standalone notice conversion.

    Args:
        talk_text: Exact checked talk-page source.
        appearances: Proven homepage facts, including historical hooks.
        aliases: Verified Article history template names.
        site: Existing Chinese wiki title rules.
        legacy_dyk_aliases: Verified standalone DYKtalk aliases.
        legacy_itn_aliases: Verified standalone ITNtalk aliases.
        article_title: Current subject title for an inline DYK archive.
        dyk_archive_aliases: Source-verified DYKEntry/archive names.

    Returns:
        Suggested values and exact active legacy counts. Removal is
        suggested only if all populated legacy fields are understood
        and their dates and companions are preserved successfully.

    Raises:
        AmbiguousArticleHistoryError: Multiple active history calls
            prevent selecting a safe destination.
    """
    _require_site(site)
    code = mwparserfromhell.parse(talk_text)
    histories = _matching_templates(code, aliases, site)
    legacy = _matching_templates(code, legacy_dyk_aliases, site)
    retained, complete = _legacy_dyk_facts(legacy)
    if len(histories) > 1:
        raise AmbiguousArticleHistoryError(
            len(histories),
            (
                *(
                    appearance
                    for history in histories
                    for appearance in _talk_appearances(_parameters(history))
                ),
                *retained,
            ),
        )
    history = histories[0] if histories else None
    existing = _parameters(history)
    talk_appearances = (*_talk_appearances(existing), *retained)
    hooks_by_day = _dyk_entries_by_date(talk_appearances)
    complete = complete and all(
        len(hooks) <= 1 for hooks in hooks_by_day.values()
    )
    archived = _dated_archive_hooks(
        code,
        (*talk_appearances, *appearances),
        title=article_title,
        aliases=dyk_archive_aliases,
        site=site,
    )
    if archived:
        talk_appearances = tuple(
            replace(item, entry=archived[item.date].entry)
            if item.field == "dykdate"
            and item.date in archived
            and not item.entry
            else item
            for item in talk_appearances
        )
    changes, proofs, obsolete, copied = _suggestions(
        existing,
        [*retained, *appearances, *archived.values()],
        preserve_legacy_dyk=_preserve_legacy_dyk(
            history,
            existing.get("dykdate"),
            hooks_by_day,
        ),
    )
    converted = _notice_slots({**existing, **changes}, "dyk")
    complete = complete and all(
        any(
            _date(values.get("date")) == appearance.date
            and (
                not appearance.entry or values.get("entry") == appearance.entry
            )
            for values in converted.values()
        )
        for appearance in retained
    )
    return HomepageSuggestions(
        changes,
        bool(histories),
        len(legacy),
        len(legacy) if complete else 0,
        proofs,
        tuple(retained),
        talk_appearances,
        obsolete,
        len(
            _converted_itn_templates(
                code,
                {**existing, **changes},
                legacy_itn_aliases,
                site,
            ),
        ),
        copied,
    )


def _preserve_legacy_dyk(
    history: Template | None,
    date_value: str | None,
    hooks_by_day: Mapping[dt.date, set[str]],
) -> bool:
    """Protect duplicate or conflicting legacy DYK fields.

    Returns:
        Whether a legacy move would risk discarding competing evidence.
    """
    if history is None:
        return False
    names = [str(parameter.name).strip() for parameter in history.params]
    day = _date(date_value)
    return any(names.count(name) > 1 for name in ("dykdate", "dykentry")) or (
        day is not None and len(hooks_by_day.get(day, ())) > 1
    )


def _converted_itn_templates(
    code: Wikicode,
    parameters: dict[str, str],
    aliases: Iterable[str],
    site: BaseSite,
) -> list[Template]:
    """Select lead notices whose dates and oldids survive in history.

    Returns:
        Exact top-level templates safe to remove from the checked lead.
    """
    sections = code.get_sections(include_lead=True, flat=True)
    lead = sections[0] if sections else code
    slots = _notice_slots(parameters, "itn")
    active = {
        id(template) for template in _matching_templates(lead, aliases, site)
    }
    return [
        node
        for node in lead.nodes
        if isinstance(node, Template)
        and id(node) in active
        and _itn_notice_preserved(node, slots)
    ]


def _itn_notice_preserved(
    template: Template,
    slots: dict[str, dict[str, str]],
) -> bool:
    """Check that the resulting history preserves a complete notice.

    Returns:
        Whether every unambiguous date and oldid remains represented.
    """
    values = _parameters(template)
    if len(values) != len(template.params) or any(
        not re.fullmatch(r"(?:[1-9]|1[0-2]|(?:date|oldid)[1-6]?)", name)
        for name in values
    ):
        return False
    if any(
        base in values and f"{base}1" in values for base in ("date", "oldid")
    ):
        return False
    if any(
        (f"date{slot}" in values or (slot == 1 and "date" in values))
        and (values.get(str(2 * slot - 1)) or values.get(str(2 * slot)))
        for slot in range(1, 7)
    ):
        return False
    events = article_history.itntalk_events(template, 1)
    recorded = {
        str(event["parameter"]).removeprefix("itntalk1date"): str(
            event["oldid"],
        )
        for event in events
        if event["oldid"]
    }
    if any(
        value and value != recorded.get(name.removeprefix("oldid") or "1")
        for name, value in values.items()
        if name.startswith("oldid")
    ):
        return False
    return bool(events) and all(
        event["date"] is not None
        and any(
            _date(slot.get("date")) == event["date"]
            and (
                event["oldid"] is None
                or slot.get("link", "").lstrip(":").casefold()
                == f"special:permanentlink/{event['oldid']}"
            )
            for slot in slots.values()
        )
        for event in events
    )


def prepare_section0_repair(  # ruff: ignore[too-many-arguments]
    talk_text: str,
    suggestions: HomepageSuggestions,
    *,
    aliases: Iterable[str],
    legacy_dyk_aliases: Iterable[str],
    legacy_itn_aliases: Iterable[str] = (),
    site: BaseSite,
    banner_aliases: Mapping[str, Iterable[str]] | None = None,
) -> dict | None:
    """Bind prepared suggestions to literal targets in the exact lead.

    Args:
        talk_text: Complete checked talk-page source.
        suggestions: Suggestions prepared from that complete source.
        aliases: Source-verified Article history template identities.
        legacy_dyk_aliases: Source-verified standalone DYK identities.
        legacy_itn_aliases: Source-verified standalone ITN identities.
        site: Existing local title rules, without source acquisition.
        banner_aliases: Verified local aliases for the audited banner
            identities, including simplified and traditional variants.

    Returns:
        Exact lead and nonoverlapping top-level target spans, or none
        when targets occur below a heading, are nested, ambiguous, or
        any legacy DYK evidence cannot be preserved. Quoted headings
        remain part of the lead. No fixed wikitext is generated here.
    """
    _require_site(site)
    if (
        suggestions.legacy_dyk_template_count
        != suggestions.removable_dyk_template_count
        or not (
            suggestions.parameters
            or suggestions.obsolete_parameters
            or suggestions.removable_dyk_template_count
            or suggestions.removable_itn_template_count
        )
    ):
        return None
    code = mwparserfromhell.parse(talk_text)
    sections = code.get_sections(include_lead=True, flat=True)
    original = str(sections[0]) if sections else talk_text
    histories = _matching_templates(code, aliases, site)
    legacy = _matching_templates(code, legacy_dyk_aliases, site)
    itn = _converted_itn_templates(
        code,
        {
            **_parameters(histories[0] if histories else None),
            **suggestions.parameters,
        },
        legacy_itn_aliases,
        site,
    )
    if (
        len(histories) != int(suggestions.article_history_present)
        or len(legacy) != suggestions.removable_dyk_template_count
        or len(itn) != suggestions.removable_itn_template_count
    ):
        return None
    wanted = {id(template) for template in [*histories, *legacy, *itn]}
    targets = {}
    offset = 0
    for node in sections[0].nodes if sections else code.nodes:
        text = str(node)
        if id(node) in wanted:
            targets[id(node)] = {
                "start": offset,
                "end": offset + len(text),
                "text": text,
            }
        offset += len(text)
    if set(targets) != wanted:
        return None
    layout = _banner_layout(
        sections[0] if sections else code,
        banner_aliases or {},
        site,
        wanted,
    )
    if layout is None:
        return None
    insertion, banners, history_order, archive_start = layout
    return {
        "history_insertion": insertion,
        "banner_order": banners,
        "history_order": history_order,
        **(
            {"archive_start": archive_start}
            if archive_start is not None
            else {}
        ),
        "original_text": original,
        "history_template": targets[id(histories[0])] if histories else None,
        "legacy_dyk_templates": [targets[id(template)] for template in legacy],
        **(
            {
                "legacy_itn_templates": [
                    targets[id(template)] for template in itn
                ],
            }
            if itn
            else {}
        ),
        "parameters": dict(suggestions.parameters),
        "obsolete_parameters": list(suggestions.obsolete_parameters),
    }


@cache
def _banner_converter() -> OpenCC:
    """Reuse character conversion for mixed-script banner names.

    Returns:
        The simplified-character converter, without source acquisition.
    """
    return OpenCC("t2s")


def _banner_identity(value: str, site: BaseSite) -> str | None:
    """Compare verified banner aliases across mixed Chinese scripts.

    Returns:
        A local identity with traditional characters simplified.
    """
    identity = _template_identity(value, site)
    return _banner_converter().convert(identity) if identity else None


def _parameter_positions(
    template: Template,
    offset: int,
) -> Iterator[tuple[Parameter, int, int]]:
    """Yield each parameter and the offsets of its pipe and value."""
    cursor = offset + len("{{") + len(str(template.name))
    for parameter in template.params:
        value_start = cursor + 1
        if parameter.showkey:
            value_start += len(str(parameter.name)) + 1
        yield parameter, cursor, value_start
        cursor = value_start + len(str(parameter.value))


def _lead_project_banners(
    code: Wikicode,
    site: BaseSite,
    aliases: Mapping[str, Iterable[str]],
) -> Iterator[tuple[Template, int]]:
    """Yield literal project banners in the lead or a banner shell."""
    names, shells = (
        {
            _banner_identity(alias, site)
            for alias in (name, *aliases.get(name, ()))
        }
        - {None}
        for name in (VIDEO_GAMES_BANNER, _BANNER_SHELL)
    )
    names.add(ELECTRONIC_GAMES_BANNER)
    offset = 0
    for node in code.nodes:
        if isinstance(node, Template):
            identity = _banner_identity(str(node.name), site)
            if identity in names:
                yield node, offset
            elif identity in shells and node.has("1"):
                content = node.get("1")
                child_offset = next(
                    start
                    for parameter, _, start in _parameter_positions(
                        node,
                        offset,
                    )
                    if parameter is content
                )
                for child in content.value.nodes:
                    if (
                        isinstance(child, Template)
                        and _banner_identity(str(child.name), site) in names
                    ):
                        yield child, child_offset
                    child_offset += len(str(child))
        offset += len(str(node))


def _project_parameter_edits(
    template: Template,
    offset: int,
    original: str,
) -> Iterator[dict]:
    """Identify unused arguments and the effective Genshin alias.

    Yields:
        Exact text edits in source order.
    """
    parameters = [
        (
            parameter,
            start,
            value_start,
            str(parameter.name).strip()
            if all(isinstance(node, Text) for node in parameter.name.nodes)
            else None,
        )
        for parameter, start, value_start in _parameter_positions(
            template,
            offset,
        )
    ]
    names = {name for _, _, _, name in parameters}
    migrate_alias = "MiHoYo" not in names and None not in names
    effective_alias = (
        next(
            (
                parameter
                for parameter, _, _, name in reversed(parameters)
                if name == "Genshin"
            ),
            None,
        )
        if migrate_alias
        else None
    )
    for parameter, parameter_start, value_start, name in parameters:
        if name is None or name in VIDEO_GAMES_BANNER_PARAMETERS:
            continue
        if name == "Genshin" and None in names and "MiHoYo" not in names:
            continue
        start = parameter_start
        end = value_start + len(str(parameter.value))
        replacement = ""
        if parameter is effective_alias:
            raw_name = str(parameter.name)
            start += 1 + len(raw_name) - len(raw_name.lstrip())
            end = start + len(name)
            replacement = "MiHoYo"
        yield {
            "span": {"start": start, "end": end, "text": original[start:end]},
            "name": name,
            "replacement": replacement,
        }


def _project_name_edit(template: Template, offset: int) -> dict | None:
    """Select only the misspelled literal name within one template call.

    Returns:
        A name-only edit preserving the namespace and all arguments.
    """
    if not all(isinstance(node, Text) for node in template.name.nodes):
        return None
    name = str(template.name)
    local = name.rsplit(":", maxsplit=1)[-1]
    literal = local.strip()
    start = offset + len("{{") + len(name) - len(local.lstrip())
    return {
        "span": {"start": start, "end": start + len(literal), "text": literal},
        "name": ELECTRONIC_GAMES_BANNER,
        "replacement": VIDEO_GAMES_BANNER,
    }


def prepare_banner_parameter_repair(
    talk_text: str,
    *,
    site: BaseSite,
    aliases: Mapping[str, Iterable[str]],
) -> dict | None:
    """Bind Video games banner repairs to exact section-zero spans.

    Only literal banner calls and direct children of the banner shell
    can supply changes. A misspelled name is renamed only when it is the
    sole matching project banner, preserving its original parameters.

    Returns:
        A checked banner-only plan, or none when no changes apply.
    """
    _require_site(site)
    code = mwparserfromhell.parse(talk_text)
    sections = code.get_sections(include_lead=True, flat=True)
    lead = sections[0] if sections else code
    original = str(lead)
    banners = list(_lead_project_banners(lead, site, aliases))
    edits = []
    for template, offset in banners:
        if (
            _banner_identity(str(template.name), site)
            == ELECTRONIC_GAMES_BANNER
        ):
            if len(banners) == 1 and (
                rename := _project_name_edit(template, offset)
            ):
                edits.append(rename)
        else:
            edits.extend(_project_parameter_edits(template, offset, original))
    if not edits:
        return None
    return {
        "original_text": original,
        "history_template": None,
        "legacy_dyk_templates": [],
        "parameters": {},
        "obsolete_parameters": [],
        "banner_parameter_edits": edits,
    }


def _banner_layout(
    code: Wikicode,
    aliases: Mapping[str, Iterable[str]],
    site: BaseSite,
    excluded: set[int],
) -> tuple[int, list[dict], int, int | None] | None:
    """Order recognized top-level slots using the Chinese layout guide.

    Only verified banner aliases, literal WikiProject names and manual
    categories participate. Unknown templates, prose and comments keep
    their source slots. Equal-ranked banners retain their source order.

    Returns:
        An insertion boundary, desired literal span order and history
        position, or none when the bounded layout would be exceeded.
    """
    identities = {
        _banner_identity(alias, site): position
        for name, position in HISTORY_BANNER_TEMPLATES.items()
        for alias in (name, *aliases.get(name, ()))
    }
    archive_aliases = {
        _banner_identity(name, site)
        for name in ("DYKEntry/archive", *aliases.get("DYKEntry/archive", ()))
    } - {None}
    ranked = []
    insertion = offset = 0
    archive_start = None
    leading = True
    for node in code.nodes:
        text = str(node)
        end = offset + len(text)
        if (
            archive_start is None
            and isinstance(node, Template)
            and _banner_identity(str(node.name), site) in archive_aliases
        ):
            archive_start = offset
        if isinstance(node, Comment) or (
            isinstance(node, Text) and not text.strip()
        ):
            if leading:
                insertion = end
        else:
            leading = False
        rank = (
            None
            if id(node) in excluded
            else _banner_rank(node, identities, site)
        )
        if rank is not None:
            ranked.append((rank, {"start": offset, "end": end, "text": text}))
        offset = end
    if len(ranked) > _MAX_LAYOUT_SPANS:
        return None
    ranked.sort(key=itemgetter(0))
    history_order = sum(rank <= _HISTORY_BANNER_RANK for rank, _span in ranked)
    return (
        insertion,
        [span for _rank, span in ranked],
        history_order,
        archive_start,
    )


def _banner_rank(
    node: object,
    identities: Mapping[str | None, int],
    site: BaseSite,
) -> int | None:
    """Classify a literal top-level banner or manual category.

    Returns:
        Its local guideline rank, or none for an unknown source node.
    """
    if isinstance(node, Template):
        identity = _banner_identity(str(node.name), site)
        rank = identities.get(identity)
        if rank is not None:
            return rank
        if identity and identity.startswith("WikiProject "):
            return _PROJECT_BANNER_RANK
    elif isinstance(node, Wikilink):
        title = str(node.title).strip()
        if not title.startswith(":"):
            try:
                if Page(site, title).namespace() == Namespace.CATEGORY:
                    return _CATEGORY_RANK
            except InvalidTitleError:
                pass
    return None


def extract_dyk_archive_entry(
    source_text: str,
    *,
    title: str,
    aliases: Iterable[str],
    site: BaseSite,
) -> str | None:
    """Read one subject's raw question from verified DYK archives.

    Args:
        source_text: Already observed discussion/archive source text.
        title: Explicit article identity required in the archive call.
        aliases: Verified DYKEntry/archive template names.
        site: Existing local title rules, without source acquisition.

    Returns:
        One unambiguous nonfailed question, preserving nested wikitext.
        No display day is inferred from nomination timestamps.
    """
    _require_site(site)
    hooks = {
        question
        for question, _ in _archived_dyk_rounds(
            mwparserfromhell.parse(source_text),
            title=title,
            aliases=aliases,
            site=site,
        )
    }
    return next(iter(hooks)) if len(hooks) == 1 else None


def _dyk_epoch_day(value: str) -> dt.date | None:
    """Read a literal nomination or result epoch as a UTC day.

    Returns:
        The round's UTC day, or none when no valid epoch was supplied.
    """
    return (
        parse_date("@" + value)
        if re.fullmatch(r"[1-9][0-9]{0,11}", value)
        else None
    )


def _dyk_round_day(values: Mapping[str, str], result: str) -> dt.date | None:
    """Read the archived nomination's latest known timing evidence.

    The archived success format places the result marker in ``result``
    and the bot's hash and epoch in the next two positional parameters.

    Returns:
        The result day when known, otherwise the nomination day.
    """
    nomination = _dyk_epoch_day(values.get("timestamp", ""))
    resolved = (
        _dyk_epoch_day(values.get("2", ""))
        if result in {"+", "^"} and values.get("1")
        else None
    )
    if (
        nomination is not None
        and resolved is not None
        and resolved < nomination
    ):
        return None
    return resolved or nomination


def _archived_dyk_rounds(
    code: Wikicode,
    *,
    title: str,
    aliases: Iterable[str],
    site: BaseSite,
) -> set[tuple[str, dt.date | None]]:
    """Collect active matching archive questions and their round dates.

    Returns:
        Distinct raw questions with optional nomination or result days.
    """
    try:
        wanted = Page(site, "::" + title.lstrip(" :")).title(
            with_section=False,
        )
    except InvalidTitleError:
        return set()
    rounds = set()
    for template in _matching_templates(code, aliases, site):
        values = _parameters(template)
        result = clean_value(values.get("result")) or ""
        if result in {"-", "!"}:
            continue
        try:
            subject = Page(site, "::" + values.get("article", "")).title(
                with_section=False,
            )
        except InvalidTitleError:
            continue
        question = article_milestones.explicit_question(
            values.get("question", ""),
        )
        if (
            subject == wanted
            and question
            and str(_active_code(question)).strip()
        ):
            rounds.add((question, _dyk_round_day(values, result)))
    return rounds


def _dyk_round_appearance(
    question: str,
    stamp: dt.date | None,
    days: list[dt.date],
    known: Mapping[dt.date, set[str]],
) -> dt.date | None:
    """Match one archive round to a dated interval or known hook.

    Returns:
        The established day available from this round, if unique.
    """
    if stamp is not None:
        index = bisect_left(days, stamp)
        return days[index] if index < len(days) else None
    if len(days) == 1:
        return days[0]
    exact = [day for day in days if question in known[day]]
    return exact[0] if len(exact) == 1 else None


def _dated_archive_hooks(
    code: Wikicode,
    appearances: Sequence[HomepageAppearance],
    *,
    title: str | None,
    aliases: Iterable[str],
    site: BaseSite,
) -> dict[dt.date, HomepageAppearance]:
    """Match distinct archived rounds to independently known dates.

    Round timing falls after the preceding appearance and no later than
    the matched day. Exact existing hooks can identify untimed rounds.
    An untimed alternative can make an empty slot ambiguous.

    Returns:
        Unambiguous raw questions keyed by their proven appearance days.
    """
    known = _dyk_entries_by_date(appearances)
    if not title or not known:
        return {}
    days = sorted(known)
    candidates: dict[dt.date, set[str]] = {}
    untimed = set()
    for question, stamp in _archived_dyk_rounds(
        code,
        title=title,
        aliases=aliases,
        site=site,
    ):
        day = _dyk_round_appearance(question, stamp, days, known)
        if day is not None:
            candidates.setdefault(day, set()).add(question)
        elif stamp is None:
            untimed.add(question)
    matched = {}
    for day in days:
        questions = candidates.get(day, set())
        entries = known[day]
        if len(entries) > 1:
            continue
        choices = (questions & entries) if entries else (questions | untimed)
        if len(choices) == 1 and choices <= questions:
            matched[day] = HomepageAppearance(
                "dykdate",
                day,
                entry=next(iter(choices)),
            )
    return matched


def extract_dyk_entry(
    source_text: str,
    *,
    title: str,
    site: BaseSite,
) -> str | None:
    """Read a complete DYK hook from its historical display source.

    Args:
        source_text: Exact related Template:Dyk revision wikitext.
        title: Verified primary subject spelling from that source.
        site: Existing local title rules; no source requests are made.

    Returns:
        Complete hook wikitext for one unambiguous primary subject.
        Missing, incidental or ambiguous matches remain unknown.
    """
    _require_site(site)
    try:
        wanted = Page(site, "::" + title.lstrip(" :")).title(
            with_section=False,
        )
    except InvalidTitleError:
        return None
    displays = _matching_templates(
        mwparserfromhell.parse(source_text),
        ("Dyk/auto",),
        site,
    )
    hooks = set()
    for template in displays:
        for index in range(6):
            if not template.has(str(index)):
                continue
            question = template.get(str(index)).value
            for subject in homepage._bold_titles(_active_code(str(question))):  # ruff: ignore[private-member-access]
                try:
                    canonical = Page(
                        site,
                        "::" + subject.strip().lstrip(" :"),
                    ).title(with_section=False)
                except InvalidTitleError:
                    continue
                if canonical == wanted:
                    hooks.add(str(question).strip())
    return next(iter(hooks)) if len(hooks) == 1 else None
