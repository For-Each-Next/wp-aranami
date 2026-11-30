"""Verify Chinese Wikipedia draft submission evidence offline."""

import datetime as dt
from unittest import TestCase

from pywikibot import Page
from wiki_fixtures import OfflineSite

from tasks.zhwiki.afc import parse_afc


class ArticlesForCreationTests(TestCase):
    """Tie the active template to its own submitter and timestamp."""

    def setUp(self) -> None:
        """Provide offline draft and user namespaces."""
        self.site = OfflineSite("zh", "wikipedia")
        self.draft = Page(self.site, "Draft:Example game")

    def test_resubmission_after_the_older_notices(self) -> None:
        """Find a submission appended by the wiki form."""
        text = (
            "{{AFC submission|d|N|u=First editor|ns=118|"
            "ts=20260921220000|declinets=20261001220000}}\n"
            "{{AFC submission|t||ts=20260830150000|u=Draft author}}\n"
            "== Gameplay ==\nDraft content.\n"
            "{{模板:AfC_submission|||ts=20261031185541|u=Second editor|"
            "ns=118|a=Submitting editor}}"
        )
        evidence = parse_afc(self.draft, text)
        assert evidence is not None
        assert evidence.kind == "afc"
        assert evidence.nominator == "Second editor"
        assert evidence.started_at == dt.datetime(
            2026, 10, 31, 18, 55, 41, tzinfo=dt.UTC
        )

    def test_reviewing_preserves_submission_metadata(self) -> None:
        """Use the active review notice's original submission fields."""
        text = (
            "{{AFC submission||u=Other|ts=20261103143000}}\n"
            "{{Afc submission|R|ns=2|u=~2026-12345-1|"
            "ts=20261103143000|reviewts=20261104100000|reviewer=Reviewer}}"
        )
        evidence = parse_afc(Page(self.site, "User:Editor/Sandbox"), text)
        assert evidence is not None
        assert evidence.nominator == "~2026-12345-1"
        assert evidence.started_at == dt.datetime(
            2026, 11, 3, 14, 30, tzinfo=dt.UTC
        )

    def test_outcome_supersedes_the_pending_notice(self) -> None:
        """Ignore stale queue matches for inactive submissions."""
        for status in ("d|reject=yes", "m|Other title", "DRV"):
            with self.subTest(status=status):
                text = (
                    "{{AFC submission||u=Original|ts=20261103143000}}\n"
                    f"{{{{AFC submission|{status}|ts=20261103143000}}}}"
                )
                assert parse_afc(self.draft, text) is None

    def test_examples_and_published_articles_are_ineligible(self) -> None:
        """Exclude quoted, transcluded, or demonstration markup."""
        text = (
            "<!-- {{AFC submission|}} -->\n"
            "<blockquote>{{AFC submission|}}</blockquote>\n"
            "{{Example|{{AFC submission|}}}}\n"
            "{{:AFC submission|}}\n"
            "{{:Draft:Another draft}}\n"
            "{{AFC submission|demo=1}}"
        )
        assert parse_afc(self.draft, text) is None
        article = Page(self.site, "Example game")
        assert parse_afc(article, "{{AFC submission||ns=118}}") is None

    def test_missing_or_invalid_fields_stay_unknown(self) -> None:
        """Keep a waiting state when opening fields are unknown."""
        evidence = parse_afc(
            self.draft,
            "{{AFC submission||ts=20260230143000|u=[[User:Editor]]|"
            "a=Another editor}}",
        )
        assert evidence is not None
        assert evidence.nominator is None
        assert evidence.started_at is None

    def test_effective_parameters_follow_mediawiki(self) -> None:
        """Use the final exact key and support legacy IP submissions."""
        evidence = parse_afc(
            self.draft,
            "{{:Template:AFC submission|u=Old|u=2001:db8::1|U=Ignored}}",
        )
        assert evidence is not None
        assert evidence.nominator == "2001:db8::1"
