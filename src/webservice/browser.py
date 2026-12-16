"""Select a native or compatibility browser document."""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from markupsafe import Markup, escape

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

PAGE_DATA_TYPE = "application/vnd.aranami.page+json"
_fallback = ContextVar[str | None]("browser_fallback", default=None)
_data_only = ContextVar("browser_data_only", default=False)
_PAGE_ASSETS = {
    "consistency": ("components.js", "consistency_history.js"),
    "dataset": ("components.js",),
    "logs": ("components.js",),
    "maintenance": ("components.js",),
    "monitor": ("components.js",),
    "newsletter": ("newsletter.js", "newsletter.css"),
    "quality_analysis": ("quality_analysis.js", "quality_analysis.css"),
}
_LAYOUT_ASSETS = (
    "assets/icons/report-icons.svg",
    "assets/images/aranami-wordmark.svg",
)
_ARTICLE_LIST_CONTEXT = frozenset({
    "assets",
    "clock",
    "footer",
    "footer_html",
    "heading",
    "language_tag",
    "navigation",
    "quality_analysis",
    "quality_authorship",
    "t",
})
_ARTICLE_LIST_MESSAGES = {
    "backlog": ("next", "previous"),
    "consistency": ("talk", "task"),
    "data": ("page", "unknown"),
    "discussions": ("heading",),
    "nav": (
        "about",
        "article_lists",
        "checks",
        "contents",
        "copy_section_link",
        "dashboard",
        "enwiki_articles",
        "enwiki_newsletter",
        "global",
        "html_version",
        "language",
        "newsletter",
        "page_permalink",
        "page_top",
        "section_link_copied",
        "section_link_fallback",
        "section_permalink",
        "skip",
        "tools",
    ),
    "ops": ("close",),
    "quality_coverage": (
        "category",
        "comparison",
        "difference",
        "info",
        "lookup_status",
        "pageassessments",
        "unknown_time",
        "updated",
    ),
    "quality_history": (
        "enwiki_heading",
        "date_from",
        "date_to",
        "date_separator",
        "date_order",
    ),
    "reports": ("first", "last", "page_size", "page_status"),
}
_UNUSED_ARTICLE_LIST_FIELDS = frozenset({
    "charts",
    "dated",
    "grade_lengths",
    "importance_lengths",
    "lengths",
    "lengths_available",
    "measured",
    "median",
    "total",
})
_ARTICLE_ROW_EVIDENCE_FIELDS = frozenset({
    "article_revision_id",
    "authorship_available",
    "authorship_editors",
    "listed_oldid",
    "measured_at",
    "prose_bytes",
    "prose_words",
    "source_url",
    "talk_revision_id",
})
_SCRIPT_ESCAPES = str.maketrans(
    {"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"},
)


@contextmanager
def browser_document(
    fallback: str | None,
    *,
    data_only: bool = False,
) -> Iterator[None]:
    """Select the browser representation for this request or fixture."""
    token = _fallback.set(fallback)
    data = _data_only.set(data_only)
    try:
        yield
    finally:
        _data_only.reset(data)
        _fallback.reset(token)


def fallback_url() -> str | None:
    """Return the native HTML URL when the current request uses Vue."""
    return _fallback.get()


def data_only() -> bool:
    """Return whether the request needs only the page model."""
    return _data_only.get()


def _markup_paths(
    value: object,
    path: tuple[str | int, ...] = (),
) -> Iterator[tuple[str | int, ...]]:
    """Locate the escaped HTML fragments in the view model.

    Yields:
        A sequence of keys and indices for each trusted fragment.
    """
    if isinstance(value, Markup):
        yield path
    elif isinstance(value, dict):
        for key, child in value.items():
            # JSON object keys are strings, including numeric page IDs.
            yield from _markup_paths(child, (*path, str(key)))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from _markup_paths(child, (*path, index))


