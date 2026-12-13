"""Verify configured publication targets use runtime-prepared data."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from importlib import reload
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from pywikibot.page import Revision

from data.reports import ReportResult
from data.runtime.report_membership import MembershipReport
from runtime.reporting import (
    assessment_lists,
    dyks,
    enwp_key_articles,
    new_pages,
)
from shared.config import TASK_DEFINITIONS
from shared.support.regions import managed_region
from tasks.enwiki.key_articles import ReportData


def _context() -> Mock:
    """Provide a live publisher with explicit confirmed-save behavior.

    Returns:
        Isolated context targeting Chinese Wikipedia.
    """
    context = Mock(today=date(2026, 10, 3), dry=False)
    context.site.dbName.return_value = "zhwiki"
    context.publish.return_value = True
    context.confirmed_revision.return_value = 123
    context.report_attempt.side_effect = lambda _title: nullcontext()
    return context


def _new_pages(context: Mock) -> Mock:
    """Provide runtime discovery metadata without making source reads.

    Args:
        context: Context whose anchor date defines the completed record.

    Returns:
        Prepared daily facts sufficient for publication coordination.
    """
    return Mock(
        filled_dates={context.today},
        latest_date=context.today,
        articles=1,
        non_articles=0,
        result=ReportResult("new-pages", {}, provenance={"revision": 123}),
    )


class TestJobDestinations(TestCase):
    """Check target overrides preserve runtime data scope."""

    def setUp(self) -> None:
        """Isolate disposable membership checkpoints."""
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch("pathlib.Path.cwd", return_value=Path(directory)),
        )

    @staticmethod
    def test_configured_destination_becomes_the_job_default() -> None:
        """Use central configuration when a job is loaded."""
        context = _context()
        target = "User:Example/Configured new pages"
        definition = replace(
            TASK_DEFINITIONS["new_pages"],
            pages={"report": target},
        )
        try:
            with patch.dict(TASK_DEFINITIONS, {"new_pages": definition}):
                reload(new_pages)
                with (
                    patch.object(
                        new_pages,
                        "job_run",
                        return_value=nullcontext(context),
                    ),
                    patch.object(
                        new_pages,
                        "read_pages",
                        return_value=[
                            Mock(
                                text=managed_region("new-pages", ""),
                                latest_revision=Revision(
                                    revid=123,
                                    timestamp="2026-10-02T22:00:00Z",
                                ),
                            ),
                        ],
                    ) as read,
                    patch.object(
                        new_pages.data,
                        "prepare_report",
                        return_value=_new_pages(context),
                    ),
                    patch.object(new_pages.data, "completion"),
                    patch.object(
                        new_pages,
                        "update_text",
                        return_value=managed_region("new-pages", "Updated"),
                    ),
                ):
                    new_pages.run(context=context)
                read.assert_called_once_with(context.site, [target])
                assert context.publish.call_args.args[0].title == target
        finally:
            reload(new_pages)

    @staticmethod
    def test_new_pages_custom_destination_preserves_keyword_scope() -> None:
        """Pass destination text to runtime and keep discovery scope."""
        context = _context()
        target = "User:Example/New pages"
        original = managed_region("new-pages", "Existing")
        updated = managed_region("new-pages", "Updated")
        prepared = _new_pages(context)
        with (
            patch.object(
                new_pages,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                new_pages,
                "read_pages",
                return_value=[
                    Mock(
                        text=original,
                        latest_revision_id=123,
                        latest_revision=Revision(
                            revid=123,
                            timestamp="2026-10-02T22:00:00Z",
                        ),
                    ),
                ],
            ) as read,
            patch.object(
                new_pages.data,
                "prepare_report",
                return_value=prepared,
            ) as prepare,
            patch.object(new_pages.data, "completion"),
            patch.object(
                new_pages,
                "update_text",
                return_value=updated,
            ) as render,
        ):
            new_pages.run(title=target, context=context)
        read.assert_called_once_with(context.site, [target])
        assert prepare.call_args.args == (
            original,
            context.site,
            context.today,
        )
        assert prepare.call_args.kwargs["project"] == "电子游戏"
        render.assert_called_once_with(original, prepared)
        edit = context.publish.call_args.args[0]
        assert edit.original_revision == prepared.result.provenance["revision"]
        assert (edit.title, edit.text, edit.original_text) == (
            target,
            updated,
            original,
        )

    @staticmethod
    def test_dyk_destination_is_used_for_membership_identity() -> None:
        """Keep the caller's target in preparation and publication."""
        context = _context()
        target = "User:Example/DYK report"
        original = "Existing DYK content"
        changes = Mock(
            articles=1,
            nominees=0,
            added_articles=None,
            removed_nominees=None,
            new=(),
            passed=(),
            failed=(),
            removed=(),
        )
        prepared = Mock(result=None, changes=changes)
        with (
            patch.object(dyks, "job_run", return_value=nullcontext(context)),
            patch.object(
                dyks,
                "read_pages",
                return_value=[
                    Mock(
                        text=original,
                        latest_revision_id=123,
                        latest_revision=Revision(
                            revid=123,
                            timestamp="2026-10-02T22:00:00Z",
                        ),
                    ),
                ],
            ) as read,
            patch.object(
                dyks.data,
                "prepare_report",
                return_value=prepared,
            ) as prepare,
            patch.object(
                dyks,
                "update_text",
                return_value="Updated DYK content",
            ) as render,
            patch.object(dyks.data, "record_publication") as record,
        ):
            dyks.run(
                title=target,
                context=context,
            )
        read.assert_called_once_with(context.site, [target])
        prepare.assert_called_once_with(
            original,
            context.site,
            context.today,
            project="电子游戏",
            report_title=target,
            original_revision=123,
            persist=True,
        )
        render.assert_called_once_with(original, prepared)
        assert context.publish.call_args.args[0].title == target
        assert record.call_args.args[2] == target

    @staticmethod
    def test_assessment_custom_destination_preserves_category() -> None:
        """Keep discovery in runtime when overriding the edit target."""
        context = _context()
        target = "User:Example/Assessment report"
        config = assessment_lists.ASSESSMENT_LISTS[0][1]
        original = managed_region("assessment-list", "")
        assessments = pl.DataFrame()
        prepared = Mock(changes=Mock(added=(), removed=(), count=0))
        with (
            patch.object(
                assessment_lists,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                assessment_lists,
                "read_pages",
                return_value=[
                    Mock(
                        text=original,
                        latest_revision_id=123,
                        latest_revision=Revision(
                            revid=123,
                            timestamp="2026-10-02T22:00:00Z",
                        ),
                    ),
                ],
            ) as read,
            patch.object(
                assessment_lists,
                "read_assessments",
                return_value=assessments,
            ),
            patch.object(
                assessment_lists,
                "prepare_data",
                return_value=prepared,
            ) as prepare,
            patch.object(
                assessment_lists,
                "prepare_report",
                return_value=MembershipReport(original, {}),
            ) as render,
            patch.object(assessment_lists, "load_membership", return_value={}),
            patch.object(assessment_lists, "save_membership") as save,
        ):
            assessment_lists.run(lists=[(target, config)], context=context)
        read.assert_called_once_with(context.site, [target])
        prepare.assert_called_once_with(
            context.site,
            config,
            original,
            assessments=assessments,
            previous_members={},
        )
        render.assert_called_once_with(prepared, original)
        assert context.publish.call_args.args[0].title == target
        save.assert_called_once_with(context.site, target, 123, {})

    @staticmethod
    def test_english_destinations_preserve_report_specs() -> None:
        """Preserve selection and layout when overriding targets."""
        context = _context()
        targets = {
            name: f"User:Example/{name}"
            for name in enwp_key_articles.REPORT_TARGETS
        }
        originals = [
            managed_region(spec.membership_region, "")
            if spec.membership_region is not None
            else "old"
            for spec in enwp_key_articles.REPORT_SPECS
        ]
        data = ReportData(
            rows=pl.DataFrame(
                schema={"en_importance": pl.String, "en_class": pl.String},
            ),
            old_articles={name: {} for name in targets},
            linked_titles={},
        )
        snapshot = Mock(
            manifest={
                "metadata": {
                    "boundary_date": "2026-10-03",
                    "snapshot_date": "2026-10-02",
                    "scheduled_for": "2026-10-03T00:00:00+00:00",
                },
                "generation": "fixture",
                "sha256": "a" * 64,
                "calculated_at": "2026-10-03T00:00:12+00:00",
            },
            tables={
                "members": pl.DataFrame(
                    schema=enwp_key_articles.project_data.SCHEMA
                )
            },
        )
        with (
            patch.object(
                enwp_key_articles,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                enwp_key_articles, "get_snapshot", return_value=snapshot
            ),
            patch.object(
                enwp_key_articles.project_data,
                "read_snapshot",
                return_value=snapshot,
            ),
            patch.object(
                enwp_key_articles,
                "read_pages",
                return_value=[Mock(text=original) for original in originals],
            ) as read,
            patch.object(
                enwp_key_articles,
                "prepare_reports",
                return_value=data,
            ) as prepare,
            patch.object(
                enwp_key_articles.reports,
                "build_reports",
                return_value=dict.fromkeys(targets, "new"),
            ),
            patch.object(
                enwp_key_articles.reports,
                "build_edit_summary",
                return_value="updated",
            ),
        ):
            enwp_key_articles.run(targets=targets, context=context)
        read.assert_called_once_with(context.site, list(targets.values()))
        assert prepare.call_args.args[1] == tuple(
            spec.definition for spec in enwp_key_articles.REPORT_SPECS
        )
        assert [
            call.args[0].title for call in context.publish.call_args_list
        ] == list(targets.values())
        assert [
            call.args[0].original_text
            for call in context.publish.call_args_list
        ] == originals
