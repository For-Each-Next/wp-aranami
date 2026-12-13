# Rebuild the Aranami browser files

Use the directory containing [package.json](../package.json) as the working
directory. This applies to a checkout and to the extracted
`aranami-frontend-source.tar.gz` linked from `/codex-license.html`.
Use Node.js 26.12.1 or newer, npm and Git. The lockfile includes a pinned
Git dependency for the WP release and userscript helpers.

```sh
npm ci
npm run build:web
npm run check:web
```

In the extracted archive, compare the three rebuilt files with the hashes
of the deployed files. Run `sha256sum -c SHA256SUMS` or, on macOS,
`shasum -a 256 -c SHA256SUMS`. Expect three successful comparisons.
The archive includes build inputs and checksums. Running the web service
and its test suites requires the full checkout.

[The build script](../scripts/build_web.mjs) writes to
`src/webservice/public_html/`. Change the inputs and rebuild.

| Output | Inputs |
| --- | --- |
| `app.js` | Vite bundles [app.jsx](app.jsx), the page components, [JSX helpers](rendering.js) and their imports with Vue. |
| `codex.css` | Wikimedia UI tokens and selected Codex styles, with compatible class names and [local SVG icons](../src/webservice/public_html/assets/icons/). |
| `consistency-repair.user.js` | [Repair userscript](consistency-repair.js) with the installer metadata and project version. |

In a checkout, run `npm run check:web` **before** rebuilding to detect stale
outputs. It compares bytes without rewriting files and checks version agreement
between [pyproject.toml](../pyproject.toml), package.json and
[package-lock.json](../package-lock.json). If a hash differs, check the input
versions and locked dependencies before changing any output.

Aranami code is released under [CC0-1.0](../LICENSE). See the
[Codex and Vue notices](../src/webservice/templates/attribution/codex.html)
and [GNU GPL version 2](../src/webservice/templates/attribution/gpl.html).
Codex is GPL-2.0-or-later and Vue is MIT licensed.
