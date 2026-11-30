"""Test promotion history precedence and date evidence on enwiki."""

from unittest import TestCase

from wiki_fixtures import OfflineSite

from tasks.enwiki import quality_dates as en_dates


class TestQualityMilestones(TestCase):
    """Check English promotion history and template fallbacks."""

    @staticmethod
    def test_history_action_order_overrides_calendar_order() -> None:
        """Select re-promotions using history action order."""
        text = (
            "{{Article history|currentstatus=FA"
            "|action1=FAC|action1result=promoted|action1date=1 January 2024"
            "|action1oldid=123456"
            "|action2=FAC|action2result=failed|action2date=1 January 2025"
            "|action3=FAC|action3result=promoted|action3date=1 January 2023"
            "|action3oldid=654321}}"
        )
        latest = en_dates.extract_milestone(
            text,
            "FA",
            most_recent=True,
            site=OfflineSite("en", "wikipedia"),
        )
        earliest = en_dates.extract_milestone(
            text,
            "FA",
            most_recent=False,
            site=OfflineSite("en", "wikipedia"),
        )
        assert latest is not None
        assert earliest is not None
        assert (latest.date, latest.oldid) == ("2023-01-01", "654321")
        assert earliest.date == "2024-01-01"

    @staticmethod
    def test_english_ga_template_supplies_promotion_date() -> None:
        """Use English GA's documented date and oldid fields."""
        text = (
            "{{Article history|action1=GAN|action1result=failed"
            "|action1date=1 January 2020}}\n"
            "{{GA|February 2, 2021|oldid=123456}}"
        )
        milestone = en_dates.extract_milestone(
            text,
            "GA",
            most_recent=True,
            site=OfflineSite("en", "wikipedia"),
        )
        assert milestone is not None
        assert milestone.date == "2021-02-02"
        assert milestone.oldid == "123456"
        assert milestone.source == "status_template"

    @staticmethod
    def test_ga_reassessment_kept_does_not_reset_listing_date() -> None:
        """Exclude retention decisions from promotion dates."""
        text = (
            "{{Article history|currentstatus=GA"
            "|action1=GAR|action1result=kept"
            "|action1date=3 March 2023}}"
        )
        milestone = en_dates.extract_milestone(
            text,
            "GA",
            most_recent=True,
            site=OfflineSite("en", "wikipedia"),
        )
        assert milestone is None

    @staticmethod
    def test_gar_listing_supplies_a_promotion_date() -> None:
        """Accept a reassessment that explicitly listed the article."""
        text = (
            "{{Article history|currentstatus=GA|action1=GAR"
            "|action1result=listed|action1date=3 March 2023}}"
        )
        english = en_dates.extract_milestone(
            text,
            "GA",
            site=OfflineSite("en", "wikipedia"),
        )
        assert english is not None
        assert english.date == "2023-03-03"

    @staticmethod
    def test_incomplete_dates_are_not_filled_with_defaults() -> None:
        """Leave dates without a year, month, or day unresolved."""
        for value in ("January 2024", "January 3", "2024"):
            text = (
                "{{Article history|action1=GAN|action1result=listed"
                f"|action1date={value}" + "}}"
            )
            assert (
                en_dates.extract_milestone(
                    text,
                    "GA",
                    site=OfflineSite("en", "wikipedia"),
                )
                is None
            )

    @staticmethod
    def test_display_names_are_not_action_aliases() -> None:
        """Reject human labels absent from the module config aliases."""
        text = (
            "{{Article history|action1=good article nominee"
            "|action1result=listed|action1date=3 March 2023}}"
        )
        assert (
            en_dates.extract_milestone(
                text,
                "GA",
                site=OfflineSite("en", "wikipedia"),
            )
            is None
        )
