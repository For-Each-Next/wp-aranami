"""Identify configured on-wiki destinations in the Replica snapshot."""

from shared.config import TASK_DEFINITIONS

_ZH_WIKIPROJECT = 102


def report_titles(wiki: str) -> tuple[tuple[int, str], ...]:
    """Return distinct namespace and database keys for a wiki's reports.

    Chinese Wikipedia hosts all configured destinations, including
    comparisons of the two language editions.

    Returns:
        Sorted destination keys, empty for a wiki without reports.

    Raises:
        ValueError: A destination has no configured namespace mapping.
    """
    if wiki != "zhwiki":
        return ()
    titles = set()
    for definition in TASK_DEFINITIONS.values():
        for title in definition.pages.values():
            namespace, _, name = title.partition(":")
            if namespace != "WikiProject" or not name:
                message = f"Unsupported report destination: {title}."
                raise ValueError(message)
            titles.add((_ZH_WIKIPROJECT, name.replace(" ", "_")))
    return tuple(sorted(titles))
