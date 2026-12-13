"""Read explicit project and inherited header-shell assessment classes.

The Video games banner/class mask (92848131/92848137), WPBannerMeta
(91444890), banner shell (95284439), and PJBSClass modules
(95173400/95173398) define child precedence and header inheritance.
Class evidence comes from the project or banner shell's class parameter.
PJBSClass/main also derives List from mainspace titles ending in 列表.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import TYPE_CHECKING

import mwparserfromhell
from mwparserfromhell.nodes import Template, Text
from pywikibot import Page
from pywikibot.exceptions import InvalidTitleError
from pywikibot.site import Namespace

from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES
from shared.sources.cycle import selected_base
from shared.template_sources import BANNER_SHELL, VIDEO_GAMES_BANNER

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    import polars as pl
    from mwparserfromhell.wikicode import Wikicode
    from pywikibot.site import BaseSite

CONTRACT = (
    "zh-vg-b-listing:92848131:92848137:95173241:91444890:"
    "95284439:95173400:95173398:7"
)
BANNER_TEMPLATE = f"Template:{VIDEO_GAMES_BANNER}"
SHELL_TEMPLATE = f"Template:{BANNER_SHELL}"
_DEFAULT_SHELL = (SHELL_TEMPLATE,)
_CLASS_ORDER = ZHWIKI_VIDEO_GAMES.sort_ranks("class")
LIST_TITLE_PATTERN = r".列表$"


def _legacy_check_suffix(name: Wikicode) -> bool:
    """Recognize the historical Bckeck substitution in a banner name.

    Returns:
        Whether the suffix contains only literal criteria substitutions
        and whitespace, without an arbitrary dynamic template name.
    """
    checks = False
    for node in name.nodes[1:]:
        if isinstance(node, Text) and not str(node).strip():
            continue
        if not isinstance(node, Template):
            return False
        prefix, separator, target = str(node.name).strip().partition(":")
        if (
            not separator
            or prefix.casefold() != "subst"
            or target.strip() != "Bckeck"
            or any(
                str(parameter.name).strip()
                not in {"1", "2", "3", "4", "5", "6"}
                or parameter.value.filter_templates()
                or parameter.value.filter_tags()
                or parameter.value.filter_arguments()
                for parameter in node.params
            )
        ):
            return False
        checks = True
    return checks


def _literal_class(
    template: Template,
    *,
    case_insensitive: bool = False,
) -> str | None:
    """Read one literal class, distinguishing missing from unsupported.

    Returns:
        An explicit value, empty for missing, or none for ambiguity.
    """
    values = [
        parameter.value
        for parameter in template.params
        if (
            str(parameter.name).strip().casefold()
            if case_insensitive
            else str(parameter.name).strip()
        )
        == "class"
    ]
    if not values:
        return ""
    if len(values) != 1:
        return None
    value = values[0]
    if (
        value.filter_templates()
        or value.filter_tags()
        or value.filter_arguments()
    ):
        return None
    literal = str(value).strip()
    return "" if literal.casefold() in {"no_input", "¬"} else literal


def _clean_code(text: str) -> Wikicode:
    """Remove comments and nontranscluded markup before reading banners.

    Returns:
        Parsed active source without expansion or external reads.
    """
    code = mwparserfromhell.parse(text)
    for comment in reversed(code.filter_comments()):
        code.remove(comment)
    for tag in reversed(code.filter_tags()):
        if str(tag.tag).strip().casefold() in {
            "nowiki",
            "pre",
            "source",
            "syntaxhighlight",
            "math",
            "ref",
        }:
            code.remove(tag)
    return code


def _active_templates(
    code: Wikicode,
    site: BaseSite,
    shells: set[Page],
) -> Iterator[tuple[Template, Page | None, bool]]:
    """Follow the effective banner body of each verified shell.

    Yields:
        Active templates with their literal identity and dynamic flag.
    """
    for node in code.nodes:
        if isinstance(node, Template):
            literal, separator, _ = str(node.name).strip().partition("{{")
            candidate = _template_page(site, literal.strip())
            yield node, candidate, bool(separator)
            if not separator and candidate in shells:
                body = node.get("1", None)
                if body is not None:
                    yield from _active_templates(body.value, site, shells)
                continue
        for child in node.__children__():
            yield from _active_templates(child, site, shells)


def _matching_templates(
    code: Wikicode,
    site: BaseSite,
    names: set[Page],
    shells: set[Page],
) -> tuple[list[Template], bool]:
    """Match exact template identities and flag dynamic candidate names.

    Returns:
        Literal matching nodes and whether a recognized name is dynamic.
    """
    matches = []
    dynamic = False
    for template, candidate, dynamic_name in _active_templates(
        code,
        site,
        shells,
    ):
        if candidate in names:
            if dynamic_name and not _legacy_check_suffix(template.name):
                dynamic = True
            else:
                matches.append(template)
    return matches, dynamic


def _template_page(site: BaseSite, name: str) -> Page | None:
    """Normalize template names without probing interwiki prefixes.

    Returns:
        Local template identity, or none for functions and modifiers.
    """
    transclusion = name.startswith(":")
    name = name.removeprefix(":").strip()
    prefix, separator, _ = name.partition(":")
    if transclusion and not separator:
        return None
    if separator and site.namespaces.lookup_name(prefix) != Namespace.TEMPLATE:
        return None
    try:
        return Page(site, name, ns=10)
    except InvalidTitleError:
        return None


def _header_class(
    code: Wikicode,
    site: BaseSite,
    shell_names: set[Page],
) -> str | None:
    """Read the shell class before the first heading or DYK archive.

    Returns:
        Its literal class, empty if absent, or none for ambiguity.
    """
    header = code.get_sections(include_lead=True, include_headings=False)[0]
    archive = Page(site, "Template:DYKEntry/archive")
    nodes = []
    for node in header.nodes:
        if (
            isinstance(node, Template)
            and _template_page(site, str(node.name).strip()) == archive
        ):
            break
        nodes.append(node)
    shells, dynamic = _matching_templates(
        mwparserfromhell.wikicode.Wikicode(nodes),
        site,
        shell_names,
        shell_names,
    )
    if dynamic or len(shells) > 1:
        return None
    return _literal_class(shells[0], case_insensitive=True) if shells else ""


def _class_values(
    text: str,
    site: BaseSite,
    aliases: Iterable[str],
    shell_aliases: Iterable[str],
) -> tuple[list[str | None], bool]:
    """Read the effective literal values of the active project banners.

    Returns:
        Values after shell inheritance, and whether a matching dynamic
        banner prevents a conclusive reading.
    """
    code = _clean_code(text)
    project_names = {Page(site, name, ns=10) for name in aliases}
    shell_names = {Page(site, name, ns=10) for name in shell_aliases}
    candidates, dynamic = _matching_templates(
        code,
        site,
        project_names,
        shell_names,
    )
    values = [_literal_class(candidate) for candidate in candidates]
    if "" in values:
        inherited = _header_class(code, site, shell_names)
        values = [
            inherited if value is not None and not value else value
            for value in values
        ]
    return values, dynamic


def banner_class(
    text: str | None,
    site: BaseSite,
    aliases: Iterable[str],
    *,
    shell_aliases: Iterable[str] = _DEFAULT_SHELL,
    preserve_blank: bool = False,
) -> str | None:
    """Read the highest valid class from the active project banners.

    Args:
        text: Exact source text, or none for inaccessible content.
        site: Existing Chinese Wikipedia namespace metadata.
        aliases: Verified project banner and redirect titles.
        shell_aliases: Verified shell template and redirect titles.
        preserve_blank: Keep a verified blank class as an empty string
            so title-dependent rules can be applied independently.

    Returns:
        The highest canonical raw class, not-listed for an absent
        banner, or none when all evidence is unsupported or ambiguous.
        A missing or blank project class inherits one literal header
        shell class, or resolves to Unassessed when no class is present.
    """
    if text is None or site.dbName() != "zhwiki":
        return None
    values, dynamic = _class_values(text, site, aliases, shell_aliases)
    if not values:
        return None if dynamic else "not-listed"
    if (
        preserve_blank
        and not dynamic
        and all(value is not None and not value for value in values)
    ):
        return ""
    grades = (
        label
        for value in values
        if value is not None
        if (
            label := ZHWIKI_VIDEO_GAMES.resolve(value or "Unassessed", "class")
        )
        is not None
    )
    highest = max(
        grades,
        key=lambda label: _CLASS_ORDER.get(label.code, -1),
        default=None,
    )
    return highest.raw_value if highest is not None else None


def resolved_class(grade: str | None) -> str | None:
    """Return the explicit grade or the default for a blank banner."""
    if grade is not None and not grade:
        default = ZHWIKI_VIDEO_GAMES.resolve("Unassessed", "class")
        return default.raw_value if default is not None else None
    return grade


def parser_identity(
    contract: str, metadata: tuple, *, site: BaseSite | None = None
) -> str:
    """Hash parser rules, template identities and assessment labels.

    Returns:
        The common extraction key for rating proofs and chart spans.
        Importance display colors are independent of class evidence.
    """
    if site is not None and (base := selected_base(site.dbName())) is not None:
        current = inventory_identity(contract, base.aliases, metadata[2])
        if current is not None:
            return current
    metadata = deepcopy(metadata)
    for dimension in ("importance", "compatibility_importance"):
        for label in metadata[2].get(dimension, ()):
            label["color"] = None
            label["color_variants"] = ()
    return hashlib.sha256(
        json.dumps([contract, *metadata]).encode(),
    ).hexdigest()


def inventory_identity(
    contract: str,
    aliases: pl.DataFrame,
    profile: dict,
) -> str | None:
    """Bind both classes of evidence to their captured dependencies.

    Returns:
        A stable hash of the scoped template and alias page identities,
        canonical revisions, project profile and parser, or none for
        an incomplete observation.
    """
    names = {
        name.replace(" ", "_") for name in (VIDEO_GAMES_BANNER, BANNER_SHELL)
    }
    relevant = aliases.filter(aliases["requested"].is_in(names))
    if relevant["requested"].n_unique() != len(names):
        return None
    sources = relevant.select(
        "requested",
        "canonical",
        "revision_id",
        "alias",
        "alias_id",
    ).sort("requested", "alias_id", "alias")
    return parser_identity(
        contract,
        (sources.rows(), mwparserfromhell.__version__, profile),
    )
