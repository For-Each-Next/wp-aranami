"""Verify local-first current article and talk wikitext acquisition."""

# The exact IDs are public source identities used by the fixtures.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import pywikibot
from pywikibot.page import Revision
from sqlalchemy import create_engine
from wiki_fixtures import OfflineSite

from data.project_revision_archive import ProjectRevisionArchive
from data.revisions import RevisionStore
from shared.sources import dyk, revisions as revision_source, wiki
from shared.sources.revisions import revision_text_cache
from shared.support.activity import activity_observer

_STAMP = dt.datetime(2026, 11, 23, 8, tzinfo=dt.UTC)


def _metadata(
    page_id: int,
    revision_id: int,
    title: str,
    *,
    visible: bool = True,
) -> dict:
    """Build replica metadata for an article or a talk page.

    Returns:
        A freshly selected source row with checked visibility.
    """
    return {
        "page_id": page_id,
        "revision_id": revision_id,
        "title": title,
        "namespace": int(title.startswith("Talk:")),
        "redirect": False,
        "timestamp": _STAMP,
        "parent_id": revision_id - 1,
        "text_visible": visible,
    }


def _page(
    title: str,
    page_id: int,
    revision_id: int,
    text: str | None,
    *,
    redirect: bool = False,
) -> Mock:
    """Supply preloaded page properties and a real Pywikibot revision.

    Returns:
        A high-level page fixture with no remaining source calls.
    """
    page = Mock(
        spec=pywikibot.Page,
        pageid=page_id,
        latest_revision_id=revision_id,
    )
    page.title.return_value = title
    page.namespace.return_value = int(title.startswith("Talk:"))
    page.exists.return_value = page_id > 0
    page.isRedirectPage.return_value = redirect
    page.get_revision.return_value = Revision(
        revid=revision_id,
        parentid=revision_id - 1,
        timestamp=_STAMP.strftime("%Y-%m-%dT%H:%M:%SZ"),
        slots={"main": {"contentmodel": "wikitext", "*": text}},
    )
    return page


