#!/bin/sh
# Install the Toolforge website, update hub and data maintenance services.
set -eu
umask 027
tool_dir=${ARANAMI_TOOL_DIR:-${TOOL_DATA_DIR:-/data/project/aranami}}
cd "$tool_dir"
launcher="$tool_dir/app/scripts/toolforge/run-job.sh"
state=state/toolforge-jobs
retired='aranami-project-data aranami-data-fetch aranami-report-update aranami-pageviews aranami-web-query aranami-assessment-lists aranami-assessment-log aranami-dyks aranami-enwp-key-articles aranami-new-pages aranami-newsletter-daily aranami-newsletter-history aranami-pexbot aranami-quality-analysis aranami-quality-authorship aranami-website aranami-data-maintenance'

midnight_clear() {
    case "$(date -u +%H:%M)" in
        23:59|00:00|00:01)
            printf '%s\n' 'Wait until 00:02 UTC to change jobs.' >&2
            return 1 ;;
    esac
}

record_schedules() {
    installed=$(kubectl get cronjobs,deployments -o json)
    printf '%s\n' "$installed" | sh "$launcher" --record-schedules
}

suspend_job() {
    kubectl patch cronjob "$1" --type=merge \
        -p "{\"spec\":{\"suspend\":$2}}" >/dev/null
}

stop_service() {
    running=$(kubectl get deployment "$1" --ignore-not-found -o name) || return 1
    if [ -n "$running" ]; then toolforge jobs delete "$1" || return 1; fi
    selector="app.kubernetes.io/name=$1"
    pods=$(kubectl get pods -l "$selector" -o name) || return 1
    if [ -n "$pods" ]; then
        kubectl wait --for=delete pod -l "$selector" --timeout=180s || return 1
    fi
    pods=$(kubectl get pods -l "$selector" -o name) || return 1
    test -z "$pods"
}

ensure_service() {
    service=$1
    started_at=$(date -u '+%Y-%m-%dT%H:%M:%S')
    if [ -z "$(kubectl get deployment "$service" --ignore-not-found -o name)" ]; then
        started_services="$service $started_services"
        toolforge jobs load --job "$service" "$backup/current.yaml"
    fi
    kubectl rollout status "deployment/$service" --timeout=180s
    case "$service" in
        aranami-hub|aranami-data-maintenance) ;;
        *) return ;;
    esac
    deadline=$(($(date +%s) + 180))
    while ! jq -e --arg started "$started_at" '
        .outcome == "running" and .observed_at >= $started
    ' "$state/samples/${service#aranami-}.json" >/dev/null 2>&1; do
        test "$(date +%s)" -lt "$deadline"
        sleep 5
    done
}

restore_service() {
    existing=$(kubectl get deployment "$1" --ignore-not-found -o name) || return 1
    if [ -z "$existing" ]; then
        toolforge jobs load --job "$1" "$backup/jobs.yaml" || return 1
    fi
    kubectl rollout status "deployment/$1" --timeout=180s
}

midnight_clear
mkdir -p "$state" deployment-backups
mkdir deployment.lock || { printf '%s\n' 'A source or job transition is active.' >&2; exit 1; }
backup=
started_services=
transition=false
created_active=false
created_grouped=false
replaced_web=false
replaced_query=false
finish() {
    result=$?
    trap - 0 HUP INT TERM
    set +e
    if [ "$result" -ne 0 ] && [ "$transition" = true ]; then
        stopped=true
        for service in $started_services; do
            if ! stop_service "$service"; then stopped=false; fi
        done
        if [ "$stopped" = true ]; then
            if [ "$created_active" = true ]; then rm -f "$state/active"; fi
            if [ "$created_grouped" = true ]; then rm -f "$state/grouped"; fi
            if midnight_clear; then
                if [ "$replaced_query" = true ] && ! restore_service aranami-query-server; then
                    printf '%s\n' 'Could not restore the previous query job.' >&2
                fi
                if [ "$replaced_web" = true ] && ! restore_service aranami-web; then
                    printf '%s\n' 'Could not restore the previous public web job.' >&2
                fi
                while read -r name suspended; do
                    if [ -z "$(kubectl get cronjob "$name" --ignore-not-found -o name)" ]; then
                        toolforge jobs load --job "$name" "$backup/jobs.yaml"
                    fi
                    suspend_job "$name" "$suspended"
                done < "$backup/retiring"
                record_schedules
            fi
        else
            printf '%s\n' 'Service exit is unconfirmed. The replaced schedules remain suspended.' >&2
        fi
        printf 'Job transition failed. Previous definitions and suspension states: %s\n' "$backup" >&2
    fi
    rmdir deployment.lock
    exit "$result"
}
trap finish 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

