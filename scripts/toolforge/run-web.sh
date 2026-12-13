#!/bin/sh
# Serve saved public data from the selected generation.
set -eu
umask 077
tool_dir=${ARANAMI_TOOL_DIR:-${TOOL_DATA_DIR:-/data/project/aranami}}
. "$tool_dir/app/scripts/toolforge/runtime-env.sh"
export PYWIKIBOT_NO_USER_CONFIG=2
port=8000
if [ "${1-}" = --webservice ]; then
    shift
    port=8080
    export ARANAMI_LOCAL_ARTICLE_QUERY=1
fi
exec "$runtime_python" -m webservice.server --host 0.0.0.0 --port "$port" --runtime "$tool_dir" "$@"
