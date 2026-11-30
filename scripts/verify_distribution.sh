#!/bin/sh
# Verify the checkout and build the corresponding committed distribution.
set -eu

if [ -n "$(git status --porcelain)" ]; then
    printf '%s\n' 'Use a clean Git checkout to verify the distribution.' >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
archive="$work/aranami-source.tar.gz"
npm run verify -- --committed --archive "$archive"
npm run verify:interface

mkdir "$work/source"
tar -xzf "$archive" -C "$work/source"
uv run --locked --no-sync python scripts/toolforge/validate-source.py \
    verify "$work/source"
node scripts/build_distribution.mjs "$archive" "$work/source"
