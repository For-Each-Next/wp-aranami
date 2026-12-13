#!/bin/sh
# Check the browser interface using only locally rendered test fixtures.
set -eu

export PYTHONPATH=src
export PYWIKIBOT_NO_USER_CONFIG=2
export POLARS_MAX_THREADS="${POLARS_MAX_THREADS:-2}"

if [ -z "${ARANAMI_CHROMIUM:-}" ]; then
    ARANAMI_CHROMIUM=$(command -v google-chrome || command -v chromium ||
        printf '%s\n' /Applications/Chromium.app/Contents/MacOS/Chromium)
fi
if [ ! -x "$ARANAMI_CHROMIUM" ]; then
    printf '%s\n' 'Set ARANAMI_CHROMIUM to an installed Chrome or Chromium.' >&2
    exit 1
fi
export ARANAMI_CHROMIUM

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
uv run --locked --no-sync python tests/toolforge/test_presentation.py \
    --render-fixtures "$work/fixtures"
node tests/toolforge/check_interface.cjs \
    "$work/fixtures" test-results/aranami-interface
