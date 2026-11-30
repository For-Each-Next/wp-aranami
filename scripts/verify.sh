#!/bin/sh
# Verify the prepared workspace and optionally write a Toolforge source archive.
set -eu

export PYTHONPATH=src
export PYWIKIBOT_NO_USER_CONFIG=2
export POLARS_MAX_THREADS="${POLARS_MAX_THREADS:-2}"

uv lock --check
npm run check:web
uv run --locked --no-sync ruff check --no-fix .
uv run --locked --no-sync ruff format --check .

for script in scripts/toolforge/*.sh scripts/toolforge/services/*.sh
do
    sh -n "$script"
done

uv run --locked --no-sync python -m unittest discover -s tests/unit -v
uv run --locked --no-sync python -m unittest discover -s tests/integration -v
uv run --locked --no-sync python -m unittest discover -s tests/toolforge -p 'test_*.py' -v
node --test tests/toolforge/test_*.cjs
uv run --locked --no-sync python scripts/upload_toolforge.py --dry-run "$@"
