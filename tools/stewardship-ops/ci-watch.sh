#!/usr/bin/env bash
# Watch one GitHub Actions run and stop at the first sign of its outcome:
# as soon as any job fails (without waiting for the other shards), when the
# run completes, or, given a pull request number, as soon as that pull
# request has a merge conflict. See
# docs/guides/stewardship-operator-scripts.md.
#
# Usage: tools/stewardship-ops/ci-watch.sh [-h] RUN_ID [PR_NUMBER]
#
# Exit status: 0 the run completed successfully, or its conclusion is a
# plain failure and every job that did not pass is one
# STEWARDSHIP_WATCH_IGNORE_JOBS names (their failures never end the watch
# early); 1 a job failed, the run completed without success (a cancelled or
# timed-out run even when only ignored jobs show it), the pull request
# conflicts, or a refusal
# (including a run id gh cannot read); 2 a usage error; 3 the watch limit
# passed first (recorded as lib.sh's ops_timeout describes).
#
# Configuration (environment variables):
#   STEWARDSHIP_GH_REPO        repository (default epiphany40223/parishkit)
#   STEWARDSHIP_WATCH_MINUTES  watch limit in minutes (default 120, 1 to
#                              1440)
#   STEWARDSHIP_POLL_SECONDS   pause between checks (default 60, 1 to 3600)
#   STEWARDSHIP_WATCH_IGNORE_JOBS  space-separated ci.yml job ids whose
#                              failures (any matrix entry's too) do not
#                              count: another product's own jobs, which
#                              release.sh names (#2208). A run
#                              whose conclusion is a plain failure counts as
#                              passed when every failed job is ignored; a
#                              cancelled or timed-out run never does.

set -euo pipefail
here=$(CDPATH='' cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh disable=SC1091
. "$here/lib.sh"

usage() {
    echo "usage: $0 [-h] RUN_ID [PR_NUMBER]" >&2
}

if [ "${1-}" = -h ] || [ "${1-}" = --help ]; then
    sed -n '2,/^$/{s/^# \{0,1\}//;p;}' "$0"
    exit 0
fi
if [ $# -lt 1 ] || [ $# -gt 2 ]; then
    usage
    exit 2
fi
run=$1 pr=${2-}
if ! [[ $run =~ ^[0-9]+$ ]]; then
    ops_refuse "RUN_ID must be a numeric Actions run id, not '$run'"
fi
if [ -n "$pr" ] && ! [[ $pr =~ ^[0-9]+$ ]]; then
    ops_refuse "PR_NUMBER must be a pull request number, not '$pr'"
fi
repo=${STEWARDSHIP_GH_REPO:-epiphany40223/parishkit}
minutes=${STEWARDSHIP_WATCH_MINUTES:-120}
poll=${STEWARDSHIP_POLL_SECONDS:-60}
ops_require_bounded STEWARDSHIP_WATCH_MINUTES "$minutes" 1 1440
ops_require_bounded STEWARDSHIP_POLL_SECONDS "$poll" 1 3600
ops_require_gh_seconds
read -r -a ignore <<<"${STEWARDSHIP_WATCH_IGNORE_JOBS-}"

# Split $1, failed job names joined by the unit separator (a job name may
# contain ", ", as a matrix job with two values does), into counted (the
# ones whose job id, the name before any " (matrix values)", is not
# ignored) and ignored, both ", "-joined for display.
split_failed() {
    local name job skip
    counted="" ignored=""
    while IFS= read -r name; do
        [ -n "$name" ] || continue
        skip=0
        for job in ${ignore[@]+"${ignore[@]}"}; do
            if [ "${name%% (*}" = "$job" ]; then
                skip=1
            fi
        done
        if [ "$skip" = 1 ]; then
            ignored+="${ignored:+, }$name"
        else
            counted+="${counted:+, }$name"
        fi
    done <<<"${1//$'\x1f'/$'\n'}"
}

start=$SECONDS
first=1
while :; do
    # One line: status|conclusion|names (joined by the unit separator) of the
    # jobs that ended without success so far (failed, timed out,
    # cancelled, or completed with no conclusion; skipped and neutral are
    # not failures), so an ignored job's failure can never hide one.
    # A failed query (a network blip during a two-hour watch) is retried at
    # the next poll rather than ending the watch; the limit still applies.
    # Only the first query must succeed: a run id gh cannot read is refused,
    # and a first query that timed out (already recorded) exits 3.
    # Captured in this shell, not in $(...), so a signal stops the query at
    # once (lib.sh's ops_capture); a timeout returns 3 here rather than
    # ending the script.
    query=0
    # shellcheck disable=SC2016 # $c is a jq variable, not the shell's
    OPS_TIMEOUT_RETURNS=1 ops_capture state ops_gh run view "$run" --repo "$repo" --json status,conclusion,jobs \
        -q '"\(.status)|\(.conclusion)|" + ([.jobs[] | select((.conclusion // "") as $c | (.status == "completed" or $c != "") and $c != "success" and $c != "skipped" and $c != "neutral") | .name] | join("\u001f"))' || query=$?
    if [ "$query" != 0 ]; then
        if [ "$first" = 1 ] && [ "$query" = "$OPS_TIMEOUT_STATUS" ]; then
            exit "$OPS_TIMEOUT_STATUS"
        fi
        if [ "$first" = 1 ]; then
            ops_refuse "Cannot read Actions run $run in $repo"
        fi
        state="unreadable||"
    fi
    first=0
    IFS='|' read -r status conclusion failed <<<"$state"
    split_failed "$failed"
    if [ -n "$counted" ]; then
        echo "FAILED EARLY: run $run ($status): failed jobs: $counted"
        exit 1
    fi
    if [ "$status" = completed ]; then
        # Only a plain failure, caused by ignored jobs alone, is forgiven; a
        # cancelled or timed-out run never is.
        if [ "$conclusion" != success ] &&
            { [ "$conclusion" != failure ] || [ -z "$ignored" ]; }; then
            echo "FAILED: run $run completed with conclusion '$conclusion'"
            exit 1
        fi
        if [ -n "$ignored" ]; then
            echo "DONE: run $run completed; only ignored jobs failed: $ignored"
        else
            echo "DONE: run $run completed successfully"
        fi
        if [ -n "$pr" ]; then
            # Informational only: the run's outcome is already decided, so
            # a failure or a timeout (recorded) does not change it.
            OPS_TIMEOUT_RETURNS=1 ops_gh pr view "$pr" --repo "$repo" --json mergeable \
                -q '"mergeable=" + .mergeable' || true
        fi
        exit 0
    fi
    # A failed or timed-out (recorded) conflict check is retried at the
    # next poll, as a failed run query is.
    mergeable=""
    if [ -n "$pr" ]; then
        OPS_TIMEOUT_RETURNS=1 ops_capture mergeable ops_gh pr view "$pr" --repo "$repo" \
            --json mergeable -q .mergeable || true
    fi
    if [ "$mergeable" = CONFLICTING ]; then
        echo "MERGE CONFLICT: pull request #$pr conflicts with its base"
        exit 1
    fi
    if [ $((SECONDS - start)) -ge $((minutes * 60)) ]; then
        ops_timeout "Actions run $run (last status $status)" "$minutes minutes" "$start"
    fi
    ops_log "run $run: $status"
    ops_sleep "$poll"
done
