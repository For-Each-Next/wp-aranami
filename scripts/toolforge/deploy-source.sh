#!/bin/sh
# Validate immutable code, select it atomically, and roll out the website.
set -eu
umask 027
tool_dir=${ARANAMI_TOOL_DIR:-/data/project/aranami}
case "$tool_dir" in
    ''|/|*[!A-Za-z0-9_./-]*) printf '%s\n' 'Expected a canonical tool directory.' >&2; exit 2 ;;
esac
test -d "$tool_dir" && test ! -L "$tool_dir"
# Toolforge's /data/project mount has a different physical path on the bastion.
# Keep the portable mount name, but reject non-normalized caller paths.
test "$(CDPATH='' cd -L "$tool_dir" && pwd -L)" = "$tool_dir"
stage=${1-}
token=${stage#"$tool_dir/app-staging-"}
case "$token" in
    ''|*[!a-f0-9]*) printf '%s\n' 'Supply the exact uploaded staging directory.' >&2; exit 2 ;;
esac
test "${#token}" -eq 32
test "$stage" = "$tool_dir/app-staging-$token"
validator="$stage/scripts/toolforge/validate-source.py"
# No jobs, source directories, or runtime data change before this succeeds.
python3 "$validator" verify "$stage"
cd "$tool_dir"
# Reject old runtime owners before setup instead of silently ignoring their facts.
for obsolete in reports/data reports/records cache/toolforge \
    data/daily data/hourly data/imports data/conversion data/wikitext \
    data/.wikitext-locks data/.page-staging; do
    if [ -e "$obsolete" ] || [ -L "$obsolete" ]; then
        printf 'Retire verified legacy data before deployment: %s\n' "$obsolete" >&2
        exit 1
    fi
done
for path in deployment-backups deployment-envs; do
    test ! -L "$path"
    if [ -e "$path" ]; then test -d "$path"; fi
done
if [ -L app ]; then
    previous_source=$(readlink app)
    previous_token=${previous_source#app-staging-}
    case "$previous_token" in ''|*[!a-f0-9]*) exit 2 ;; esac
    test "${#previous_token}" -eq 32 && test "$previous_source" = "app-staging-$previous_token"
    python3 "$tool_dir/$previous_source/scripts/toolforge/validate-source.py" runtime "$tool_dir/$previous_source" >/dev/null
elif [ -e app ]; then
    printf '%s\n' 'Expected app to select an immutable generation.' >&2
    exit 2
fi
mkdir deployment.lock || { printf '%s\n' 'Another deployment holds deployment.lock.' >&2; exit 1; }
backup=
setup_started=false
selected=false
web_jobs='aranami-webservice aranami-web'

wait_stopped() {
    selector=$1
    remaining=$(kubectl get pods -l "$selector" -o name) || return 1
    if [ -n "$remaining" ]; then
        kubectl wait --for=delete pod -l "$selector" --timeout=180s || return 1
    fi
    remaining=$(kubectl get pods -l "$selector" -o name) || return 1
    test -z "$remaining"
}

# A pod can report Ready after a cached NFS selector pinned its predecessor.
# Wait for selector convergence before retrying a stale process. Only the
# fixed result leaves the container, never its arguments or environment.
web_pin() {
    kubectl exec "$1" -c job --request-timeout=90s -- sh -c '
        service=$1 home=$2 token=$3
        inspect() {
            IFS= read -r program && IFS= read -r entry || return
            case "$service:$program" in
                aranami-webservice:"$home"/deployment-envs/source-*/bin/python)
                    IFS= read -r module || return
                    test "$entry" = -m && test "$module" = webservice.server || return
                    actual=$program
                    expected=$home/deployment-envs/source-$token/bin/python ;;
                aranami-web:node|aranami-web:*/node)
                    case "$entry" in "$home"/app-staging-*/scripts/toolforge/frontend.mjs) ;; *) return ;; esac
                    actual=$entry
                    expected=$home/app-staging-$token/scripts/toolforge/frontend.mjs ;;
                *) return ;;
            esac
            if [ "$actual" = "$expected" ]; then echo pinned; else echo stale; fi
        }
        remaining=32
        while [ "$remaining" -gt 0 ]; do
            if [ "$(readlink "$home/app")" = "app-staging-$token" ]; then
                for command in /proc/[0-9]*/cmdline; do
                    result=$(tr "\000" "\n" < "$command" | inspect)
                    if [ -n "$result" ]; then echo "$result"; exit 0; fi
                done
            fi
            remaining=$((remaining - 1))
            sleep 2
        done
        exit 1
    ' pin "$service" "$tool_dir" "$token" 2>/dev/null
}

