"""Exercise template aliases and parser identities from one capture."""

# Isolated databases and source bounds are used in the SQL fixtures.
# ruff: file-ignore[private-member-access, pytest-unittest-raises-assertion, magic-value-comparison]

from __future__ import annotations

import datetime as dt
from unittest import TestCase
from unittest.mock import patch

import polars as pl
import pywikibot
from sqlalchemy import (
    Column,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    create_engine,
)
from wiki_fixtures import OfflineSite

from shared.project_base import ALIASES_SCHEMA, ProjectBase
from shared.sources import template_aliases as source, wiki
from shared.sources.cycle import source_cycle
from shared.sources.quarry import Replica, template_inventory
from shared.template_sources import HISTORY_BANNER_TEMPLATES, template_roots

_NOW = dt.datetime(2026, 11, 3, 12, tzinfo=dt.UTC)


class TestReplicaTemplateAliases(TestCase):
    """Exercise real SQLAlchemy queries over isolated metadata."""

    def setUp(self) -> None:
        """Build a network-free replica with redirect edge cases."""
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        metadata = MetaData()
        self.page = Table(
            "page",
            metadata,
            Column("page_id", Integer, primary_key=True),
            Column("page_namespace", Integer),
            Column("page_title", LargeBinary),
            Column("page_latest", Integer),
            Column("page_is_redirect", Integer),
        )
        self.redirect = Table(
            "redirect",
            metadata,
            Column("rd_from", Integer, primary_key=True),
            Column("rd_namespace", Integer),
            Column("rd_title", LargeBinary),
            Column("rd_interwiki", String(32)),
            Column("rd_fragment", LargeBinary),
        )
        metadata.create_all(self.engine)
        self.site = OfflineSite("zh", "wikipedia")
        self.replica = Replica("zhwiki")
        self.replica._engine = self.engine
        self.add_page(1, "History")
        self.add_page(2, "AH", target="History")
        self.add_page(3, "Section", target="History", fragment="Notes")
        self.add_page(4, "Foreign", target="History", interwiki="en")
        self.add_page(5, "Non-template", target="History", namespace=0)
        self.add_page(6, "Chain", target="AH")

    def add_page(  # ruff: ignore[too-many-arguments]
        self,
        identifier: int,
        title: str,
        *,
        target: str | None = None,
        namespace: int = 10,
        target_namespace: int = 10,
        interwiki: str = "",
        fragment: str = "",
    ) -> None:
        """Prepare fixture metadata without touching Wikimedia.

        Args:
            identifier: Unique source page identifier.
            title: Database title without its namespace.
            target: Optional redirect target title.
            namespace: Source namespace.
            target_namespace: Redirect target namespace.
            interwiki: Optional nonlocal redirect destination.
            fragment: Optional redirect section target.
        """
        with self.engine.begin() as connection:
            connection.execute(
                self.page.insert(),
                {
                    "page_id": identifier,
                    "page_namespace": namespace,
                    "page_title": title.encode(),
                    "page_latest": 100 + identifier,
                    "page_is_redirect": int(target is not None),
                },
            )
            if target is not None:
                connection.execute(
                    self.redirect.insert(),
                    {
                        "rd_from": identifier,
                        "rd_namespace": target_namespace,
                        "rd_title": target.encode(),
                        "rd_interwiki": interwiki,
                        "rd_fragment": fragment.encode(),
                    },
                )

    def capture(self, *names: str) -> ProjectBase:
        """Run one alias branch with the fixture's requested roots.

        Returns:
            A project observation with an independent alias table.
        """
        with patch.object(
            template_inventory, "template_roots", return_value=names
        ):
            statement = template_inventory.inventory_statement("zhwiki")
        rows = self.replica.query(
            statement,
            schema_overrides=ALIASES_SCHEMA,
        ).collect()
        return ProjectBase(_NOW, pl.DataFrame(), pl.DataFrame(), aliases=rows)

    def test_direct_aliases_and_chains_use_metadata_only(self) -> None:
        """Resolve local redirects and chains from one capture."""
        self.add_page(7, "歷史", target="History")
        base = self.capture("History", "Chain")
        with (
            patch.object(pywikibot.Page, "get") as bodies,
            patch.object(Replica, "query") as queries,
            source_cycle(base_reader=lambda _wiki: base),
        ):
            aliases = wiki.template_aliases(self.site, "Template:Chain")
            assert aliases == (
                "模板:History",
                "模板:AH",
                "模板:Section",
                "模板:Chain",
                "模板:歷史",
                "模板:历史",
            )
            assert source.canonical_revision(self.site, "Chain") == 101
            assert source.canonical_revision(self.site, "History") == 101
            assert "模板:Chain" not in wiki.template_aliases(
                self.site, "History"
            )
        bodies.assert_not_called()
        queries.assert_not_called()
        assert source.canonical_revision(self.site, "History") is None
        with self.assertRaises(ValueError):
            wiki.template_aliases(self.site, "History")

    def test_unchanged_root_and_new_alias_use_selected_observation(
        self,
    ) -> None:
        """Keep concurrent passes independent when redirects change."""
        first = self.capture("History")
        self.add_page(7, "Extra", target="History")
        second = self.capture("History")
        with source_cycle(base_reader=lambda _wiki: first):
            previous = wiki.template_aliases(self.site, "History")
            with source_cycle(base_reader=lambda _wiki: second):
                revised = wiki.template_aliases(self.site, "Template:History")
                assert revised == (*previous, "模板:Extra")
            assert wiki.template_aliases(self.site, "History") == previous

    def test_missing_external_and_non_template_targets_are_rejected(
        self,
    ) -> None:
        """Reject missing, foreign and non-template targets."""
        self.add_page(7, "Article", target="Other", target_namespace=0)
        self.add_page(8, "Broken", target="Missing")
        names = ("Missing", "Foreign", "Article", "Broken")
        base = self.capture(*names)
        with source_cycle(base_reader=lambda _wiki: base):
            for name in (
                *names,
                "Category:History",
                "en:Template:History",
                ":History",
            ):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    wiki.template_aliases(self.site, name)

    def test_cycles_depth_and_alias_bounds_never_return_partial_results(
        self,
    ) -> None:
        """Fail discovery when completeness cannot be established."""
        self.add_page(7, "CycleA", target="CycleB")
        self.add_page(8, "CycleB", target="CycleA")
        with patch.object(template_inventory, "_MAX_REDIRECT_DEPTH", 1):
            base = self.capture("CycleA", "Chain", "History")
        with source_cycle(base_reader=lambda _wiki: base):
            for name in ("CycleA", "Chain"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    wiki.template_aliases(self.site, name)
            with (
                patch.object(source, "_MAX_ALIASES", 1),
                self.assertRaises(ValueError),
            ):
                wiki.template_aliases(self.site, "History")

    def test_aliases_and_canonical_revision_are_wiki_scoped(self) -> None:
        """Keep project banners scoped to their own wiki."""
        self.add_page(7, "WikiProject_Video_games")
        self.add_page(8, "VG", target="WikiProject_Video_games")
        chinese = self.capture("WikiProject_Video_games")
        english = ProjectBase(
            _NOW,
            pl.DataFrame(),
            pl.DataFrame(),
            aliases=chinese.aliases.with_columns(
                (pl.col("revision_id") + 100).alias("revision_id"),
            ),
        )
        en = OfflineSite("en", "wikipedia")
        with source_cycle(
            base_reader={"zhwiki": chinese, "enwiki": english}.get
        ):
            title = "Template:WikiProject Video games"
            assert source.canonical_revision(self.site, title) == 107
            assert source.canonical_revision(en, title) == 207
            assert wiki.template_aliases(en, title) == (
                pywikibot.Page(en, title).title(),
                pywikibot.Page(en, "Template:VG").title(),
            )
            assert wiki.template_aliases(self.site, title)[-1] == "模板:VG"

    def test_ambiguous_canonical_identity_is_invalid(self) -> None:
        """Reject inconsistent revisions for one template."""
        base = self.capture("History")
        base.aliases[0, "revision_id"] = 2
        with (
            source_cycle(base_reader=lambda _wiki: base),
            self.assertRaises(ValueError),
        ):
            source.canonical_revision(self.site, "History")

    @staticmethod
    def test_all_configured_templates_are_selected() -> None:
        """Include header, assessment and review templates."""
        for key in ("zhwiki", "enwiki"):
            assert {
                "WikiProject_Video_games",
                "WikiProject_banner_shell",
                "Article_history",
                "GA_nominee",
                "Featured_article_candidates",
                "Featured_list_candidates",
            } <= set(template_roots(key))
        names = {title.replace(" ", "_") for title in HISTORY_BANNER_TEMPLATES}
        assert names | {
            "DYKtalk",
            "ITNtalk",
            "DYKEntry",
            "DYKEntry/archive",
        } <= set(template_roots("zhwiki"))
        assert {"GA", "DelistedGA"} <= set(template_roots("enwiki"))
