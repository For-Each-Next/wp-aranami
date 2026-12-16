"""Provide network-free Pywikibot sites for language protocol tests."""

from unittest.mock import MagicMock

from pywikibot.site import BaseSite, Namespace


def editable_page(text: str, revision_id: int = 100) -> MagicMock:
    """Supply exact source and save revisions for an offline page.

    Returns:
        Page that advances its revision after a successful save.
    """
    page = MagicMock(text=text, latest_revision_id=revision_id)

    def save(**_options: object) -> None:
        """Record the new revision returned by the API."""
        page.latest_revision_id += 1

    page.get.side_effect = lambda **_kwargs: page.text
    page.save.side_effect = save
    return page


class OfflineSite(BaseSite):
    """Use real title parsing with localized namespace fixtures."""

    articlepath = "/wiki/{}"

    @staticmethod
    def _build_namespaces() -> dict[int, Namespace]:
        """Build namespace names without querying a wiki.

        Returns:
            Localized template names and WikiProject aliases.
        """
        namespaces = Namespace.builtin_namespaces()
        namespaces[4] = Namespace(
            4,
            canonical_name="Project",
            custom_name="Wikipedia",
            aliases=["WP", "维基百科"],
            case="first-letter",
        )
        namespaces[5] = Namespace(
            5,
            canonical_name="Project talk",
            custom_name="Wikipedia talk",
            aliases=["WT"],
            case="first-letter",
        )
        namespaces[10] = Namespace(
            10,
            canonical_name="Template",
            custom_name="模板",
            aliases=["模版", "樣板", "样板"],
            case="first-letter",
        )
        namespaces[14] = Namespace(
            14,
            canonical_name="Category",
            custom_name="Category",
            aliases=["分类", "分類"],
            case="first-letter",
        )
        namespaces[102] = Namespace(
            102,
            canonical_name="WikiProject",
            custom_name="WikiProject",
            aliases=["PJ", "维基专题"],
            case="first-letter",
        )
        for number, name in (
            (103, "WikiProject talk"),
            (118, "Draft"),
            (119, "Draft talk"),
            (828, "Module"),
            (829, "Module talk"),
        ):
            namespaces[number] = Namespace(
                number,
                canonical_name=name,
                custom_name=name,
                case="first-letter",
            )
        return namespaces

    @staticmethod
    def encodings() -> tuple[str, ...]:
        """Return the character encodings used in title parsing."""
        return ("utf-8",)

    def dbName(self) -> str:  # ruff: ignore[invalid-function-name]
        """Return the replica identifier for this fixture."""
        return f"{self.lang}wiki"

    def namespace(
        self,
        number: int,
        *,
        all_ns: bool = False,
    ) -> str | Namespace:
        """Return a namespace name or its metadata.

        Args:
            number: Requested namespace identifier.
            all_ns: Whether to return the complete namespace object.

        Returns:
            Local namespace metadata or its preferred name.
        """
        namespace = self.namespaces[number]
        return namespace if all_ns else namespace[0]