backup=$(mktemp -d "$tool_dir/deployment-backups/jobs-XXXXXXXX")
sh "$launcher" --manifest > "$backup/current.yaml"
installed=$(kubectl get cronjobs -o json)
printf '%s\n' "$installed" | jq -r --arg retired "$retired" '
    ($retired | split(" ")) as $names
    | .items[] | select(.metadata.name as $name | $names | index($name))
    | [.metadata.name, (.spec.suspend // false)] | @tsv
' > "$backup/retiring"

hub=$(kubectl get deployment aranami-hub --ignore-not-found -o name)
maintenance=$(kubectl get deployment aranami-data-maintenance --ignore-not-found -o name)
query=$(kubectl get deployment aranami-query-server --ignore-not-found -o name)
backend=$(kubectl get deployment aranami-webservice --ignore-not-found -o name)
web=$(kubectl get deployment aranami-web --ignore-not-found -o json)
frontend=false
if [ -n "$web" ]; then
    frontend=$(printf '%s\n' "$web" | jq -r '
        any(.spec.template.spec.containers[]; .name == "job" and
            ([.command[]?, .args[]?] | any(contains("/run-frontend.sh"))))
    ')
fi
if [ -n "$hub" ] && awk '$1 != "aranami-web-query" && $1 != "aranami-data-maintenance" {found=1} END {exit !found}' "$backup/retiring"; then
    printf '%s\n' 'The hub and retired schedules both exist. Check the previous transition before retrying.' >&2
    exit 1
fi

if [ -n "$maintenance" ] && awk '$1 == "aranami-data-maintenance" {found=1} END {exit !found}' "$backup/retiring"; then
    printf '%s\n' 'Both maintenance job definitions exist. Check the previous transition before retrying.' >&2
    exit 1
fi
if [ -n "$hub" ] && [ -n "$backend" ] && [ "$frontend" = true ] && [ -n "$maintenance" ] &&
    [ -z "$query" ] && [ ! -s "$backup/retiring" ]; then
    record_schedules
    exit 0
fi

toolforge jobs dump -f "$backup/jobs.yaml"
transition=true
while read -r name suspended; do
    suspend_job "$name" true
done < "$backup/retiring"

# Let any in-flight workloads save their checkpoints before joining the hub.
deadline=$(($(date +%s) + 1800))
while :; do
    jobs=$(kubectl get jobs -o json)
    if printf '%s\n' "$jobs" | jq -e --arg retired "$retired" '
        ($retired | split(" ")) as $names
        | all(.items[]; (.metadata.name as $job
            | any($names[]; . as $name | $job | startswith($name + "-")) | not)
            or any(.status.conditions[]?; .status == "True"
                and (.type == "Complete" or .type == "Failed")))
    ' >/dev/null; then
        break
    fi
    test "$(date +%s)" -lt "$deadline"
    sleep 5
done

midnight_clear
if [ ! -f "$state/active" ]; then
    touch "$state/active"
    created_active=true
fi
if [ ! -f "$state/grouped" ]; then
    touch "$state/grouped"
    created_grouped=true
fi
ensure_service aranami-hub
midnight_clear
# Release the former web allocations before requesting the larger backend.
if [ -n "$query" ]; then
    replaced_query=true
    stop_service aranami-query-server
fi
if [ -n "$web" ] && [ "$frontend" = false ]; then
    replaced_web=true
    stop_service aranami-web
fi
ensure_service aranami-webservice
ensure_service aranami-web

midnight_clear
while read -r name suspended; do
    # The new continuous definition retains this Toolforge job name.
    if [ "$name" = aranami-data-maintenance ]; then continue; fi
    toolforge jobs delete "$name"
done < "$backup/retiring"
if [ -z "$maintenance" ] && awk '$1 == "aranami-data-maintenance" {found=1} END {exit !found}' "$backup/retiring"; then
    midnight_clear
    toolforge jobs delete aranami-data-maintenance
fi
midnight_clear
ensure_service aranami-data-maintenance
record_schedules
transition=false
printf 'The Aranami website, update hub and data maintenance are active. Previous definitions: %s\n' "$backup"
