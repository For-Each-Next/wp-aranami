# Brand and attribution

The header logo and icons use the leftmost square of Katsushika Hokusai's
*The Great Wave off Kanagawa* (神奈川沖浪裏). The print is in the public
domain. The Aranami code and wordmark layout are CC0.
[Artwork on Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Tsunami_by_hokusai_19th_century.jpg)

Crop the 2594 × 2594 square at (0, 0) from the full 3859 × 2594 JPEG.
Resize that crop with Lanczos resampling and use it edge to edge in each
square icon. The header serves `aranami-wordmark.svg` with the square
thumbnail and Noto Serif Bold lettering converted to outlines. Keep the
accessible name “Aranami.” Cached pages can still request `aranami-wordmark.png`.
[Noto Serif license (SIL Open Font License 1.1)](https://github.com/notofonts/latin-greek-cyrillic/blob/main/OFL.txt)

Serve the content-versioned 32-pixel `favicon.png`, 256-pixel touch icon
`aranami-icon.png`, and `/favicon.ico` with 16-, 32- and 48-pixel images.
The wordmark and the `aranami.svg` and `favicon.svg` compatibility URLs
use an image-only policy for their embedded thumbnails.

The interface uses native HTML and local CSS: neutral surfaces, accessible contrast,
visible focus and native fallback controls. Header links use near-black text,
current-page markers and visible focus. Article lists and Tools support hover,
click-toggle and native keyboard/touch disclosure. Keep responsive navigation
usable without scripts. [Frontend](frontend.md) defines rendering and interaction ownership.

Review icons follow the verified `Module:PJ:VG/RVW` contract at revision
92100885. Preserve Commons file-page links and
`assets/icons/credits.html`. Maintenance icons retain their template mapping,
author/source/license notices in `assets/icons/maintenance/credits.html`.
About links to both tables. Popularity medals distinguish ranks 1–3 and later
ranks without changing observed order. DYK icons remain consistent; recognition
icons reflect saved appearance evidence rather than guessing from grade.
Discussion icons retain the Codex speech-bubble geometry with original Aranami
plus and flame modifiers. The derived vectors use CC BY 4.0, with their source,
authors and changes recorded in the SVG metadata and content icon credits.

Upstream article extracts retain CC BY-SA attribution independently of the
source-code license. Historical Codex/Vue notices remain visible. Credit pages
explain authorship and licensing, not implementation hashes or deployment history.
