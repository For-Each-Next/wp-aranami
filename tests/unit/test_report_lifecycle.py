"""Verify metadata around report preparation, storage, and saves."""

# Preserve the suite's standard unittest exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import hashlib
import json
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from pywikibot.exceptions import (
    EditConflictError,
    NoPageError,
    PageCreatedConflictError,
)
from pywikibot.page import Revision

from data.dyk import DykChanges, PreparedDyk
from data.paths import artifact_path
from data.reports import ReportBundle, ReportResult, ReportStore, report_key
from data.revisions import RevisionStore
from data.runtime.report_membership import MembershipReport
from data.runtime.status import read_status, target_key
from runtime.observability.execution import RuntimeContext, routine_run
from runtime.reporting import JobContext, ProposedEdit, assessment_lists, dyks
from shared.config import TASK_DEFINITIONS
from shared.sources import wiki
from shared.sources.revisions import revision_text_cache


def _context(*, dry: bool = False) -> JobContext:
    """Create a publication context with explicit offline wiki identity.

    Returns:
        Frontend publisher using runtime lifecycle and storage behavior.
    """
    site = Mock()
    site.dbName.return_value = "zhwiki"
    return JobContext(site, dt.date(2026, 10, 20), dry=dry)


def _edit(context: RuntimeContext, title: str) -> ProposedEdit:
    """Build one complete structured proposal without source access.

    Args:
        context: Caller selecting the destination wiki.
        title: Exact destination title recorded in status and storage.

    Returns:
        Proposal whose prepared result requires durable storage.
    """
    return ProposedEdit(
        site=context.site,
        title=title,
        text="Prepared report text",
        summary="Updated report.",
        original_text="Previous report text",
        report_key=report_key("fixture", "zhwiki", title),
        result=ReportResult(
            "fixture",
            {"articles": pl.DataFrame({"title": ["Example"]})},
        ),
    )


def _page_revision(text: str, revision: int) -> Mock:
    """Supply a metadata-only revision and count any fallback text read.

    Returns:
        Page with readable, ordinary destination evidence.
    """
    page = Mock(latest_revision_id=revision)
    page.exists.return_value = True
    page.isRedirectPage.return_value = False
    page.get.return_value = text
    page.get_revision.return_value = Revision(
        revid=revision,
        sha1=hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
    )
    return page