restart_web() {
    selector="app.kubernetes.io/name=$service"
    for attempt in 1 2; do
        current=$(kubectl get deployment "$service" --ignore-not-found -o 'jsonpath={.spec.replicas}')
        test "$current" = "$replicas" || {
            printf 'Replica count changed during deployment: %s.\n' "$service" >&2; exit 1;
        }
        old_pods=$(kubectl get pods -l "$selector" -o name)
        toolforge jobs restart "$service"
        if [ -n "$old_pods" ]; then
            # Kubernetes supplies whitespace-separated resource names here.
            kubectl wait --for=delete $old_pods --timeout=180s
        fi
        kubectl rollout status "deployment/$service" --timeout=180s
        pods=$(kubectl get pods -l "$selector" --field-selector=status.phase=Running -o name)
        set -- $pods
        if [ "$#" -ne "$replicas" ]; then
            printf 'Unconfirmed pod count for %s.\n' "$service" >&2
            exit 1
        fi
        stale=false
        for pod do
            pin=$(web_pin "$pod") || pin=unknown
            case "$pin" in
                pinned) ;;
                stale) stale=true ;;
                *) printf 'Could not confirm the running source for %s.\n' "$pod" >&2; exit 1 ;;
            esac
        done
        if [ "$stale" = false ]; then return; fi
        printf 'Stale source in %s after rollout attempt %s.\n' "$service" "$attempt" >&2
    done
    exit 1
}

finish() {
    status=$?
    trap - 0 HUP INT TERM
    set +e
    release_lock=true
    if [ -L app ] && [ "$(readlink app)" = "${stage##*/}" ]; then selected=true; fi
    if [ "$status" -ne 0 ]; then
        if [ "$setup_started" = true ]; then
            toolforge jobs delete "$setup_job" >/dev/null 2>&1
            if ! wait_stopped "app.kubernetes.io/name=$setup_job"; then
                release_lock=false
                printf '%s\n' 'Setup shutdown is unconfirmed; deployment.lock retained for inspection.' >&2
            fi
        fi
        if [ "$selected" = false ]; then
            printf 'Deployment failed before activation; prior source retained. Inspect service state and backup: %s\n' "$backup" >&2
        else
            printf 'Code activated, but the web rollout failed. Retained both generations. Backup: %s\n' "$backup" >&2
        fi
    fi
    if [ "$release_lock" = true ]; then rmdir deployment.lock; fi
    exit "$status"
}
trap finish 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p deployment-backups deployment-envs
backup="$tool_dir/deployment-backups/source-$token"
# A token is used once; never overwrite another transaction's setup proof.
mkdir "$backup"
environment="$tool_dir/deployment-envs/source-$token"
receipt="$backup/setup-success.json"
setup_job="aranami-staging-$token"
if [ -L app ]; then cp -P app "$backup/app.before"; fi
# Dependency installation never mutates the active environment or source.
setup_started=true
toolforge jobs run "$setup_job" --image python3.13 --no-filelog --mount=all --mem 512Mi --cpu 0.5 \
    --command "env ARANAMI_TOOL_DIR=$tool_dir sh $stage/scripts/toolforge/setup-env.sh $stage $receipt $environment" --wait 1800
# --wait is not evidence of a successful container exit: require exact proof.
python3 "$validator" receipt "$stage" "$receipt"
setup_started=false
# Observe the current jobs after setup, which may take several minutes.
toolforge jobs dump -f "$backup/jobs.yaml"
if [ -f state/toolforge-jobs/active ]; then
    kubectl get cronjobs,deployments -o json |
        PYTHONPATH="$stage/src" "$environment/bin/python" -B -m runtime.services --record-schedules
fi
for service in $web_jobs; do
    replicas=$(kubectl get deployment "$service" --ignore-not-found -o 'jsonpath={.spec.replicas}')
    case "$replicas" in
        *[!0-9]*) printf 'Invalid replica count for %s.\n' "$service" >&2; exit 1 ;;
    esac
    if [ -n "$replicas" ]; then
        printf '%s\n' "$replicas" > "$backup/$service.replicas"
    fi
done
# app is the only selection pointer. Keep every uploaded source at its path.
python3 "$validator" select "$stage"
selected=true
for service in $web_jobs; do
    if [ ! -f "$backup/$service.replicas" ]; then continue; fi
    replicas=$(cat "$backup/$service.replicas")
    if [ "$replicas" = 0 ]; then continue; fi
    restart_web
done
printf '%s\n' 'Validated source activated.' \
    "Backup directory $backup" \
    "Generate grouped job definitions with sh $tool_dir/app/scripts/toolforge/run-job.sh --manifest"