def page_data(
    name: str,
    context: dict,
    asset_url: Callable[[str], str],
) -> dict:
    """Describe the saved view for the browser.

    Returns:
        Localized data, safe markup paths, and versioned assets.
    """
    assets = _PAGE_ASSETS.get(name, ())
    scripts = [
        asset_url(asset)
        for asset in (
            "navigation.js",
            *assets,
            *(("live.js",) if context["live"] else ()),
        )
        if asset.endswith(".js")
    ]
    return {
        "schema": 1,
        "page": name,
        "context": {
            **context,
            "assets": {asset: asset_url(asset) for asset in _LAYOUT_ASSETS},
        },
        "markup": list(_markup_paths(context)),
        "scripts": scripts,
        "styles": [
            asset_url(asset)
            for asset in ("codex.css", "styles.css", *assets)
            if asset.endswith(".css")
        ],
    }


def encode_data(model: dict) -> str:
    """Encode JSON for a response or an inline data block.

    Returns:
        Compact JSON with markup delimiters escaped.
    """
    return json.dumps(
        model,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).translate(_SCRIPT_ESCAPES)


def _article_list_messages(messages: dict, *, directory: bool) -> dict:
    """Select labels for Article List and the shared page layout.

    Returns:
        The applicable labels in the saved model's locale.
    """
    selected = {
        name: {key: value for key, value in group.items() if key in keys}
        for name, keys in _ARTICLE_LIST_MESSAGES.items()
        if (group := messages.get(name)) is not None
    }
    for name in ("quality_analysis", "quality_authorship", "table_settings"):
        if name in messages:
            selected[name] = messages[name]
    if directory and "article_query" in messages:
        selected["article_query"] = messages["article_query"]
    return selected


def _distribution_rows(rows: list[dict], dimension: str) -> list[dict]:
    """Keep exact measurements for browser-drawn pies and violins.

    Returns:
        The localized distribution and each category's violin inputs.
    """
    labels = (
        dimension,
        "label",
        "color",
        "pages",
        "count_label",
        "share_label",
    )
    measurements = ("measured", "median_characters", "mean", "density")
    result = []
    for row in rows:
        entry = {key: row[key] for key in labels if key in row}
        if length := row.get("length"):
            entry["length"] = {
                **{key: length[key] for key in measurements if key in length},
                "extrema": [
                    {"kind": mark["kind"], "value": mark["value"]}
                    for mark in length.get("extrema", ())
                ],
                "quartiles": [
                    {"percentile": mark["percentile"], "value": mark["value"]}
                    for mark in length.get("quartiles", ())
                ],
            }
        result.append(entry)
    return result


def quality_figure_data(analysis: dict) -> dict:
    """Describe the Article List's browser-drawn overview figures.

    Returns:
        Localized distributions, annual counts, and exact measurements.
    """
    legend = {row["grade"]: row["color"] for row in analysis["year_legend"]}
    grades = {row["value"] for row in analysis["year_chart_grades"]}
    return {
        "length_scale_maximum": analysis["length_scale_maximum"],
        "grades": _distribution_rows(analysis["grades"], "grade"),
        "importance_totals": _distribution_rows(
            analysis["importance_totals"],
            "importance",
        ),
        "years": [
            {
                "year": row["year"],
                "pages": row["pages"],
                "grades": {
                    key: count
                    for key, count in row.get("grades", {}).items()
                    if key in grades and count
                },
            }
            for row in analysis["years"]
        ],
        "year_chart_grades": [
            {
                "value": row["value"],
                "label": row["label"],
                "color": row.get("color") or legend.get(row["value"]),
            }
            for row in analysis["year_chart_grades"]
        ],
    }


def _retained_path(context: dict, path: Sequence[str | int]) -> bool:
    """Check whether a trusted fragment survived browser projection.

    Returns:
        Whether the path still points to text in the browser context.
    """
    value = context
    for step in path:
        try:
            value = value[step]
        except KeyError, IndexError, TypeError:
            return False
    return isinstance(value, str)