class TestReportLifecycle(TestCase):
    """Retain page outcomes independently of diagnostic logs."""

    @override
    def setUp(self) -> None:
        """Isolate outputs while keeping real publication tracking."""
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.enterContext(patch("pathlib.Path.cwd", return_value=self.root))
        self.enterContext(
            patch(
                "runtime.observability.execution.open_run_log",
                return_value=nullcontext(),
            ),
        )
        self.enterContext(
            patch(
                "runtime.reporting.context.open_run_log",
                return_value=nullcontext(),
            ),
        )

    def _status(self, title: str) -> dict[str, object]:
        """Read authoritative metadata for one destination.

        Returns:
            Exact runtime record without interpreting diagnostic logs.
        """
        return read_status(self.root)["publications"][
            target_key("zhwiki", title)
        ]

    def _assessment_inputs(
        self,
        context: JobContext,
    ) -> tuple[assessment_lists.Inputs, dict[str, Mock]]:
        """Run real publication against fixture assessment inputs.

        Returns:
            Saved inputs and live metadata by target.
        """
        text = "Manual page text\nGenerated members\n"
        lists = assessment_lists.ASSESSMENT_LISTS
        inputs = {
            title: (revision, config)
            for revision, (title, config) in enumerate(lists, 100)
        }
        pages = {
            title: _page_revision(text, revision)
            for title, (revision, _) in inputs.items()
        }
        self.enterContext(
            patch.object(
                assessment_lists,
                "analyze",
                return_value=Mock(
                    changes=Mock(added=[], removed=[], count=1),
                    preview_members={"Game": 1},
                ),
            ),
        )
        self.enterContext(
            patch.object(
                assessment_lists,
                "prepare_report",
                return_value=MembershipReport(
                    text,
                    {"Game": 1},
                    ReportResult(
                        "assessment-lists",
                        {"articles": pl.DataFrame({"title": ["Game"]})},
                    ),
                ),
            ),
        )
        self.enterContext(
            patch(
                "updater.publisher.pywikibot.Page",
                side_effect=lambda _site, title: pages[title],
            ),
        )
        self.enterContext(
            patch.object(
                assessment_lists,
                "project_snapshot_references",
                return_value=[
                    {
                        "wiki": "zhwiki",
                        "project": "电子游戏",
                        "snapshot_date": "2026-10-19",
                    }
                ],
            ),
        )

        def preload(
            requested: dict[Mock, ProposedEdit],
            *,
            groupsize: int,
            content: bool,
        ) -> list[Mock]:
            """Require complete proposals before the metadata request.

            Returns:
                Current revisions from one metadata-only request.
            """
            assert groupsize >= len(requested)
            assert content is False
            for edit in requested.values():
                bundle = ReportStore().read(edit.report_key, locked=True)
                assert bundle is not None
                assert bundle.wikitext == edit.text
                assert bundle.manifest["publication"]["state"] == "unconfirmed"
            return list(requested)

        context.site.preloadpages.side_effect = preload
        return (
            pl.DataFrame(),
            {
                title: (text, revision, (config, {}, {}, ""))
                for title, (revision, config) in inputs.items()
            },
        ), pages

    def test_six_unchanged_assessment_lists_share_one_metadata_query(
        self,
    ) -> None:
        """Confirm scheduled targets without a second text read."""
        context = _context()
        inputs, pages = self._assessment_inputs(context)
        assessment_lists.run(context=context, inputs=inputs)

        context.site.preloadpages.assert_called_once()
        assert len(context.site.preloadpages.call_args.args[0]) == len(pages)
        for title, page in pages.items():
            page.get.assert_not_called()
            page.save.assert_not_called()
            assert self._status(title)["outcome"] == "unchanged"
            assert self._status(title)["confirmed_edits"] == 0
            key = report_key("assessment-lists", "zhwiki", title)
            bundle = ReportStore().read(key)
            assert bundle is not None
            assert bundle.manifest["publication"]["state"] == "unchanged"
        assert context.tasks[0].report_date == dt.date(2026, 10, 19)

    def test_assessment_list_conflict_falls_back_and_retries(self) -> None:
        """Recheck a changed head and preserve other lists' receipts."""
        context = _context()
        inputs, pages = self._assessment_inputs(context)
        title = next(iter(pages))
        changed = pages[title]
        changed.latest_revision_id += 20
        changed.get.return_value = "Manual edit made during report preparation"

        with self.assertRaises(ExceptionGroup):
            assessment_lists.run(context=context, inputs=inputs)

        changed.get.assert_called_once_with(force=True)
        changed.save.assert_not_called()
        assert self._status(title)["outcome"] == "failed"
        assert context.tasks[0].report_date is None
        key = report_key("assessment-lists", "zhwiki", title)
        failed = ReportStore().read(key)
        assert failed is not None
        assert failed.manifest["publication"]["state"] == "unconfirmed"
        for other, page in pages.items():
            if other != title:
                page.get.assert_not_called()
                assert self._status(other)["outcome"] == "unchanged"

        retry = _context()
        retry.site = context.site
        changed.latest_revision_id += 1
        changed.get.return_value = inputs[1][title][0]
        assessment_lists.run(context=retry, inputs=inputs)
        attempts = 2
        assert changed.get.call_count == attempts
        assert retry.site.preloadpages.call_count == attempts
        changed.save.assert_not_called()
        assert self._status(title)["outcome"] == "unchanged"
        assert retry.tasks[0].report_date == dt.date(2026, 10, 19)

    def test_assessment_list_dry_run_skips_batched_queries(self) -> None:
        """Retain preview bundles without querying destinations."""
        context = _context(dry=True)
        inputs, pages = self._assessment_inputs(context)
        assessment_lists.run(context=context, inputs=inputs)

        context.site.preloadpages.assert_not_called()
        for title, page in pages.items():
            page.get.assert_not_called()
            page.save.assert_not_called()
            key = report_key("assessment-lists", "zhwiki", title)
            assert ReportStore().read(key) is None
            assert ReportStore(dry=True).read(key) is not None

    def test_edit_conflict_uses_checked_base_revision(self) -> None:
        """Keep a concurrent manual edit after the full text check."""
        context = _context()
        edit = _edit(context, "Wikipedia:Concurrent report fixture")
        revision = 120
        page = _page_revision(edit.original_text, revision)
        page.save.side_effect = EditConflictError(1)
        with (
            patch("updater.publisher.pywikibot.Page", return_value=page),
            self.assertRaises(EditConflictError),
        ):
            context.publish(edit)

        page.get.assert_called_once_with(force=True)
        page.save.assert_called_once_with(
            summary=context.edits[0].summary,
            baserevid=revision,
            nocreate=True,
            recreate=False,
        )
        assert self._status(edit.title)["confirmed_edits"] is None
        bundle = ReportStore().read(edit.report_key)
        assert bundle is not None
        assert bundle.manifest["publication"]["state"] == "unconfirmed"

    def test_creation_conflict_uses_create_only(self) -> None:
        """Prevent overwriting a page that appeared since preflight."""
        context = _context()
        edit = replace(
            _edit(context, "Wikipedia:New report fixture"),
            original_text="",
        )
        page = Mock()
        page.get.side_effect = NoPageError(1)
        page.save.side_effect = PageCreatedConflictError(1)
        with (
            patch("updater.publisher.pywikibot.Page", return_value=page),
            self.assertRaises(PageCreatedConflictError),
        ):
            context.publish(edit)

        page.save.assert_called_once_with(
            summary=context.edits[0].summary,
            createonly=True,
        )
        assert self._status(edit.title)["confirmed_edits"] is None

    def test_save_without_new_revision_keeps_unconfirmed_proposal(
        self,
    ) -> None:
        """An unchanged Pywikibot revision cannot confirm a new edit."""
        context = _context()
        edit = _edit(context, "Wikipedia:Missing save receipt fixture")
        page = _page_revision(edit.original_text, 119)
        with (
            patch("updater.publisher.pywikibot.Page", return_value=page),
            self.assertRaisesRegex(
                RuntimeError, "did not confirm a new revision"
            ),
        ):
            context.publish(edit)

        assert self._status(edit.title)["confirmed_edits"] is None
        bundle = ReportStore().read(edit.report_key)
        assert bundle is not None
        assert bundle.manifest["publication"]["state"] == "unconfirmed"

    @staticmethod
    def test_unavailable_revision_digest_requires_text() -> None:
        """Use full text when current metadata has no public digest."""
        context = _context()
        edit = _edit(context, "Wikipedia:Hidden digest fixture")
        revision = 117
        edit = replace(
            edit, text=edit.original_text, original_revision=revision
        )
        page = _page_revision(edit.text, revision)
        page.get_revision.return_value = Revision(
            revid=revision, sha1hidden=True
        )
        context.site.preloadpages.side_effect = lambda pages, **_: list(pages)
        with patch("updater.publisher.pywikibot.Page", return_value=page):
            assert context.publish(edit) is True
        context.site.preloadpages.assert_called_once()
        page.get.assert_called_once_with(force=True)
        page.save.assert_not_called()

    def test_unavailable_or_superseded_dyk_cycle_never_saves(self) -> None:
        """Check SQL evidence at acquisition and publication."""
        now = dt.datetime(2026, 10, 20, 12, tzinfo=dt.UTC)
        context = _context()
        with (
            patch.object(dyks.project_base, "observed_at", return_value=None),
            patch.object(dyks, "read_destination") as read,
            self.assertRaisesRegex(ValueError, "committed observation"),
        ):
            dyks.fetch(context.site, now, cycle=now)
        read.assert_not_called()
        stale = Mock(
            result=ReportResult(
                "dyk", {}, provenance={"observed_at": now.isoformat()}
            )
        )
        with (
            patch.object(
                dyks.project_base,
                "observed_at",
                return_value=now + dt.timedelta(minutes=15),
            ),
            self.assertRaisesRegex(ValueError, "Superseded DYK"),
        ):
            dyks.run(context=context, inputs=("Text", 118, stale))
        assert not context.edits

    def test_unchanged_dyk_reuses_retained_text_and_checks_live_metadata(
        self,
    ) -> None:
        """Use one metadata request with the warm revision cache."""
        context = _context()
        now = dt.datetime(2026, 10, 20, 12, tzinfo=dt.UTC)
        title = TASK_DEFINITIONS["dyks"].pages["report"]
        text = "Retained DYK report text\n"
        revision = 118
        page_id = 25
        page = _page_revision(text, revision)
        revisions = RevisionStore.for_wiki(self.root, "zhwiki")
        revisions.put_content({
            "revision_id": revision,
            "page_id": page_id,
            "sha1": page.get_revision.return_value.sha1,
            "text": text,
        })
        prepared = PreparedDyk(
            completed=pl.DataFrame(),
            nominations=pl.DataFrame(),
            statistics=(),
            members={},
            previous_members={},
            changes=DykChanges(0, 0, (), (), (), ()),
            result=ReportResult(
                "dyk",
                {},
                provenance={"observed_at": now.isoformat()},
            ),
            content_unchanged=True,
        )
        metadata = {
            "page_id": page_id,
            "revision_id": revision,
            "title": title,
            "namespace": 102,
            "redirect": False,
            "timestamp": now,
            "parent_id": revision - 1,
            "text_visible": True,
        }
        context.site.preloadpages.side_effect = lambda pages, **_: list(pages)
        with (
            revision_text_cache(None, factory=lambda _wiki: revisions),
            patch.object(
                wiki, "current_title_revisions", return_value={title: metadata}
            ) as lookup,
            patch.object(wiki, "read_pages") as body,
            patch.object(
                dyks.data, "prepare_report", return_value=prepared
            ) as prepare,
            patch("updater.publisher.pywikibot.Page", return_value=page),
            patch.object(dyks.project_base, "observed_at", return_value=now),
        ):
            inputs = dyks.fetch(context.site, now, cycle=now)
            dyks.run(context=context, inputs=inputs)
        lookup.assert_called_once_with(context.site, [title])
        body.assert_not_called()
        context.site.preloadpages.assert_called_once_with(
            {page: context.edits[0]},
            groupsize=50,
            content=False,
        )
        assert prepare.call_args.args[0] == text
        assert prepare.call_args.kwargs["original_revision"] == revision
        page.get.assert_not_called()
        page.save.assert_not_called()
        assert self._status(title)["outcome"] == "unchanged"

    def test_destination_read_failure_records_start_and_failed_result(
        self,
    ) -> None:
        """Keep attempted targets when destination reads fail."""
        context = _context()
        title = "Wikipedia:DYK fixture"
        failure = RuntimeError("destination unavailable")

        def fail_read(*_args: object) -> None:
            """Require a start record before a read failure."""
            assert self._status(title)["outcome"] == "running"
            raise failure

        with (
            patch.object(dyks, "read_pages", side_effect=fail_read),
            patch.object(dyks.data, "prepare_report") as prepare,
            self.assertRaisesRegex(RuntimeError, "destination unavailable"),
        ):
            dyks.run(context=context, title=title)
        record = self._status(title)
        assert record["outcome"] == "failed"
        assert record["confirmed_edits"] == 0
        assert record["finished_at"] is not None
        assert record["run_id"] == context.tasks[0].run_id
        prepare.assert_not_called()

    def test_acquisition_preparation_failure_records_known_zero_edits(
        self,
    ) -> None:
        """Record preparation errors before rendering or publication."""
        context = _context()
        title = "Wikipedia:Preparation fixture"
        with (
            patch.object(
                dyks,
                "read_pages",
                return_value=[Mock(text="Existing")],
            ),
            patch.object(
                dyks.data,
                "prepare_report",
                side_effect=RuntimeError("source failed"),
            ),
            patch.object(dyks, "update_text") as render,
            self.assertRaisesRegex(RuntimeError, "source failed"),
        ):
            dyks.run(context=context, title=title)
        assert self._status(title)["outcome"] == "failed"
        assert self._status(title)["confirmed_edits"] == 0
        render.assert_not_called()

    def test_no_proposal_and_deferred_preparation_have_explicit_outcomes(
        self,
    ) -> None:
        """Finalize checks and unavailable data without edits."""
        for outcome in ("not_attempted", "deferred"):
            context = _context()
            title = f"Wikipedia:{outcome} fixture"
            with (
                self.subTest(outcome=outcome),
                routine_run("pageviews", context),
            ):
                context.register_targets([title])
                assert self._status(title)["outcome"] == "queued"
                if outcome == "deferred":
                    context.defer("Source not ready")
            record = self._status(title)
            assert record["outcome"] == "deferred"
            assert record["confirmed_edits"] == 0
            assert record["started_at"] is None
            assert record["duration_seconds"] is None
            assert record["finished_at"] is not None

    def test_required_results_exist_before_confirmed_save_or_unchanged(
        self,
    ) -> None:
        """Retain data before publication and count actual edits."""
        for outcome, status, edits in (
            ("saved", "saved", 1),
            ("unchanged", "unchanged", 0),
        ):
            context = _context()
            title = f"Wikipedia:{outcome} fixture"
            proposal = _edit(context, title)

            def save(edit: ProposedEdit, expected: str = outcome) -> str:
                """Confirm retention before a simulated wiki result.

                Returns:
                    Explicit saved or unchanged publication evidence.
                """
                assert self._status(edit.title)["outcome"] == "running"
                directory = ReportStore(self.root / "data/parsed").data_path(
                    edit.report_key,
                )
                selected = json.loads(
                    (artifact_path(directory, "latest.json")).read_text(),
                )
                generation = directory / selected["latest"]
                manifest = json.loads(
                    (artifact_path(generation, "manifest.json")).read_text(),
                )
                assert (
                    artifact_path(generation, "report.wikitext").read_text()
                    == edit.text
                )
                assert manifest["publication"]["state"] == "unconfirmed"
                return expected

            with self.subTest(outcome=outcome), routine_run("dyks", context):
                context.register_targets([title])
                assert context.publish_proposal(proposal, save) is True
            record = self._status(title)
            assert record["outcome"] == status
            assert record["confirmed_edits"] == edits
            assert record["finished_at"] is not None

    def test_save_failure_keeps_unknown_edit_count_and_prepared_data(
        self,
    ) -> None:
        """Retain uncertain saves with unknown confirmed effects."""
        context = _context()
        title = "Wikipedia:Failed save fixture"
        proposal = _edit(context, title)
        save = Mock(side_effect=RuntimeError("save failed"))
        with (
            self.assertRaisesRegex(RuntimeError, "save failed"),
            routine_run("dyks", context),
        ):
            context.register_targets([title])
            context.publish_proposal(proposal, save)
        save.assert_called_once_with(proposal)
        record = self._status(title)
        assert record["outcome"] == "failed"
        assert record["confirmed_edits"] is None
        bundle = ReportStore().read(proposal.report_key)
        assert bundle is not None
        assert bundle.manifest["publication"]["state"] == "unconfirmed"

    def test_required_storage_failure_prevents_save_and_records_zero_edits(
        self,
    ) -> None:
        """Fail before publication when data cannot be stored."""
        context = _context()
        title = "Wikipedia:Storage fixture"
        save = Mock()
        with (
            patch.object(
                ReportStore,
                "write",
                side_effect=OSError("storage failed"),
            ),
            self.assertRaisesRegex(OSError, "storage failed"),
            routine_run("dyks", context),
        ):
            context.register_targets([title])
            context.publish_proposal(_edit(context, title), save)
        save.assert_not_called()
        record = self._status(title)
        assert record["outcome"] == "failed"
        assert record["confirmed_edits"] == 0

    def test_later_storage_failure_does_not_erase_a_confirmed_save(
        self,
    ) -> None:
        """Keep wiki success if later generation metadata fails."""
        context = _context()
        title = "Wikipedia:Saved metadata fixture"
        proposal = _edit(context, title)
        original = ReportStore.set_publication
        failure = OSError("outcome storage failed")

        def store_outcome(
            store: ReportStore,
            bundle: ReportBundle,
            state: str,
            **options: object,
        ) -> None:
            """Persist initial state and fail the outcome write."""
            if state == "saved":
                raise failure
            original(store, bundle, state, **options)

        save = Mock(return_value="saved")
        with (
            patch.object(
                ReportStore,
                "set_publication",
                autospec=True,
                side_effect=store_outcome,
            ),
            self.assertRaisesRegex(OSError, "outcome storage failed"),
            routine_run("dyks", context),
        ):
            context.register_targets([title])
            context.publish_proposal(proposal, save)
        save.assert_called_once_with(proposal)
        assert self._status(title)["outcome"] == "saved"
        assert self._status(title)["confirmed_edits"] == 1

    def test_first_target_success_survives_later_preparation_failure(
        self,
    ) -> None:
        """Keep completed pages when another target fails."""
        context = _context()
        first, second = "Wikipedia:First fixture", "Wikipedia:Second fixture"
        failure = RuntimeError("second preparation failed")
        with (
            self.assertRaisesRegex(RuntimeError, "second preparation failed"),
            routine_run("assessment_lists", context),
        ):
            context.register_targets([first, second])
            assert context.publish_proposal(
                _edit(context, first),
                Mock(return_value="saved"),
            )
            raise failure
        assert self._status(first)["outcome"] == "saved"
        assert self._status(first)["confirmed_edits"] == 1
        assert self._status(second)["outcome"] == "failed"
        assert self._status(second)["confirmed_edits"] == 0

    def test_preview_keeps_only_preview_data_and_no_public_status(
        self,
    ) -> None:
        """Keep dry-run datasets without public state or wiki writes."""
        context = _context(dry=True)
        title = "Wikipedia:Preview fixture"
        save = Mock()
        with routine_run("dyks", context):
            context.register_targets([title])
            assert (
                context.publish_proposal(_edit(context, title), save) is False
            )
        save.assert_not_called()
        assert not (self.root / "state").exists()
        assert not (self.root / "reports").exists()
        assert (self.root / "dry-run/data").is_dir()
