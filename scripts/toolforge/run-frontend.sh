#!/bin/sh
# Serve the Vue bundle and forward dynamic requests to the private web service.
set -eu
umask 027
tool_dir=${ARANAMI_TOOL_DIR:-${TOOL_DATA_DIR:-/data/project/aranami}}
source_name=$(readlink "$tool_dir/app")
token=${source_name#app-staging-}
case "$token" in ''|*[!a-f0-9]*) exit 1 ;; esac
test "${#token}" -eq 32 && test "$source_name" = "app-staging-$token"
exec node "$tool_dir/$source_name/scripts/toolforge/frontend.mjs" "$tool_dir"
