"""Define Wikidata topic classes, Wikipedia links and quality badges."""

VIDEO_GAME_SUBJECT_CLASSES = (
    "Q7889",  # Video game, including compilations
    "Q7058673",  # Video game series
    "Q209163",  # Expansion add-on, including downloadable content
    "Q865493",  # Video game mod
    "Q27666158",  # Video game platform, including consoles
    "Q865422",  # Video game controller
    "Q659563",  # Video game genre
    "Q42907216",  # Video game theme
    "Q55070019",  # Video game feature
    "Q107647829",  # Video game mechanic
    "Q193564",  # Game engine
    "Q1569167",  # Video game character
    "Q210167",  # Video game developer
    "Q1137109",  # Video game publisher
)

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
