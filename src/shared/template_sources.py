"""Share the template roots used by Replica and talk-page readers."""

VIDEO_GAMES_BANNER = "WikiProject Video games"
MILESTONE_TEMPLATES = (
    "Article history",
    "DYKtalk",
    "DYKEntry",
    "DYKEntry/archive",
)

# Wikipedia:讨论页版面布局 revision 95581636 (2026-11-14).
# The collector resolves redirects and script variants for these roots.
HISTORY_BANNER_RANK = 80
PROJECT_BANNER_RANK = 90
BANNER_SHELL = "WikiProject banner shell"
HISTORY_BANNER_TEMPLATES = {
    **dict.fromkeys(
        (
            "Featured article candidates",
            "Featured article review",
            "Featured list candidates",
            "GA nominee",
            "GA reassessment",
            "Peer review",
            "DYK Invite",
        ),
        10,
    ),
    **dict.fromkeys(("跳至討論", "跳至頁尾"), 20),
    "討論頁重定向": 30,
    "Talk header": 40,
    **dict.fromkeys(
        ("Notice", "高風險主題/討論頁通告", "BLP others", "BLP"),
        50,
    ),
    **dict.fromkeys(("COI editnotice", "Warning"), 60),
    **dict.fromkeys(
        (
            "Censor",
            "Controversial",
            "Controversial-issues",
            "FAQ",
            "Not a forum",
            "Not-fansite",
            "Policy-civil",
            "NoteTA",
        ),
        70,
    ),
    **dict.fromkeys(
        ("Old vfd multi", "Old moves", "Old peer review", "ITN talk"),
        HISTORY_BANNER_RANK,
    ),
    **dict.fromkeys((f"DC{edition}/talk" for edition in range(8, 25)), 81),
    "WikiProject Biography": PROJECT_BANNER_RANK - 1,
    **dict.fromkeys(
        (BANNER_SHELL, VIDEO_GAMES_BANNER),
        PROJECT_BANNER_RANK,
    ),
    "Unregistered CGroup": PROJECT_BANNER_RANK + 1,
    **dict.fromkeys(("Image requested", "Infobox requested"), 100),
    **dict.fromkeys(("Connected contributor", "Press", "High traffic"), 110),
    **dict.fromkeys(("Refideas", "To do", "Consensus"), 120),
    "Reliable sources for medical articles": 130,
    **dict.fromkeys(
        (
            "Copied",
            "ConfirmationVRT",
            "VRT-talk",
            "Split article",
            "Merged-from",
            "Merged-to",
            "Translated page",
        ),
        140,
    ),
    "Section sizes": 150,
    **dict.fromkeys(
        (
            "Archive box",
            "Archive box collapsible",
            "Archives",
            "Archive auto search",
            "Talk archive",
        ),
        170,
    ),
}


def template_roots(wiki: str) -> tuple[str, ...]:
    """Select the template identities whose aliases inform a capture.

    Returns:
        Distinct database titles without namespace prefixes.
    """
    common = (VIDEO_GAMES_BANNER, BANNER_SHELL, "Article history")
    titles = (
        (
            *HISTORY_BANNER_TEMPLATES,
            *MILESTONE_TEMPLATES,
            "ITNtalk",
            "Featured article",
            "Featured list",
            "Good article",
        )
        if wiki == "zhwiki"
        else (
            "GA",
            "DelistedGA",
            "GA nominee",
            "Featured article candidates",
            "Featured list candidates",
        )
    )
    return tuple(
        dict.fromkeys(name.replace(" ", "_") for name in (*common, *titles))
    )
