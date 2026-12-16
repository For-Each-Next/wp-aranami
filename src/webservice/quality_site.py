"""Select wiki identities and localized prose units for Article List."""

from webservice.presentation import Interface, display_title, title_url

CHINESE_PROSE_LINEAR = 25_000
ENGLISH_PROSE_LINEAR = CHINESE_PROSE_LINEAR // 2
ENGLISH_GRADES = (
    "FA",
    "FL",
    "GA",
    "B",
    "C",
    "Start",
    "Stub",
    "List",
    "Unassessed",
)
DIRECTORY_IMPORTANCE = ("Top", "High", "Mid", "Low", "Unknown")
ENGLISH_MESSAGES = (
    "intro",
    "unavailable",
    "words",
    "contribution_unit",
    "prose",
    "prose_axis",
    "prose_unit",
    "contribution_main_help",
    "editor_characters",
    "editor_characters_hint",
    "violin_summary",
    "violin_range",
    "violin_single",
)
_MESSAGE_KEYS = {
    f"quality_analysis.{key}": f"enwiki_articles.{key}"
    for key in ENGLISH_MESSAGES
}
# English lists have one general List class, independent of Start.
_MESSAGE_KEYS["assessment.short_class.List"] = "assessment.class.List"


class EnglishArticleInterface(Interface):
    """Use word-based copy in the selected interface locale."""

    def text(self, key: str, **parameters: object) -> str:
        """Translate a directory message for the English source.

        Returns:
            Localized copy with English word units where appropriate.
        """
        return super().text(_MESSAGE_KEYS.get(key, key), **parameters)


def source_wiki(interface: Interface) -> str:
    """Return the article and account wiki for this view."""
    return (
        "enwiki"
        if isinstance(interface, EnglishArticleInterface)
        else "zhwiki"
    )


def article_title(title: str, interface: Interface) -> str:
    """Format a title for the source wiki.

    Returns:
        The spaced English title or the requested Chinese variant.
    """
    spaced = title.replace("_", " ")
    return (
        spaced
        if source_wiki(interface) == "enwiki"
        else display_title(spaced, interface.locale)
    )


def project_url(interface: Interface) -> str:
    """Select the WikiProject that owns the article list.

    Returns:
        The WikiProject link for the directory's wiki.
    """
    wiki = source_wiki(interface)
    name = "Video games" if wiki == "enwiki" else "电子游戏"
    return title_url(f"WikiProject:{name}", wiki)
