# Aranami artwork and credits

The home link uses the [wordmark](../../src/webservice/public_html/assets/images/aranami-wordmark.svg)
with the accessible name “Aranami”. Its SVG records the source image, crop,
lettering and license. Aranami's code and wordmark layout carry the
[CC0 dedication](../../LICENSE).

Katsushika Hokusai's *The Great Wave off Kanagawa* (神奈川沖浪裏) is credited
as public domain. The square comes from the upper left of the
[Commons image](https://commons.wikimedia.org/wiki/File:Tsunami_by_hokusai_19th_century.jpg),
starting at (0, 0) and measuring 2594 × 2594 pixels. The SVG records the
source JPEG's SHA-256 as
`30c170260de393f51bd592adacc6f0714b60f157c09744e9c5b6d46e6a613718`.
The lettering uses outlines from Noto Serif Bold 2.015, copyright 2022
[The Noto Project Authors](https://github.com/notofonts/latin-greek-cyrillic),
under the SIL Open Font License 1.1.

## Choose an asset

| File in the [image directory](../../src/webservice/public_html/assets/images/) | Use |
| --- | --- |
| `aranami-wordmark.svg`, `aranami-wordmark.png` | 410 × 94. The header displays the SVG at 205 × 47. |
| `aranami.svg`, `aranami-icon.png` | 96 × 96 standalone wave and 256 × 256 touch icon. |
| `favicon.svg`, `favicon.png` | 32 × 32. The page head links the PNG and [favicon.ico](../../src/webservice/public_html/favicon.ico) with 16, 32 and 48 pixel sizes. |

The three SVGs embed a PNG. Only their image responses allow `data:`
images in the content security policy. Keep the matching lists in the
[Node frontend](../../scripts/toolforge/frontend.mjs) and
[Python backend](../../src/webservice/server.py) aligned. Check the
[native layout](../../src/webservice/templates/base.html), Node loading
frame and [Vue navigation](../../frontend/app.jsx) at narrow widths after
changing the mark. Keep the source metadata and image alternatives.

## Preserve the credits

Use [About in HTML](../../src/webservice/templates/about.html) and
[About in Vue](../../frontend/about.jsx) as the public index at
`/about/#credits`. Keep both views and the
[translated labels](../../src/webservice/messages.json) in sync.

| Material | Attribution carried by the site |
| --- | --- |
| Wikipedia extracts | Links to the source articles and CC BY-SA 4.0. The alert categories credit Alertlivebot. |
| English Wikipedia newsletter translations | English Wikipedia contributors, [WikiProject Video games Newsletter](https://en.wikipedia.org/wiki/Wikipedia:WikiProject_Video_games/Newsletter/Index). Chinese translations and editorial omissions are identified on the issue pages. The translated text is distributed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Follow the original issue and section links for individual contributions and page histories. |
| Authorship analysis | Credit Fabian Flöck and Maribel Acosta's [WikiWho paper](https://doi.org/10.1145/2566486.2568026) as a methodological reference. Aranami [computes attribution locally](../data/assessments.md#measure-surviving-contributions) from public revisions. |
| Advanced condition dialog | Credit [Magnus Manske](https://github.com/magnusmanske/petscan_rs/blob/master/Cargo.toml)'s [PetScan](https://petscan.toolforge.org/) as a design reference for [grouping query fields](https://meta.wikimedia.org/wiki/PetScan/en#Defining_your_query) in both article lists. Aranami evaluates the conditions against its own saved data. |
| Interface icons | The [symbol sheet](../../src/webservice/public_html/assets/icons/report-icons.svg) credits Wikimedia Design, the OOUI team and other contributors under CC BY 4.0. It records the source revisions, adaptation and original Aranami symbols. The column controls use Add, Subtract, ArrowUp and ArrowDown from Codex icons 2.8.0 and rotate the existing first and last page icons. |
| Review, assessment and maintenance artwork | [Content credits](../../src/webservice/templates/attribution/content.html) and [maintenance credits](../../src/webservice/templates/attribution/maintenance.html) give the authors, sources and terms for each image. They are served at `/assets/icons/credits.html` and `/assets/icons/maintenance/credits.html`. The maintenance page also maps images to templates. |
| Code and styling | [Codex and Vue](../../src/webservice/templates/attribution/codex.html) credit GPL-2.0-or-later and MIT respectively. About credits FastAPI under MIT, MediaWiki SyntaxHighlight under GPL-2.0-or-later and Pygments under BSD-2-Clause. The [OpenCC dictionary notice](../../src/webservice/public_html/opencc-license.html) includes Apache 2.0. |

Retain the [GPL](../../src/webservice/templates/attribution/gpl.html),
[LGPL](../../src/webservice/templates/attribution/lgpl.html) and MIT texts
verbatim. The [attribution tests](../../tests/toolforge/test_attribution_presentation.py)
check those texts. The [source archive](../../frontend/README.md) linked from
`/codex-license.html` lets readers reproduce the shipped browser files.

## Credit offline fixtures

Retain the Chinese Wikipedia contributors' CC BY-SA 4.0 attribution
and source histories with the [Bplus excerpt](../../tests/fixtures/bplus-register-91951615.license),
[newsletter main page](../../tests/fixtures/newsletter-main-2026-10.license)
and [newsletter subpages](../../tests/fixtures/newsletter-subpages-2026-10.license).
The [consistency fixtures](../../tests/fixtures/consistency/) identify
their source revisions in their filenames. Preserve those IDs and the
original spacing when testing literal edits.
