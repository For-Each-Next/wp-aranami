"""Verify Article List browser delivery and prepared native data."""

from __future__ import annotations

import json
import unittest

from markupsafe import Markup

from webservice.browser import (
    encode_data,
    encode_page_data,
    read_quality_data,
    render_document,
    restore_markup,
)
from webservice.pages import prepare_quality_view, render_prepared_quality
from webservice.presentation import Interface


def _history_labels(interface: Interface) -> dict[str, str]:
    """Return the shared navigation and contribution date labels."""
    return {
        key: interface.text(f"quality_history.{key}")
        for key in (
            "enwiki_heading",
            "date_from",
            "date_to",
            "date_separator",
            "date_order",
        )
    }


def _inline_model(document: str) -> dict:
    """Decode the bootstrap data in a complete browser preview.

    Returns:
        The model consumed by the frontend on initial load.
    """
    marker = '<script type="application/json" id="aranami-page">'
    return read_quality_data(
        document.partition(marker)[2].partition("</script>")[0]
    )


def _prepared_model(locale: str) -> dict:
    """Prepare the Article List model with its usual shared context.

    Returns:
        A saved model with authored labels and versioned assets.
    """
    saved, _ = prepare_quality_view(
        {"analysis": {"available": False}},
        None,
        None,
        locale,
        navigation={"path": "/article-list/", "languages": []},
        resource_prefix="/article-list/resources/en/0/current/",
    )
    return read_quality_data(saved)


class ArticleListBrowserPayloadTests(unittest.TestCase):
    """Check the Article List browser and native rendering inputs."""

    @staticmethod
    def test_saved_model_uses_current_messages() -> None:
        """Refresh the heading, global links and query controls."""
        model = _prepared_model("zh-hant")
        model["context"]["heading"] = "條目列表"
        del model["context"]["t"]["nav"]["enwiki_articles"]
        del model["context"]["t"]["quality_history"]
        model["context"]["quality_analysis"]["directory_url"] = "/list"
        model["context"]["t"]["article_query"] = {"heading": "舊標題"}
        saved = encode_data(model)
        history = _history_labels(Interface("zh-hant"))
        english_history = history["enwiki_heading"]

        native = render_prepared_quality(saved, None)
        assert "<h1>專題條目</h1>" in native
        assert '<a href="/article-list-enwiki/">英語維基百科條目</a>' in native
        assert (
            f'<a href="/quality-history-enwiki/">{english_history}</a>'
            in native
        )

        vue = _inline_model(render_prepared_quality(saved, "?render=html"))
        assert vue["context"]["heading"] == "專題條目"
        assert (
            vue["context"]["t"]["nav"]["enwiki_articles"] == "英語維基百科條目"
        )
        assert vue["context"]["t"]["quality_history"] == history
        assert vue["context"]["t"]["article_query"]["created"] == "建立時間"

    def test_localized_page_labels_and_shared_pagers(self) -> None:
        """Retain regional language tags and localized shared labels."""
        for locale in ("en", "zh-hans", "zh-hant", "zh-tw", "zh-hk"):
            with self.subTest(locale=locale):
                model = _prepared_model(locale)
                context = json.loads(encode_page_data(model))["context"]
                messages = context["t"]
                interface = Interface(locale)
                assert context["language_tag"] == interface.language_tag
                assert context["navigation"] == model["context"]["navigation"]
                assert messages["nav"]["language"] == interface.text(
                    "nav.language",
                )
                assert messages["discussions"]["heading"] == interface.text(
                    "discussions.heading",
                )
                assert messages["backlog"]["previous"] == interface.text(
                    "backlog.previous",
                )
                assert messages["reports"]["page_status"] == interface.text(
                    "reports.page_status",
                )
                assert messages["quality_analysis"]["go_to_page"] == (
                    interface.text("quality_analysis.go_to_page")
                )
                assert messages["quality_history"] == _history_labels(
                    interface
                )
                assert messages["ops"]["close"] == interface.text(
                    "ops.close",
                )
                assert not {"logs", "newsletter", "server"} & messages.keys()
                assert "article_query" not in messages
                assert "extract_attribution" not in context
                assert all("medal" not in asset for asset in context["assets"])

                saved_context = model["context"]
                saved_context["quality_analysis"]["directory_url"] = "/list"
                directory = json.loads(encode_page_data(model))["context"]
                assert (
                    directory["t"]["article_query"]
                    == saved_context["t"]["article_query"]
                )

    @staticmethod
    def test_old_chart_fields_and_trusted_fragments() -> None:
        """Keep chart measurements and retain saved native data."""
        model = _prepared_model("en")
        analysis = model["context"]["quality_analysis"]
        analysis.update(
            charts={"grades": "<svg>Old chart</svg>"},
            lengths=[{"range_68": "400-800"}],
            grades=[
                {
                    "grade": "GA",
                    "pages": 2,
                    "label": "Good",
                    "count_label": "2",
                    "share_label": "100.0%",
                    "series": 0,
                    "length": {
                        "measured": 2,
                        "median_characters": 600,
                        "mean": 600,
                        "density": [{"position": 600, "density": 1}],
                        "extrema": [{"kind": "minimum", "value": 400, "x": 8}],
                        "quartiles": [
                            {"percentile": 25, "value": 500, "x": 10},
                        ],
                        "marker_titles": {"minimum": "400"},
                    },
                },
            ],
            years=[
                {
                    "year": 2025,
                    "pages": 2,
                    "grades": {"GA": 2, "FA": 0, "year": 2025, "pages": 2},
                    "segments": [{"grade": "GA", "label": "Good", "count": 2}],
                },
            ],
            year_chart_grades=[{"value": "GA", "label": "Good", "order": 0}],
            year_legend=[{"grade": "GA", "color": "#72989c", "label": "Good"}],
        )
        legacy_path = ["quality_analysis", "charts", "grades"]
        model["markup"].append(legacy_path)
        saved = encode_data(model)
        delivered = json.loads(encode_page_data(read_quality_data(saved)))
        view = delivered["context"]["quality_analysis"]

        assert "charts" not in view
        assert "lengths" not in view
        assert view["years"] == [
            {"year": 2025, "pages": 2, "grades": {"GA": 2}},
        ]
        assert view["year_chart_grades"] == [
            {"value": "GA", "label": "Good", "color": "#72989c"},
        ]
        assert view["grades"][0]["length"] == {
            "measured": 2,
            "median_characters": 600,
            "mean": 600,
            "density": [{"position": 600, "density": 1}],
            "extrema": [{"kind": "minimum", "value": 400}],
            "quartiles": [{"percentile": 25, "value": 500}],
        }
        assert legacy_path not in delivered["markup"]
        assert ["footer_html"] in delivered["markup"]
        footer = delivered["context"]["footer_html"]
        assert '<span id="live-uptime"' in footer
        assert delivered["context"]["footer"]["label"] in footer
        assert (
            _inline_model(
                render_document(
                    model,
                    "?render=html",
                    lambda path: f"/{path}",
                ),
            )
            == delivered
        )

        native = restore_markup(read_quality_data(saved))
        assert isinstance(
            native["quality_analysis"]["charts"]["grades"],
            Markup,
        )
        assert native["quality_analysis"]["lengths"] == analysis["lengths"]
        assert "newsletter" in native["t"]

    @staticmethod
    def test_other_page_models_are_unchanged() -> None:
        """Keep the established delivery contract for other views."""
        model = {**_prepared_model("en"), "page": "dashboard"}
        assert encode_page_data(model) == encode_data(model)
