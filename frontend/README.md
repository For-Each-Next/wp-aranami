# Aranami frontend source

The Toolforge source download contains the files used to build `app.js`,
`codex.css`, and `consistency-repair.user.js`. Extract the archive, enter
its root directory, and use Node.js 26.12.1 or newer and npm 11.20.0 or newer.

```sh
npm ci
npm run build:web
sha256sum -c SHA256SUMS
```

The build writes the three files to `src/webservice/public_html/`.
`SHA256SUMS` records the digests of the files in the same Toolforge generation.
The Vite configuration is in `scripts/build_web.mjs`. `package-lock.json`
pins the npm packages and the WP commit used by the build.

Aranami's own source is available under [CC0 1.0](../LICENSE). The bundle and
stylesheet contain Wikimedia Codex and its design tokens from the same
[Codex 2.8.0 source tag](https://gerrit.wikimedia.org/g/design/codex/+/refs/tags/v2.8.0/),
under [GPL-2.0-or-later](../src/webservice/templates/attribution/gpl.html).
The Vue runtime comes from the [Vue 3.5.46 source tag](https://github.com/vuejs/core/tree/v3.5.46)
under the [MIT license](../src/webservice/templates/attribution/codex.html#vue-license).
