---
name: aranami-frontend-verification
description: Build and check Aranami browser views, FastAPI responses, prepared documents and userscript behavior using local fixtures and Chromium.
---

# Verify a browser change

1. Read the [web contract](../../../docs/webservice/frontend.md) and
   [build guide](../../../frontend/README.md). Describe observable behavior,
   locales, query limits, status codes and unavailable states in the
   owning guide before changing the implementation or tests.
2. From the product checkout use `uv sync --locked` and `npm ci`. Keep
   credentials out of the environment. Use synthetic or audited public
   fixtures. Live access requires explicit maintainer authorization.
3. Edit browser inputs, templates and messages. Run `npm run build:web`
   for bundled inputs and inspect the generated changes. Keep
   [credits](../../../docs/webservice/branding.md), userscript metadata
   and downloadable source inputs consistent with the served assets.
4. Run `npm run check:web`, `npm run verify` and
   `npm run verify:interface`. Set `ARANAMI_CHROMIUM` to an installed
   executable when required. The runner renders local fixture pages
   and checks them in Chromium.
5. Review relevant images under `test-results/aranami-interface/`.
   Check narrow and wide layouts, keyboard focus, control names, table
   overflow, touch, English and Chinese variants. Test ordinary HTML,
   browser-enhanced navigation and back/forward behavior where applicable.
6. Compare prepared defaults with dynamic selections. Exercise invalid
   controls, stale responses and partial data. For repairs, test the
   [native diff handoff](../../../docs/webservice/maintenance.md)
   with mocked editor controls.

Report the commands, checked routes, evidence and any untested states.
Use [development](../../../docs/development.md) for focused checks and
clean-commit packaging.
