"""Check signed Chinese deletion discussions with local fixtures."""

# The fixtures retain the fullwidth punctuation of the source.
# ruff: file-ignore[ambiguous-unicode-character-string]

import datetime as dt
from unittest import TestCase
from urllib.parse import unquote, urlsplit

from wiki_fixtures import offline_site

from shared.review_sources import deletion_log_title
from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki.deletion_discussions import (
    inspect_deletion_log,
    observe_deletion_log,
)

_REVISION = 95891226


def _log(text: str, *, files: bool = False) -> SourcePage:
    """Create a readable daily log fixture.

    Returns:
        A page or file deletion log with its exact supplied body.
    """
    title = deletion_log_title(dt.date(2026, 11, 28), files=files)
    revision = RevisionContent(
        9670811,
        title,
        _REVISION,
        dt.datetime(2026, 11, 29, 1, 16, tzinfo=dt.UTC),
        "0000000000000000000000000000000000000000",
        text,
    )
    return SourcePage(title, 4, redirect=False, revision=revision)


class TestDeletionDiscussions(TestCase):
    """Keep observations attached to their exact daily sections."""

    @staticmethod
    def test_opening_account_and_original_anchor() -> None:
        """Read the November 28 example's alias-based signature."""
        title = "俠盜獵車手VI角色列表"
        source = _log(
            f"== [[:{title}]] ==\n"
            "{{刪除}}理據：unsourced.\n"
            ": 提交的維基人及時間：'''<span>[[U:Kurgenera|<math>k</math>]]"
            "<sup>[[UT:Kurgenera|留言]]</sup></span>''' "
            "2026年11月28日 (六) 02:47 (UTC)\n",
        )
        sections, closed = inspect_deletion_log(
            offline_site(),
            source,
            titles={title},
        )
        (evidence,) = sections[title]
        assert not closed
        assert evidence.started_at == "2026-11-28T02:47:00+00:00"
        assert evidence.nominator == "Kurgenera"
        assert evidence.source_revision_id == _REVISION
        assert urlsplit(evidence.source_url).query.endswith(
            f"oldid={_REVISION}"
        )
        assert unquote(evidence.source_url).endswith(f"#{title}")
        assert unquote(evidence.discussion_url).endswith(f"#{title}")
        assert (
            evidence.participant_count,
            evidence.delete_count,
            evidence.keep_count,
        ) == (0, 0, 0)

    @staticmethod
    def test_relisted_and_multiple_rounds() -> None:
        """Keep distinct live rounds and skip relist signatures."""
        source = _log("""\
== [[:Game]] ==
{{delh|k}}
: 提交的維基人及時間：[[User:Earlier]] 2026年11月3日 (二) 07:00 (UTC)
{{delf}}
== [[:Game]] ==
{{刪除}}理據：原提案。
: 提交的維基人及時間：[[User:Nominee]] 2026年11月5日 (四) 08:00 (UTC)
<!-- from Template:Relist -->
:<div class="xfd_relist">[[User:Admin]] 2026年11月28日 (六) 02:00 (UTC)</div>
:同意{{删除}}。--[[User:First]] 2026年11月28日 (六) 03:00 (UTC)
:<s>{{刪除}}</s>{{傾向保留}}。--[[UT:First]] 2026年11月28日 (六) 03:03 (UTC)
:{{Vk}}或{{合併}}。--[[User talk:Second]] 2026年11月28日 (六) 03:10 (UTC)
:請補充來源。--[[User:Third]] 2026年11月28日 (六) 03:12 (UTC)
:{{Vd}}。--[[Special:Contributions/Fourth]] 2026年11月28日 (六) 03:20 (UTC)
:不同意{{刪除}}。--[[User:Third]] 2026年11月28日 (六) 03:21 (UTC)
:{{vsk}}。--[[User:Fifth]] 2026年11月28日 (六) 03:22 (UTC)
:{{撤回}}。--[[User:Fifth]] 2026年11月28日 (六) 03:23 (UTC)
:再次建議{{刪除}}。--[[U:Nominee]] 2026年11月28日 (六) 04:00 (UTC)
<!-- {{删除}}。--[[User:Ghost]] 2026年11月28日 (六) 04:01 (UTC) -->
== [[:Game]] ==
<!-- {{Relist}} --><blockquote>{{Relist}}</blockquote>
<s><div class="xfd_relist">Older</div></s>
新一輪提案。--[[User:Later]] 2026年11月28日 (六) 04:03 (UTC)
""")
        sections, closed = inspect_deletion_log(
            offline_site(),
            source,
            titles={"Game"},
        )
        earlier, later = sections["Game"]
        assert closed == {"Game"}
        assert earlier.discussion_url.endswith("#Game_2")
        assert earlier.nominator == "Nominee"
        assert earlier.relisted
        assert earlier.started_at == "2026-11-05T08:00:00+00:00"
        assert (
            earlier.participant_count,
            earlier.delete_count,
            earlier.keep_count,
        ) == (5, 1, 1)
        assert later.discussion_url.endswith("#Game_3")
        assert later.nominator == "Later"
        assert not later.relisted

    @staticmethod
    def test_batch_with_shared_byline_and_individual_replies() -> None:
        """Attach a shared opening and per-page replies."""
        source = _log("""\
== 批量提刪 ==
=== [[:Category:Game media|遊戲媒體]] ===
* {{保留}}。--[[User:Only here]] 2026年11月28日 (六) 06:00 (UTC)
=== [[:Closed]] ===
{{delh|d}}
<hr>
:刪除。--[[User:Closer]] 2026年11月28日 (六) 06:02 (UTC)
{{delf}}
=== [[:Another game]] ===
* {{刪除}}。--[[User:Individual]] 2026年11月28日 (六) 06:03 (UTC)
----
:{{刪除}}理據：共同提案。
提报以上頁面的維基人及時間：<br id="no-new-title" />
[[User:Proposer]] 2026年11月26日 (四) 08:00 (UTC)
:全部{{刪除}}。--[[User:Shared opinion]] 2026年11月28日 (六) 07:00 (UTC)
== 批量提刪 ==
{{TalkendH|k}}
=== [[:Closed batch]] ===
{{DelF}}
""")
        found, closed = inspect_deletion_log(
            offline_site(),
            source,
            titles={
                "Category:Game media",
                "Closed",
                "Another game",
                "Closed batch",
            },
        )
        assert set(found) == {"Category:Game media", "Another game"}
        assert closed == {"Closed", "Closed batch"}
        (category,) = found["Category:Game media"]
        (article,) = found["Another game"]
        assert unquote(category.discussion_url).endswith("#遊戲媒體")
        assert article.discussion_url.endswith("#Another_game")
        assert category.nominator == article.nominator == "Proposer"
        assert (
            category.started_at
            == article.started_at
            == "2026-11-26T08:00:00+00:00"
        )
        assert (
            category.participant_count,
            category.delete_count,
            category.keep_count,
        ) == (2, 1, 1)
        assert (
            article.participant_count,
            article.delete_count,
            article.keep_count,
        ) == (2, 2, 0)

    @staticmethod
    def test_file_batch_with_individual_openings() -> None:
        """Find per-file signatures alongside uploader metadata."""
        source = _log(
            """\
== 批量提刪 ==
=== [[:File:Game.png]] ===
{{IfdFileInfo|Game.png}}，{{IfdUploader|Uploader}}<br>
:{{刪除}}：沒有提供來源。--[[User:Editor]] 2026年11月28日 (六) 13:00 (UTC)
::待查。--[[User:Respondent]] 2026年11月28日 (六) 13:24 (UTC)
=== [[:File:Dlc.png]] ===
{{IfdFileInfo|Dlc.png}}，{{IfdUploader|Uploader}}<br>
:{{暫時保留}}：改善中。--[[User:Other editor]] 2026年11月28日 (六) 14:00 (UTC)
""",
            files=True,
        )
        found, _ = inspect_deletion_log(
            offline_site(),
            source,
            titles={"File:Game.png", "File:Dlc.png"},
        )
        (game,) = found["File:Game.png"]
        (dlc,) = found["File:Dlc.png"]
        assert game.nominator == "Editor"
        assert unquote(game.discussion_url).endswith(
            "/Wikipedia:檔案存廢討論/記錄/2026/11/28#File:Game.png",
        )
        assert (
            game.participant_count,
            game.delete_count,
            game.keep_count,
        ) == (1, 0, 0)
        assert dlc.nominator == "Other editor"
        assert dlc.participant_count == 0

    @staticmethod
    def test_reports_the_signed_disposition_time() -> None:
        """Keep the closing signature separate from the vote count."""
        source = _log("""\
== [[:Game]] ==
{{Delh|k}}
:提交的維基人及時間：[[U:Proposer]] 2026年11月20日 00:00 (UTC)
:<div class="xfd_relist">[[U:Relister]] 2026年11月28日 00:00 (UTC)</div>
:{{保留}}。--[[U:Respondent]] 2026年11月28日 03:00 (UTC)
----
:保留。--[[U:Closer]] 2026年11月28日 05:00 (UTC)
{{Delf}}
== [[:Undated]] ==
{{delh|d}}
:[[U:Nominee]] 2026年11月27日 00:00 (UTC)
:{{刪除}}。--[[U:Other respondent]] 2026年11月28日 05:00 (UTC)
{{delf}}
""")
        active, closed = observe_deletion_log(
            offline_site(), source, titles={"Game", "Undated"}
        )
        assert not active
        (kept,) = closed["Game"]
        assert kept.result == "kept"
        assert kept.relisted
        assert kept.closed_at == "2026-11-28T05:00:00+00:00"
        assert kept.nominator == "Proposer"
        assert kept.participant_count == kept.keep_count == 1
        (deleted,) = closed["Undated"]
        assert deleted.result == "deleted"
        assert not deleted.relisted
        assert deleted.closed_at is None

    @staticmethod
    def test_unknown_opening_and_multi_target_heading() -> None:
        """Keep a matched section with no identified opener."""
        source = _log("""\
== [[:Template:Game]]、[[:Portal:Games]] ==
{{刪除}}理據：未填簽名。
: 提交的維基人及時間：
:{{保留}}。--[[User:Reply]] 2026年11月28日 (六) 13:00 (UTC)
=== [[:Unrelated]] ===
:留言。--[[User:Reply]] 2026年11月28日 (六) 13:24 (UTC)
""")
        found, _ = inspect_deletion_log(
            offline_site(),
            source,
            titles={"Template:Game", "Portal:Games", "Unrelated"},
        )
        assert set(found) == {"Template:Game", "Portal:Games"}
        (evidence,) = found["Template:Game"]
        assert evidence == found["Portal:Games"][0]
        assert unquote(evidence.discussion_url).endswith(
            "#Template:Game、Portal:Games"
        )
        assert evidence.nominator is None
        assert evidence.started_at is None
        assert evidence.participant_count is None