class CurrentWikitextTests(TestCase):
    """Exercise shared revision storage through current page reads."""

    def setUp(self) -> None:
        """Use isolated storage and a network-free wiki."""
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = RevisionStore.for_wiki(root, "zhwiki")
        self.site = OfflineSite("zh", "wikipedia")

    def _save(self, page_id: int, revision_id: int, text: str) -> None:
        """Save one complete revision in the durable store."""
        self.store.put_content({
            "revision_id": revision_id,
            "page_id": page_id,
            "sha1": hashlib.sha1(
                text.encode(),
                usedforsecurity=False,
            ).hexdigest(),
            "text": text,
        })

    def test_article_and_legacy_talk_avoid_api_requests(self) -> None:
        """Reuse both namespaces, including an empty valid article."""
        self._save(41, 11, "")
        legacy = self.store.path(12, "wikitext", legacy=True)
        legacy.parent.mkdir(parents=True)
        legacy.write_text("saved talk", encoding="utf-8")
        legacy.with_suffix(".json").write_text(
            json.dumps({
                "schema": 1,
                "wiki": "zhwiki",
                "revision_id": 12,
                "status": "available",
                "sha1": hashlib.sha1(
                    b"saved talk",
                    usedforsecurity=False,
                ).hexdigest(),
            }),
            encoding="utf-8",
        )
        article = _metadata(41, 11, "Game")
        talk = _metadata(42, 12, "Talk:Game")
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(
                wiki,
                "current_title_revisions",
                return_value={
                    "Game": article,
                    "Talk:Game": talk,
                },
            ) as title_query,
            patch.object(
                wiki,
                "current_page_revisions",
                return_value={
                    41: article,
                    42: talk,
                },
            ) as id_query,
            patch.object(wiki, "read_pages") as download_titles,
            patch.object(
                wiki.pagegenerators,
                "PreloadingGenerator",
            ) as download_ids,
        ):
            pages = wiki.read_current_pages(
                self.site,
                ["Talk:Game", "Game", "Talk:Game"],
            )
            assert dyk.read_talk_pages(self.site, [42]) == [
                dyk.TalkPage(42, 12, "saved talk"),
            ]
        assert [page.namespace for page in pages] == [1, 0]
        assert [page.revision.text for page in pages] == ["saved talk", ""]
        title_query.assert_called_once_with(self.site, ["Talk:Game", "Game"])
        id_query.assert_called_once_with(self.site, (42,))
        download_titles.assert_not_called()
        download_ids.assert_not_called()

    def test_project_head_updates_and_reads_committed_source(self) -> None:
        """Fetch a missing article once and reuse the packed source."""
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        archive = ProjectRevisionArchive(
            engine,
            "zhwiki",
            frame_directory=self.store.root / "frames",
        )
        archive.initialize()
        self.store.project_archive = archive
        selected = _metadata(41, 11, "Game")
        record = {
            "page_id": 41,
            "revision_id": 11,
            "namespace": 0,
            "title": "Game",
            "timestamp": _STAMP.isoformat(),
            "parent_id": 10,
            "observed_ns": 100,
            "status": "available",
            "slots": {
                "main": {
                    "status": "available",
                    "model": "wikitext",
                    "format": "text/x-wiki",
                    "text": "Local source",
                    "size": 12,
                },
            },
        }
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(self.store, "mirror_targets", side_effect=dict),
            patch.object(
                wiki,
                "current_title_revisions",
                return_value={"Game": selected},
            ),
            patch.object(wiki, "read_pages") as live_page,
            patch.object(
                revision_source,
                "read_project_revision_records",
                return_value={11: record},
            ) as source,
        ):
            for _ in range(2):
                (page,) = wiki.read_current_pages(self.site, ["Game"])
                assert page.revision.text == "Local source"
        source.assert_called_once_with(self.site, {11: 41})
        live_page.assert_not_called()
        assert archive.read(11)["slots"]["main"]["text"] == "Local source"
        assert not self.store.path(11, "json").exists()

    def test_id_misses_download_only_selected_pages(self) -> None:
        """Retain live revisions and skip downloading cached bodies."""
        self._save(41, 11, "saved article")
        metadata = {
            41: _metadata(41, 11, "Game"),
            42: _metadata(42, 12, "Talk:Game"),
        }
        actual = _page("Talk:Game", 42, 13, "new talk")
        observer = Mock()
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(
                wiki,
                "current_page_revisions",
                return_value=metadata,
            ),
            patch.object(
                wiki.pagegenerators,
                "PreloadingGenerator",
                return_value=[actual, _page("Other", 99, 22, "wrong owner")],
            ) as preload,
            activity_observer(observer),
        ):
            pages = wiki.read_current_page_ids(self.site, [42, 41, 42])
        assert [page.revision.text for page in pages] == [
            "new talk",
            "saved article",
        ]
        assert pages[0].revision.revision_id == 13
        assert pages[0].revision.timestamp == _STAMP
        actual.get_revision.assert_called_once_with(13)
        assert preload.call_args.kwargs == {"groupsize": 50}
        assert [page.title() for page in preload.call_args.args[0]] == [
            "Talk:Game",
        ]
        assert [call.args[0] for call in observer.call_args_list] == [
            "source_read",
            "source_loaded",
        ]
        assert observer.call_args_list[0].args[1]["references"] == [
            {"kind": "page_id", "value": "42"},
        ]
        assert self.store.verified_text(13, page_id=42) == "new talk"
        assert self.store.verified_text(22) is None

    def test_hidden_and_wrong_owner_are_never_reused(self) -> None:
        """Reject hidden content and saved bodies with another owner."""
        self._save(41, 11, "formerly visible")
        self._save(99, 12, "wrong owner")
        metadata = {
            "Game": _metadata(41, 11, "Game", visible=False),
            "Talk:Game": _metadata(42, 12, "Talk:Game"),
        }
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(
                wiki,
                "current_title_revisions",
                return_value=metadata,
            ),
            patch.object(
                wiki,
                "read_pages",
                return_value=[_page("Talk:Game", 42, 12, "fresh")],
            ) as download,
        ):
            hidden, talk = wiki.read_current_pages(
                self.site,
                ["Game", "Talk:Game"],
            )
        download.assert_called_once_with(self.site, ["Talk:Game"])
        assert hidden.revision is None
        assert talk.revision.text == "fresh"
        assert self.store.verified_text(11) is None
        assert self.store.verified_text(12, page_id=42) == "fresh"

    def test_api_hidden_body_invalidates_the_saved_copy(self) -> None:
        """Keep hidden text unavailable after a stale replica check."""
        self._save(41, 11, "formerly visible")
        live = _page("Game", 41, 11, None)
        live.get_revision.return_value = Revision(
            revid=11,
            slots={"main": {"texthidden": ""}},
        )
        with (
            patch.object(
                wiki,
                "current_title_revisions",
                side_effect=[OSError(), {"Game": _metadata(41, 11, "Game")}],
            ),
            patch.object(wiki, "read_pages", return_value=[live]) as download,
        ):
            for _ in range(2):
                with revision_text_cache(
                    None,
                    factory=lambda _wiki: self.store,
                ):
                    (page,) = wiki.read_current_pages(self.site, ["Game"])
                assert page.revision is None
        assert download.call_count == 2
        assert self.store.metadata(11)["status"] == "unavailable"
        assert self.store.verified_text(11) is None

    def test_api_omitted_body_keeps_saved_text(self) -> None:
        """Preserve saved text for an omitted live body."""
        self._save(41, 11, "saved body")
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(wiki, "current_title_revisions", side_effect=OSError),
            patch.object(
                wiki,
                "read_pages",
                return_value=[_page("Game", 41, 11, None)],
            ),
        ):
            (page,) = wiki.read_current_pages(self.site, ["Game"])
        assert page.revision is None
        assert self.store.verified_text(11) == "saved body"

    def test_id_without_joined_metadata_uses_the_live_identity(self) -> None:
        """Recover the live title when replica rows are absent."""
        page = _page("Talk:Moved", 42, 12, "moved")
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(wiki, "current_page_revisions", return_value={}),
            patch.object(
                self.site,
                "load_pages_from_pageids",
                create=True,
                return_value=[page],
            ) as identify,
            patch.object(
                wiki.pagegenerators,
                "PreloadingGenerator",
                return_value=[page],
            ),
        ):
            (actual,) = wiki.read_current_page_ids(self.site, [41, 42])
        identify.assert_called_once_with((41, 42))
        assert actual.title == "Talk:Moved"
        assert actual.revision.page_id == 42
        assert self.store.verified_text(12, page_id=42) == "moved"

    def test_replica_failure_keeps_missing_and_redirect_status(self) -> None:
        """Return live title results with current status and text."""
        redirect = "#REDIRECT [[Game]]"
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(wiki, "current_title_revisions", side_effect=OSError),
            patch.object(
                wiki,
                "read_pages",
                return_value=[
                    _page("Absent", 0, 0, None),
                    _page("Alias", 41, 11, redirect, redirect=True),
                ],
            ),
        ):
            absent, alias = wiki.read_current_pages(
                self.site,
                ["Absent", "Alias"],
            )
        assert absent == wiki.SourcePage(
            "Absent",
            0,
            redirect=False,
            revision=None,
        )
        assert alias.redirect
        assert alias.revision.text == redirect
        assert self.store.verified_text(11, page_id=41) == redirect

    def test_live_bodies_above_the_store_bound_remain_readable(self) -> None:
        """Use live text that exceeds the cache's byte limit."""
        body = "遊戲"
        with (
            revision_text_cache(None, factory=lambda _wiki: self.store),
            patch.object(self.store, "text_byte_limit", 5),
            patch.object(wiki, "current_title_revisions", return_value={}),
            patch.object(
                wiki,
                "read_pages",
                return_value=[_page("Game", 41, 11, body)],
            ),
        ):
            (actual,) = wiki.read_current_pages(self.site, ["Game"])
        assert actual.revision.text == body
        assert self.store.metadata(11) is None
