"""Define Wikipedia link identities and Wikidata quality badges."""

# Wikimedia production Wikibase badge settings.
ARTICLE_BADGES = {
    "Q17437796": "featured_article",
    "Q17506997": "featured_list",
    "Q17437798": "good_article",
    "Q51759403": "good_list",
    "Q17559452": "recommended_article",
}
REDIRECT_BADGES = {"Q70893996", "Q70894304"}
QID_PATTERN = r"Q[1-9][0-9]{0,18}"
EDITION_PATTERN = r"[a-z0-9]+(?:-[a-z0-9]+)*"
MAX_EDITION_LENGTH = 63
LINK_PATTERN = (
    rf"https://({EDITION_PATTERN})\.wikipedia\.org/wiki/"
    r"[^\x00-\x20\x7f?#\\]{1,4096}"
)
