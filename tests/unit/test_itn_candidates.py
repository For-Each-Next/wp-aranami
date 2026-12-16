"""Read only explicit ITN board entries and their own decisions."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
from unittest import TestCase

from tasks.zhwiki.itn_candidates import ITNCandidate, parse_itn_candidates

_TODAY = dt.date(2026, 12, 16)
_BOARD = """= 建議區 =
== 12月14日 ==
=== RD\uff1a非標題 ===
{{ITNc|status={{Status}}|article=Game_Title<!-- 必填 -->|blurb=[[Other]]}}
:{{posted}} 2026年12月15日 (二) 01:50 (UTC)
== 12月10日 ==
=== 2026年遊戲大獎 ===
{{ITNc|status={{Status|+}}|article=2026年遊戲大獎|ITNR=yes}}
== 12月8日 ==
=== RD\uff1a麻枝准 ===
{{ITNc
| status = {{Status|+}}<!-- 管理员填写 -->
| article = 麻枝准
| RD = yes<!-- 不要修改 -->
| sources = {{Cite web|title=News|date=2026-12-08}}
| sign = [[User:Example]] 2026年12月9日 (三) 10:00 (UTC)
}}
:{{posted}}--[[User:Editor]] 2026年12月16日 (三) 01:54 (UTC)
== 12月6日 ==
=== 未採用 ===
{{ITNc|status={{Status|-}}|article=Other}}
= 错误回报区 =
== 12月16日 ==
=== 錯誤 ===
{{ITNc|status={{Status}}|article=Game}}
"""
_SUGGESTIONS = "= 建议区 =\n"
_CALL = "{{ITNc|status={{Status}}|article=Example}}"


class ITNCandidateTests(TestCase):
    """Exercise the public board layout with compact local fixtures."""

    @staticmethod
    def test_board_subject_status_and_day_are_independent() -> None:
        """Keep board, signature and posting dates separate."""
        assert parse_itn_candidates(_BOARD, today=_TODAY) == [
            ITNCandidate(
                "Game Title",
                dt.date(2026, 12, 14),
                "RD\uff1a非標題",
                "open",
                recent_death=False,
            ),
            ITNCandidate(
                "2026年遊戲大獎",
                dt.date(2026, 12, 10),
                "2026年遊戲大獎",
                "posted",
                recent_death=False,
            ),
            ITNCandidate(
                "麻枝准",
                dt.date(2026, 12, 8),
                "RD\uff1a麻枝准",
                "posted",
                recent_death=True,
            ),
            ITNCandidate(
                "Other",
                dt.date(2026, 12, 6),
                "未採用",
                "declined",
                recent_death=False,
            ),
        ]

    @staticmethod
    def test_december_at_new_year() -> None:
        """Handle the year boundary without inventing future dates."""
        text = _SUGGESTIONS + (
            f"==12月31日==\n===Last===\n<!-- info -->\n{_CALL}\n"
            f"==1月2日==\n===Future===\n{_CALL}\n"
            f"==2月30日==\n===Invalid===\n{_CALL}\n"
        )
        (row,) = parse_itn_candidates(text, today=dt.date(2027, 1, 1))
        assert row.date == dt.date(2026, 12, 31)

    def test_ambiguous_or_indirect_requests(self) -> None:
        """Ignore replies, examples, conflicting fields and removals."""
        prefix = _SUGGESTIONS + "==12月8日==\n===Example===\n"
        for body in (
            f"<!--{_CALL}-->",
            f"<nowiki>{_CALL}</nowiki>",
            f"{{{{Example|{_CALL}}}}}",
            f"[[Game]]\n:{_CALL}",
            f"{_CALL}\n{_CALL}",
            f"====Example====\n{_CALL}",
            f"{_CALL}\n===Example===\n{_CALL}",
            _CALL.replace("Example", "Game|article=Other"),
            _CALL.replace("Example", "Game|RD=yes|RD=no"),
            _CALL.replace("Example", "Game|ongoing=rem"),
            _CALL.replace("Example", "[[Game]]"),
            _CALL.replace("Example", "Game#section"),
            _CALL.replace("article", "blurb"),
            _CALL.replace("Status", "Status|?|+"),
            _CALL.replace("Status", "Status|unknown"),
            _CALL.replace("status", "note"),
        ):
            with self.subTest(body=body):
                assert parse_itn_candidates(prefix + body, today=_TODAY) == []

    def test_empty_and_unsupported_boards(self) -> None:
        """Report an unsupported board separately from an empty one."""
        assert parse_itn_candidates(_SUGGESTIONS, today=_TODAY) == []
        assert not parse_itn_candidates(
            _SUGGESTIONS + "==12月8日==", today=_TODAY
        )
        for text in (
            "",
            _SUGGESTIONS * 2,
            _SUGGESTIONS + _CALL,
            _SUGGESTIONS + f"==Invalid==\n===Game===\n{_CALL}",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_itn_candidates(text, today=_TODAY)