def encode_page_data(model: dict) -> str:
    """Encode the data read by the browser for this view.

    Returns:
        Compact page JSON with escaped markup delimiters.
    """
    if model["page"] == "quality_analysis":
        context = {
            key: value
            for key, value in model["context"].items()
            if key in _ARTICLE_LIST_CONTEXT
        }
        analysis = context["quality_analysis"]
        context["t"] = _article_list_messages(
            context["t"],
            directory=bool(analysis.get("directory_url")),
        )
        context["assets"] = {
            key: value
            for key, value in context["assets"].items()
            if key in _LAYOUT_ASSETS
        }
        context["quality_analysis"] = {
            **{
                key: value
                for key, value in analysis.items()
                if key not in _UNUSED_ARTICLE_LIST_FIELDS
            },
            **quality_figure_data(analysis),
            "articles": [
                {
                    key: value
                    for key, value in row.items()
                    if key not in _ARTICLE_ROW_EVIDENCE_FIELDS
                }
                for row in analysis.get("articles", ())
            ],
        }
        model = {
            **model,
            "context": context,
            "markup": [
                path
                for path in model["markup"]
                if _retained_path(context, path)
            ],
        }
    return encode_data(model)


def read_quality_data(saved: str) -> dict:
    """Read a prepared Article List JSON model.

    Returns:
        A versioned view model and paths of trusted fragments.

    Raises:
        ValueError: The saved view model is missing or incompatible.
    """
    model = json.loads(saved)
    if (
        not isinstance(model, dict)
        or model.get("schema") != 1
        or model.get("page") != "quality_analysis"
        or not isinstance(model.get("context"), dict)
        or not isinstance(model.get("markup"), list)
    ):
        message = "Invalid prepared Article List model."
        raise ValueError(message)
    return model


def restore_markup(model: dict) -> dict:
    """Restore escaped authored fragments for an explicit native view.

    Returns:
        The saved context with trusted fragments marked for templates.

    Raises:
        ValueError: A saved markup path cannot be resolved.
        TypeError: An annotated fragment is not text.
    """
    context = model["context"]
    for path in model["markup"]:
        try:
            target = context
            for step in path[:-1]:
                target = target[step]
            key = path[-1]
            value = target[key]
        except (KeyError, TypeError, IndexError) as error:
            message = "Invalid prepared Article List markup path."
            raise ValueError(message) from error
        if not isinstance(value, str):
            message = "Invalid prepared Article List fragment."
            raise TypeError(message)
        target[key] = Markup(value)  # ruff: ignore[unsafe-markup-use] - Saved authored fragment paths.
    return context


def render_document(
    model: dict,
    fallback: str,
    asset_url: Callable[[str], str],
) -> str:
    """Embed the view model for local previews and retained callers.

    Returns:
        A localized HTML shell with inline JSON.
    """
    context = model["context"]
    styles = "".join(
        f'<link rel="stylesheet" href="{escape(url)}">'
        for url in model["styles"]
    )
    messages = context["t"]
    page = messages.get("page", {})
    nav = messages["nav"]
    loading = escape(page.get("loading", "Loading…"))
    load_failed = escape(page.get("load_failed", "The page could not load."))
    html_label = escape(nav["html_version"])
    language = escape(context["language_tag"])
    heading = escape(context["heading"])
    target = escape(fallback)
    return f"""<!doctype html>
<html lang="{language}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#ffffff">
  <link rel="icon" href="{escape(asset_url("favicon.ico"))}" type="image/vnd.microsoft.icon" sizes="16x16 32x32 48x48">
  <link rel="icon" href="{escape(asset_url("assets/images/favicon.png"))}" type="image/png" sizes="32x32">
  <link rel="apple-touch-icon" href="{escape(asset_url("assets/images/aranami-icon.png"))}">
  {styles}
  <title>{heading} · Aranami</title>
  <script type="module" src="{escape(asset_url("app.js"))}"></script>
</head>
<body>
  <div id="aranami-app" class="shell">
    <div class="page-loading" data-page-loading>
      <p role="status" data-page-error="{load_failed}">{loading}</p>
      <noscript><a href="{target}">{html_label}</a></noscript>
    </div>
  </div>
  <script type="application/json" id="aranami-page">{encode_page_data(model)}</script>
</body>
</html>
"""  # ruff: ignore[line-too-long]
