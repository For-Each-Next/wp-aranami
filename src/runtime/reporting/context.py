"""Publish rendered report proposals through runtime execution state.

Jobs read their destination pages and render runtime-prepared metadata.
This module coordinates destination checks, saves and attribution.
The runtime owns task state, logs and data retention.
"""

from __future__ import annotations

import datetime as dt
import logging
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

import pywikibot

from data.publication import ProposedEdit
from data.runtime.logs import open_run_log
from runtime.observability.execution import RuntimeContext, routine_run
from shared.identity import configure_pywikibot
from updater.edit_summary import EditSummary
from updater.publisher import confirm_unchanged, save_edit

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from data.publication import PublicationOutcome

_LOGGER = logging.getLogger(__name__)


def _attributed(edit: ProposedEdit) -> ProposedEdit:
    """Add the same summary attribution to a proposal and its receipt.

    Returns:
        Proposal carrying the full summary for the wiki edit.
    """
    return replace(edit, summary=EditSummary.with_attribution(edit.summary))


class JobContext(RuntimeContext[ProposedEdit]):
    """Publish destination edits using runtime-owned lifecycle state."""

    def publish(self, edit: ProposedEdit) -> bool:
        """Format attribution and delegate durable publication tracking.

        Args:
            edit: Rendered content for this job's destination page.

        Returns:
            Whether a live edit was saved or verified unchanged.
        """
        return self.publish_proposal(_attributed(edit), save_edit)

    def publish_unchanged(
        self,
        edits: Sequence[ProposedEdit],
    ) -> tuple[set[str], dict[str, Exception]]:
        """Retain proposals and verify unchanged destination revisions.

        Args:
            edits: Byte-identical proposals with distinct report keys.

        Returns:
            Titles confirmed unchanged and exceptions by destination.
        """
        confirmed: set[str] = set()
        failures: dict[str, Exception] = {}
        with ExitStack() as retained:
            pending = {}
            # Acquire locks in the same order when another run overlaps.
            for edit in sorted(edits, key=lambda edit: edit.report_key or ""):
                try:
                    publish = retained.enter_context(
                        self.retain_proposal(_attributed(edit)),
                    )
                except Exception as error:  # ruff: ignore[blind-except] - Return each failure to the routine.
                    failures[edit.title] = error
                else:
                    if publish is not None:
                        pending[edit.title] = (edit, publish)
            outcomes = confirm_unchanged([
                edit for edit, _ in pending.values()
            ])

            def verify(edit: ProposedEdit) -> PublicationOutcome:
                """Confirm this proposal with the batch or a text read.

                Returns:
                    Confirmed unchanged publication outcome.
                """
                return outcomes.get(edit.title) or save_edit(
                    edit,
                    check_revision=False,
                )

            # Record matching heads before fallback network requests.
            for title in sorted(
                pending,
                key=lambda title: title not in outcomes,
            ):
                _, publish = pending[title]
                try:
                    publish(verify)
                except Exception as error:  # ruff: ignore[blind-except] - Return each failure to the routine.
                    failures[title] = error
                else:
                    confirmed.add(title)
        return confirmed, failures


@contextmanager
def job_run(
    name: str,
    *,
    dry: bool = False,
    context: JobContext | None = None,
) -> Iterator[JobContext]:
    """Delegate a routine lifecycle and publish through its context.

    Args:
        name: Configured routine identifier.
        dry: Suppress writes for a standalone invocation.
        context: Parent execution context, whose mode overrides dry.

    Yields:
        Destination publisher backed by the runtime runtime.
    """
    if context is None:
        configure_pywikibot()
    with open_run_log():
        active = context or JobContext(
            pywikibot.Site("zh", "wikipedia"),
            dt.datetime.now(dt.UTC).date(),
            dry,
        )
        try:
            with routine_run(name, active):
                if active.dry:
                    print(  # ruff: ignore[print]
                        f"Dry run: executing runtime.reporting.{name}.run()",
                        flush=True,
                    )
                yield active
        finally:
            if context is None:
                active.write_report()
