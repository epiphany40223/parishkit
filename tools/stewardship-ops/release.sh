#!/usr/bin/env bash
# Tag and publish a release of one chosen commit on main, following the
# release evidence rule that .github/workflows/release.yml enforces: a
# release needs a successful full Stewardship CI run (a workflow_dispatch
# titled as release_evidence.py's FULL_RUN_TITLES lists) on a
# commit whose tree is identical to the tagged commit's or differs only in
# docs-safe paths or Sync's own (release_evidence.py holds the rule and its
# allowlist). See docs/guides/stewardship-operator-scripts.md.
#
# The release commit is chosen once (#2659): the SHA given with --commit
# (such as merge-train.sh's RELEASE-COMMIT), or else main's head as step 1
# reads it. Every check below runs against that commit, and the tag names
# exactly it, so main may move on meanwhile without changing what is
# released. Run this from a worktree at the release commit (for main's
# head, a checkout of current main): release.yml applies the tagged tree's
# own copy of the evidence rule, and this script uses its own checkout's.
#
# Steps, stopping at the first failure:
#   1. Check that the git remote is the GitHub repository, fetch main from
#      it, choose the release commit, and check that main's history holds
#      it (as release.yml does), that a chosen commit descends from the
#      previous release in main's history (never behind or beside a release
#      already made), that its committed pyproject.toml version
#      (read from the commit with tomllib, as release.yml does) is VERSION
#      and that neither tag stewardship-vVERSION nor the old-prefix
#      vVERSION (releases up to 1.23.0, #2203) exists locally or on the
#      remote, so a release is never tagged twice. Land the version bump
#      first.
#      Check too that this gh can run step 6's gh attestation verify with
#      its flags, so an older gh is refused before anything is tagged.
#      Refuse a tree whose frozen schema files need an earlier release to
#      have shipped another one first (release_evidence.py release-order).
#   2. Ask release_evidence.py which full run decides for that commit (the
#      run release.yml will check). CI_RUN_ID must be that run. Without it,
#      use that run when it passed or is still running, and otherwise
#      dispatch a new full run on main and find it on the commit; an already
#      tested tree (such as a train head merged in order) needs no second
#      run. A dispatch tests main's head, so when main is not the release
#      commit (as read in step 1 and again just before the dispatch),
#      refuse instead, naming the commands that start a full run on it:
#        git push REMOTE SHA:refs/heads/release-evidence/VERSION
#        gh workflow run ci.yml --ref release-evidence/VERSION -f jobs=all
#      then run this again with --commit SHA VERSION and that run's id.
#      When main has moved past the commit only in docs-safe paths or
#      another product's own (release_evidence.py covers --evidence
#      MAIN_HEAD --commit SHA exits 0), a full Stewardship run on main
#      covers it too. The nightly evidence run dispatches one by itself
#      (#2787); to have it now, dispatch only Stewardship's jobs, so a run
#      covering Sync on main's head stays Sync's deciding run:
#        gh workflow run ci.yml --ref main -f jobs=all -f product=stewardship
#   3. Watch the run with ci-watch.sh, then check that it is still the
#      deciding run and that it completed successfully. Whether a run's
#      commit is readable is decided by the remote (release_evidence.py
#      fetches it into an empty repository), as for release.yml's fresh
#      clone; keep a train branch until the release run has passed. When
#      the evidence tree differs (in documentation or another product's
#      own paths, such as Sync's), run release.yml's documentation checks
#      and its re-check (release_evidence.py recheck: ruff, the
#      import-boundary test and each changed product's fast tests, #2208)
#      on the release commit in a temporary worktree. Only another
#      product's failed fast tests let the release go ahead, with a
#      WARNING line.
#   4. Ask for the tag name to be typed (skipped with --yes; waited for
#      STEWARDSHIP_CONFIRM_MINUTES, then recorded as a timeout), check once
#      more that the run still decides and passed, create the annotated
#      tag stewardship-vVERSION at the release commit and push it; a failed
#      push deletes the local tag again. Pushing a release tag needs a
#      human's explicit authorization; running this is that act. git
#      fetch, ls-remote and push have a two-minute limit each.
#   5. Wait for the new release.yml run (a push of the tag on that commit)
#      and read the published image digest from its "Application image:"
#      log line.
#   6. Verify the image's build provenance with gh attestation verify: it
#      must be signed by this repository's release.yml for the tag, on a
#      GitHub-hosted runner (#392 M2). Only then print the digest on stdout;
#      a failed verification prints nothing there and exits 1.
#
# Usage: tools/stewardship-ops/release.sh [-h] [--yes] [--commit SHA]
#            VERSION [CI_RUN_ID]
#
# Exit status: 0 published; 1 a refusal or failure; 2 a usage error; 3 a
# wait passed its limit (recorded as lib.sh's ops_timeout describes).
#
# Configuration (environment variables):
#   STEWARDSHIP_GH_REPO        repository (default epiphany40223/parishkit)
#   STEWARDSHIP_GIT_REMOTE     git remote for that repository (default origin)
#   STEWARDSHIP_IMAGE_REPO     image repository whose digest is printed
#                              (default ghcr.io/epiphany40223/parishkit/stewardship)
#   STEWARDSHIP_PYTHON         Python 3.11 or newer (default python3); with
#                              pymarkdown, pytest, ruff and the project's
#                              development requirements when the evidence
#                              tree differs (for the documentation checks
#                              and the re-check)
#   STEWARDSHIP_FIND_MINUTES   how long to wait for a dispatched or release
#                              run to appear (default 5, 1 to 1440)
#   STEWARDSHIP_WATCH_MINUTES  ci-watch.sh's limit per run (default 120, 1
#                              to 1440)
#   STEWARDSHIP_POLL_SECONDS   pause between checks (default 60, 1 to 3600)
#   STEWARDSHIP_CONFIRM_MINUTES  how long step 4 waits for the tag name to be
#                              typed (default 60, 1 to 1440)

set -euo pipefail
here=$(CDPATH='' cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh disable=SC1091
. "$here/lib.sh"

usage() {
    echo "usage: $0 [-h] [--yes] [--commit SHA] VERSION [CI_RUN_ID]" >&2
}

# commit_given: --commit was given at all, so even an empty value (a
# variable that failed to expand, say) is refused, never taken as main.
yes=0 commit_given=0 commit_arg=""
while [ $# -gt 0 ]; do
    case "$1" in
        -h | --help)
            sed -n '2,/^$/{s/^# \{0,1\}//;p;}' "$0"
            exit 0
            ;;
        --yes)
            yes=1
            shift
            ;;
        --commit)
            if [ $# -lt 2 ]; then
                usage
                exit 2
            fi
            commit_given=1 commit_arg=$2
            shift 2
            ;;
        *) break ;;
    esac
done
if [ $# -lt 1 ] || [ $# -gt 2 ] || [[ $1 == -* ]]; then
    usage
    exit 2
fi
version=$1 run=${2-}
if ! [[ $version =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]; then
    ops_refuse "VERSION must be MAJOR.MINOR.PATCH, such as 1.2.3, not '$version'"
fi
if [ -n "$run" ] && ! [[ $run =~ ^[0-9]+$ ]]; then
    ops_refuse "CI_RUN_ID must be a numeric Actions run id, not '$run'"
fi
if [ "$commit_given" = 1 ] && ! [[ $commit_arg =~ ^[0-9a-f]{7,40}$ ]]; then
    ops_refuse "--commit must be a commit SHA (7 to 40 lowercase hex digits), not '$commit_arg'"
fi
# Release tags are stewardship-vVERSION since 1.24.0 (#2203; the prefix is
# tools/release_tags.py's TAG_PREFIX); earlier releases were vVERSION.
tag=stewardship-v$version old_tag=v$version
repo=${STEWARDSHIP_GH_REPO:-epiphany40223/parishkit}
remote=${STEWARDSHIP_GIT_REMOTE:-origin}
image_repo=${STEWARDSHIP_IMAGE_REPO:-ghcr.io/epiphany40223/parishkit/stewardship}
python=${STEWARDSHIP_PYTHON:-python3}
find_minutes=${STEWARDSHIP_FIND_MINUTES:-5}
poll=${STEWARDSHIP_POLL_SECONDS:-60}
ops_require_bounded STEWARDSHIP_FIND_MINUTES "$find_minutes" 1 1440
ops_require_bounded STEWARDSHIP_POLL_SECONDS "$poll" 1 3600
ops_require_gh_seconds
confirm_minutes=${STEWARDSHIP_CONFIRM_MINUTES:-60}
ops_require_bounded STEWARDSHIP_CONFIRM_MINUTES "$confirm_minutes" 1 1440
confirm_seconds=$((confirm_minutes * 60))
checkout=$(CDPATH='' cd "$here/../.." && pwd)
git=(git -C "$checkout")

# 1. The remote is the repository gh acts on.
ops_require_github_remote "$checkout" "$remote" "$repo"

# The release commit, chosen once: --commit's, or main's head as read now
# (#2659). Every later check runs on, and the tag names, exactly $sha.
# main is fetched once, here, either way: its history must hold $sha. It is
# never read again; only step 2's dispatch tests main's head, and that runs
# only when $sha is the head read here.
ops_limited 120 "git fetch of main" "${git[@]}" fetch -q --no-tags "$remote" "+refs/heads/main:refs/remotes/$remote/main"
main_head=$("${git[@]}" rev-parse "$remote/main")
sha=$main_head
if [ "$commit_given" = 1 ]; then
    if ! sha=$("${git[@]}" rev-parse -q --verify "$commit_arg^{commit}"); then
        ops_refuse "--commit $commit_arg is not a commit in this checkout, so it is not in main's history as fetched from $remote"
    fi
fi
# release.yml checks this too, on the tag; a commit picked from main
# always passes, however far main has moved on since.
if ! "${git[@]}" merge-base --is-ancestor "$sha" "$remote/main"; then
    ops_refuse "The release commit $sha is not in main's history; only a merged commit can be released"
fi
# Any commit in main's history passes that, even one from before the
# previous release, or reachable only through a merge's second parent. The
# release commit must descend from the previous release that main's history
# holds (release_evidence.py previous-release, the remote's annotated
# release tags), so a release never goes back behind one already made.
# main's head descends from it by definition.
if [ "$sha" != "$main_head" ]; then
    previous="" listed=0 began=$SECONDS
    ops_capture previous ops_job "finding the previous release" "$python" \
        "$here/release_evidence.py" previous-release --commit "$main_head" \
        --checkout "$checkout" --remote "$remote" || listed=$?
    if [ "$listed" = "$OPS_TIMEOUT_STATUS" ]; then
        ops_timeout "a git call in finding the previous release (named above)" "its own limit" "$began"
    fi
    if [ "$listed" != 0 ]; then
        ops_refuse "Cannot find the previous release on $remote (named above); not tagging"
    fi
    read -r previous_tag previous_sha <<<"$previous" || true
    if [ -n "${previous_sha:-}" ] &&
        ! "${git[@]}" merge-base --is-ancestor "$previous_sha" "$sha"; then
        ops_refuse "The release commit $sha does not descend from the previous release $previous_tag ($previous_sha); only a commit after it can be released"
    fi
fi

# Its committed version, and no existing tag.
if ! committed=$("${git[@]}" show "$sha:pyproject.toml" | "$python" -c \
    'import sys, tomllib; print(tomllib.load(sys.stdin.buffer)["project"]["version"])'); then
    ops_refuse "Cannot read the project version from $sha's pyproject.toml with $python (Python 3.11 or newer; set STEWARDSHIP_PYTHON)"
fi
if [ "$committed" != "$version" ]; then
    ops_refuse "The release commit $sha is version '$committed', not $version; land the version bump first"
fi
# Either name for this version means it was released (or is being): never
# tag it a second time under the other prefix.
for existing in "$tag" "$old_tag"; do
    if "${git[@]}" rev-parse -q --verify "refs/tags/$existing" >/dev/null; then
        ops_refuse "Tag $existing already exists in this checkout"
    fi
done
ops_capture remote_tag ops_limited 120 "git ls-remote" "${git[@]}" ls-remote --tags "$remote" \
    "refs/tags/$tag" "refs/tags/$old_tag"
if [ -n "$remote_tag" ]; then
    ops_refuse "Tag $tag or $old_tag already exists on $remote"
fi
ops_log "release commit $sha (version $version; main is $main_head)"

# Some frozen schema files need an earlier release to have shipped another
# (#1834: the digest retirement needs the report email conversion already
# deployed); a release carrying both could never be deployed. The table and
# its reasons are in release_evidence.py; it logs each refusal.
order=0 began=$SECONDS
ops_job "the release-order check" "$python" "$here/release_evidence.py" release-order \
    --commit "$sha" --checkout "$checkout" --remote "$remote" || order=$?
if [ "$order" = "$OPS_TIMEOUT_STATUS" ]; then
    ops_timeout "a git call in the release-order check of $sha (named above)" "its own limit" "$began"
fi
if [ "$order" != 0 ]; then
    ops_refuse "The release commit $sha cannot be released yet: it needs an earlier release first (named above); not tagging"
fi

# Step 6 verifies the image with gh attestation verify; a gh too old for it
# or its flags would otherwise fail there, after the tag is pushed, with a
# misleading "did not verify". Ask its help text now, before any tag exists.
help_status=0 gh_help=""
OPS_TIMEOUT_RETURNS=1 ops_capture --stderr gh_help ops_gh attestation verify --help ||
    help_status=$?
# The capture also took the timeout record and gh's own error text; show
# them, since nothing else will.
if [ "$help_status" -ne 0 ]; then
    printf '%s\n' "$gh_help" >&2
fi
if [ "$help_status" = "$OPS_TIMEOUT_STATUS" ]; then
    exit "$OPS_TIMEOUT_STATUS"
fi
# Match the flag where the help's flag table lists it, not in prose. The
# name ends at a space or line end, or at "[" because gh 2.105 and newer
# list a boolean flag with its optional value, as
# "--deny-self-hosted-runners[=true|false]" (#2480).
for flag in --signer-workflow --source-ref --deny-self-hosted-runners; do
    if [ "$help_status" -ne 0 ] || ! grep -q -E -e "^ +(-[A-Za-z], )?$flag( |\[|\$)" <<<"$gh_help"; then
        ops_refuse "This gh ($(command -v gh)) cannot run gh attestation verify $flag; upgrade gh before releasing"
    fi
done

# The ids of the newest workflow_dispatch CI runs on this commit that are
# named as this script's own dispatch is ("CI (jobs: all)"), newest first:
# a one-product run such as "CI (sync: all)", dispatched for Sync's
# evidence, may be on the same commit, and must never be taken for ours
# (#2208).
dispatch_runs() {
    ops_gh run list --repo "$repo" --workflow ci.yml --event workflow_dispatch \
        --commit "$sha" --limit 20 --json databaseId,displayTitle \
        -q '.[] | select(.displayTitle == "CI (jobs: all)") | .databaseId'
}

# The ids of release.yml runs for a push of the tag on this commit.
release_runs() {
    ops_gh run list --repo "$repo" --workflow release.yml --branch "$tag" \
        --commit "$sha" --event push --limit 20 --json databaseId -q '.[].databaseId'
}

# Set variable $1 to the first id from command "$3" that is not among "$4"
# (ids seen before the dispatch or push); $2 says what for the timeout
# record. The listing runs in this shell (ops_capture), so a signal stops it
# at once; a listing that fails or passes its limit (recorded) is listed
# again at the next poll.
await_new_run() {
    local what=$2 list=$3 before=$4 start=$SECONDS listed found
    while :; do
        listed=""
        OPS_TIMEOUT_RETURNS=1 ops_capture listed "$list" || true
        found=$(printf '%s\n' "$listed" | grep -vxF -e "${before:-none}" | head -n 1 || true)
        if [ -n "$found" ]; then
            printf -v "$1" '%s' "$found"
            return
        fi
        if [ $((SECONDS - start)) -ge $((find_minutes * 60)) ]; then
            ops_timeout "$what" "$find_minutes minutes" "$start"
        fi
        ops_sleep "$poll"
    done
}

# Watch run $1 with ci-watch.sh (its lines on stderr, so stdout carries only
# the digest), ignoring the failed jobs whose ids $2 lists. A
# watch that timed out ends this script with the same status.
watch() {
    # ${2-}: the release run's watch passes no ignore list, and set -u
    # (bash 4 and later) refuses an unset $2 in a substitution.
    local status=0 ignore=${2-}
    # A job this shell waits for, so a signal stops the watch at once; the
    # watch limits each of its own calls, and the watch as a whole.
    STEWARDSHIP_WATCH_IGNORE_JOBS=${ignore//$'\n'/ } ops_job "the watch of CI run $1" \
        "$here/ci-watch.sh" "$1" >&2 || status=$?
    if [ "$status" = "$OPS_TIMEOUT_STATUS" ]; then
        exit "$OPS_TIMEOUT_STATUS"
    fi
    return "$status"
}

# Set chosen, status, conclusion, head and docs from the deciding full run
# for the release commit, as release.yml will choose it (all empty when none
# qualifies). A failed lookup ends the script.
# The script limits each git and gh call itself (logging what, limit and
# elapsed on stderr) and exits 3 past a limit, recorded here too. Once a run
# is named, the script also reads it directly (#730) and re-reads a run
# listing that omits it, shows it in a stale state or lets another run
# decide, a bounded number of times, min(STEWARDSHIP_POLL_SECONDS, 10)
# seconds apart, scaled per retry. The listing decides, as for release.yml,
# and only when it agrees with the direct read: a persistent disagreement
# decides no run, so neither a stale listed success nor a run release.yml
# could not see is ever tagged.
evidence() {
    local line found=0 start=$SECONDS given=()
    if [ -n "$run" ]; then
        given=(--run "$run" --retry-seconds "$((poll < 10 ? poll : 10))")
    fi
    ops_capture line ops_job "the release evidence lookup" "$python" \
        "$here/release_evidence.py" select --repo "$repo" --commit "$sha" \
        --checkout "$checkout" --remote "$remote" ${given[@]+"${given[@]}"} || found=$?
    if [ "$found" = "$OPS_TIMEOUT_STATUS" ]; then
        ops_timeout "a git or gh call in the release evidence lookup (named above)" "its own limit" "$start"
    fi
    if [ "$found" != 0 ]; then
        ops_refuse "Cannot look up the release evidence for $sha"
    fi
    read -r chosen status conclusion head docs attempt <<<"$line" || true
}

# Documentation is a test input, and another product's own paths (#2208)
# never met the whole-tree checks. When the evidence tree differs from the
# release commit's (docs-safe paths or Sync's own only), run the checks
# release.yml will run on the tag in a temporary worktree of that commit: Markdown
# lint, release_evidence.py's docs-tests, and its recheck (ruff, the
# import-boundary test and the changed product's fast tests, when another
# product's paths differ). A failure refuses here, before the tag is pushed.
# They need STEWARDSHIP_PYTHON to be a development environment.
#
# Both run as the temporary worktree's own release_evidence.py (the tagged
# tree's copy, as release.yml uses), which runs each check under its Python
# limited(): in a session of its own, stopped as a whole past its own limit
# (#2671 B4), with its output on stderr. Each run is a job of this shell
# (ops_limited, its stdout captured with ops_capture) whose limit is above
# every inner limit and git call it makes, so an inner limit fires first;
# a signal stops it at once, and it then stops its check, within the
# longer grace it gets here (OPS_NESTED_GRACE_SECONDS). Past an inner
# limit it prints "timed out: WHAT (limit N s, elapsed M s)", recorded here
# as every timeout is (record_inner_timeout).
docs_checks() {
    local checked=0 out="" checks warning tool began
    if [ "${docs:-0}" = 0 ]; then
        return 0
    fi
    docs_tree=$(mktemp -d)/tree
    # Remove the worktree however this ends: a refusal, a timeout (exit 3)
    # or a signal (129, 130 or 143) all leave through EXIT.
    trap remove_docs_tree EXIT
    ops_limited 120 "git worktree add of $sha" "${git[@]}" worktree add -q --detach "$docs_tree" "$sha"
    tool=$docs_tree/tools/stewardship-ops/release_evidence.py
    # A release commit older than docs-checks (#2671) has a tool without it,
    # whose argparse would fail with "invalid choice", reported as a failed
    # check. Say what it is instead: that commit's own release.sh runs its
    # own steps.
    if ! PYTHONPATH=$docs_tree/src ops_limited 120 "the docs-checks help of $sha" \
        "$python" "$tool" docs-checks --help >/dev/null; then
        ops_refuse "The release_evidence.py of $sha has no docs-checks command (the commit predates it); run release.sh from a worktree at $sha; not tagging"
    fi
    ops_log "documentation checks on $sha: Markdown lint and the documentation tests"
    began=$SECONDS
    PYTHONPATH=$docs_tree/src OPS_TIMEOUT_RETURNS=1 \
        OPS_GRACE_SECONDS=$OPS_NESTED_GRACE_SECONDS ops_capture out \
        ops_limited 2400 "the documentation checks of $sha" \
        "$python" "$tool" docs-checks --checkout "$docs_tree" --python "$python" ||
        checked=$?
    record_inner_timeout "$checked" "$out" "the documentation checks of $sha" "$began"
    if [ "$checked" = 0 ]; then
        # recheck prints what ran and a warning (another product's fast
        # tests failed, which never refuses, #2208).
        began=$SECONDS
        PYTHONPATH=$docs_tree/src OPS_TIMEOUT_RETURNS=1 \
            OPS_GRACE_SECONDS=$OPS_NESTED_GRACE_SECONDS ops_capture out \
            ops_limited 4500 "the re-check of $sha for another product's paths" \
            "$python" "$tool" recheck --evidence "$head" --commit "$sha" \
            --checkout "$docs_tree" --remote "$remote" --python "$python" || checked=$?
        record_inner_timeout "$checked" "$out" "the re-check of $sha" "$began"
    fi
    if [ "$checked" = 0 ]; then
        { IFS= read -r checks || true; IFS= read -r warning || true; } <<<"$out"
        if [ -n "$checks" ]; then
            ops_log "re-checked $sha: $checks"
        fi
        if [ -n "$warning" ]; then
            ops_log "WARNING: $warning; tagging continues"
        fi
    fi
    remove_docs_tree
    trap - EXIT
    if [ "$checked" = "$OPS_TIMEOUT_STATUS" ]; then
        exit "$OPS_TIMEOUT_STATUS"
    fi
    if [ "$checked" != 0 ]; then
        ops_refuse "The documentation checks or the re-check failed on $sha; not tagging"
    fi
}

# Record the inner timeout that release_evidence.py's output $2 names, when
# its status $1 says one passed (3); $3 says what ran, and $4 is the
# $SECONDS value when it began. Past the outer limit ops_limited has
# recorded its own, and the output carries no such line.
record_inner_timeout() {
    local out=$2
    if [ "$1" != "$OPS_TIMEOUT_STATUS" ]; then
        return 0
    fi
    if [[ $out =~ timed\ out:\ (.*)\ \(limit\ ([0-9]+)\ s,\ elapsed\ ([0-9]+)\ s\) ]]; then
        ops_record_timeout "${BASH_REMATCH[1]}, in $3" "${BASH_REMATCH[2]} s" \
            "$((SECONDS - BASH_REMATCH[3]))"
    elif [ -n "$out" ]; then
        # An inner timeout in a form this does not parse is still recorded.
        ops_record_timeout "$3 ($out)" "its own limit" "$4"
    fi
}

# Remove docs_checks' temporary worktree, or say where it was left.
remove_docs_tree() {
    if [ -n "${docs_tree:-}" ] && [ -d "$docs_tree" ]; then
        if ! "${git[@]}" worktree remove --force "$docs_tree" 2>/dev/null; then
            echo "Could not remove the temporary worktree $docs_tree; remove it with git worktree remove --force" >&2
        fi
    fi
    if [ -n "${docs_tree:-}" ]; then
        rmdir "$(dirname "$docs_tree")" 2>/dev/null || true
    fi
    docs_tree=""
}

# The documentation checks need a development environment; check for it
# before waiting on a long CI run rather than after.
require_docs_tools() {
    if [ "${docs:-0}" != 0 ] &&
        ! "$python" -c 'import django, pymarkdown, pytest, pytest_django, ruff' 2>/dev/null; then
        ops_refuse "The evidence tree differs from $sha (in documentation or Sync's own paths), so the documentation checks and the re-check must run here, but $python cannot import django, pymarkdown, pytest, pytest_django and ruff; set STEWARDSHIP_PYTHON to a development environment (requirements.txt installed)"
    fi
}

# Refuse a release commit that no passing or pending full run covers when
# a dispatch on main would test another commit ($1 says why), naming the
# exact commands for each way to start a run that covers it.
refuse_uncovered() {
    ops_refuse "No passing or pending full CI run covers the release commit $sha (deciding run '${chosen:-none}', ${status:-no run}/${conclusion:-}), and $1, so a dispatch on main would test another commit. Start a full run on the commit itself: git push $remote $sha:refs/heads/release-evidence/$version, then gh workflow run ci.yml --repo $repo --ref release-evidence/$version -f jobs=all, and once it appears run this again, from a worktree at $sha, with its id: tools/stewardship-ops/release.sh --commit $sha $version RUN_ID (keep the branch until the release run has passed). Or, when main has moved past the commit only in docs-safe paths or another product's own (release_evidence.py covers --evidence MAIN_HEAD --commit $sha exits 0), a full Stewardship run on main covers it too: the nightly evidence run dispatches one by itself, or start one now with gh workflow run ci.yml --repo $repo --ref main -f jobs=all -f product=stewardship, and pass that run's id the same way"
}

# 2. The CI run: the one named, an existing passing or pending one, or a
# freshly dispatched one.
evidence
if [ -n "$run" ]; then
    if [ "${chosen:-}" = "$run" ] && [ "$status" = unreadable ]; then
        ops_refuse "The commit $head of CI run $run cannot be fetched from $remote, so release.yml could not verify it; keep (or restore) the branch that holds it, or dispatch a new full run that covers $sha"
    fi
    if [ "${chosen:-}" != "$run" ]; then
        ops_refuse "CI run $run is not the full CI run that release.yml will check for $sha (that is '${chosen:-none}'); see release_evidence.py"
    fi
elif [ -n "${chosen:-}" ] && [ "$status" != unreadable ] &&
    { [ "$status" != completed ] || [ "$conclusion" = success ]; }; then
    run=$chosen
    ops_log "reusing full CI run $run on $head ($docs paths differ, none outside the docs-safe paths and those owned by another product)"
else
    # A dispatch tests main's head when GitHub starts it, so it can only be
    # this commit's evidence when this commit was main's head in step 1. A
    # chosen older commit needs a full run started on it some other way.
    if [ "$sha" != "$main_head" ]; then
        refuse_uncovered "main ($main_head) is not that commit"
    fi
    if [ "${status:-}" = unreadable ]; then
        ops_log "full CI run $chosen's commit $head cannot be read; a new full run on main will decide instead"
    fi
    ops_capture before dispatch_runs
    # Step 1's read of main is minutes old by now (the gh check, the
    # evidence lookup and its retries ran since), and main may move at any
    # time: read it again just before dispatching. A move after this read
    # still makes the run test another head; await_new_run then times out.
    # A timeout is already recorded (exit 3); any other failure is a refusal,
    # not git's own status.
    ops_capture now ops_limited 120 "git ls-remote of main" "${git[@]}" ls-remote "$remote" \
        refs/heads/main || {
        read_status=$?
        [ "$read_status" = "$OPS_TIMEOUT_STATUS" ] && exit "$OPS_TIMEOUT_STATUS"
        ops_refuse "Cannot read main's head from $remote before dispatching"
    }
    now=${now%%[[:space:]]*}
    if [ "$now" != "$sha" ]; then
        refuse_uncovered "main has moved since step 1 (it is now ${now:-unreadable})"
    fi
    ops_log "dispatching CI on main"
    ops_gh workflow run ci.yml --repo "$repo" --ref main -f jobs=all
    await_new_run run "the dispatched CI run on $sha to appear (if main moved, it ran on the new head)" dispatch_runs "$before"
fi
ops_log "CI run $run"
require_docs_tools

# 3. Watch it, then check that it still decides and that it passed. Another
# product's own jobs (sync-tests) cannot fail Stewardship's evidence
# (#2208); release_evidence.py names them, as it judges them.
# Assigned first, so a failed call is refused rather than ignored.
foreign=$("$python" "$here/release_evidence.py" foreign-jobs) ||
    ops_refuse "Cannot read the other products' job ids from release_evidence.py"
if ! watch "$run" "$foreign"; then
    ops_refuse "CI run $run did not pass; not tagging"
fi

# The deciding run must be $run and must have passed; $1 says when.
require_evidence() {
    evidence
    if [ "${chosen:-}" != "$run" ]; then
        ops_refuse "$1, the full CI run release.yml will check for $sha is '${chosen:-none}', not $run; re-run with it once it passes"
    fi
    if [ "$status/$conclusion" != completed/success ]; then
        ops_refuse "CI run $run is $status/$conclusion, not completed/success"
    fi
}
require_evidence "After the watch"
docs_checks
ops_log "release evidence: CI run $run on $head ($docs paths differ from $sha, none outside the docs-safe paths and those owned by another product)"
# A pass after re-running failed jobs is still evidence; say so (#158).
if [ "${attempt:-1}" -gt 1 ]; then
    ops_log "CI run $run passed on attempt $attempt, after its failed jobs were re-run"
fi

# 4. Confirm; then, immediately before tagging, check that no newer run
# took its place as the one release.yml will check; tag and push.
# The answer is waited for STEWARDSHIP_CONFIRM_MINUTES (PS-R-012): past
# that, the wait is recorded as a timeout and nothing is tagged; a re-run
# finds the same passing run at once. bash's read takes a signal at once.
if [ "$yes" != 1 ]; then
    (printf 'Type %s to create and push the annotated tag %s at %s: ' "$tag" "$tag" "$sha" >&2) ||
        true
    answer="" asked=$SECONDS read_status=0
    read -r -t "$confirm_seconds" answer || read_status=$?
    # Past -t's limit bash 4 and newer return above 128, but bash 3.2 (a
    # Mac's /bin/bash) returns 1, as at end of input; the clock tells the
    # two apart there.
    if [ "$read_status" -gt 128 ] ||
        { [ "$read_status" != 0 ] && [ $((SECONDS - asked)) -ge "$confirm_seconds" ]; }; then
        ops_timeout "the tag $tag to be confirmed" "$confirm_minutes minutes" "$asked"
    fi
    if [ "$answer" != "$tag" ]; then
        ops_refuse "The tag was not confirmed"
    fi
fi
require_evidence "Just before tagging"
ops_capture before release_runs

# Delete the local tag again when its push did not finish (it failed,
# passed its limit, or a signal stopped it); whether such a push landed is
# unknown, so say so.
unpushed() {
    "${git[@]}" tag -d "$tag" >/dev/null 2>&1 || true
    (echo "Pushing $tag failed, so the local tag was deleted again; check git ls-remote --tags $remote before retrying." >&2) || true
}

# The EXIT trap is set before the tag exists, so a signal between the two
# cannot leave an unpushed local tag (step 1 found none in the checkout). A
# push past its limit (recorded) returns here, and a signal's exit runs the
# EXIT trap, so either way the local tag goes again.
pushed=0
trap unpushed EXIT
"${git[@]}" tag -a "$tag" -m "ParishKit $version" "$sha"
OPS_TIMEOUT_RETURNS=1 ops_limited 120 "git push of $tag" "${git[@]}" push -q "$remote" \
    "refs/tags/$tag" || pushed=$?
trap - EXIT
if [ "$pushed" != 0 ]; then
    unpushed
    if [ "$pushed" = "$OPS_TIMEOUT_STATUS" ]; then
        exit "$OPS_TIMEOUT_STATUS"
    fi
    exit 1
fi
ops_log "pushed $tag at $sha"

# 5. The release run on the tag, and the digest it published.
release=""
await_new_run release "the release.yml run for $tag to appear" release_runs "$before"
ops_log "release run $release"
if ! watch "$release"; then
    ops_refuse "Release run $release did not pass; the tag $tag stays pushed, see the run"
fi
# The complete log can lag the run's completion briefly; try a few times.
# Only the push step's "Application image:" line names the digest, so no
# other reference in the log (an attestation's, say) can be mistaken for it.
pattern="${image_repo//./\\.}@sha256:[0-9a-f]{64}"
digest=""
for _ in 1 2 3; do
    # A failed or timed-out (recorded) read is tried again.
    run_log=""
    OPS_TIMEOUT_RETURNS=1 ops_capture run_log ops_gh run view "$release" --repo "$repo" --log ||
        true
    digest=$(printf '%s\n' "$run_log" |
        grep -oE "Application image: \`$pattern\`" | grep -oE "$pattern" | sort -u || true)
    [ -z "$digest" ] || break
    ops_sleep "$poll"
done
if [ -z "$digest" ]; then
    ops_refuse "Release run $release passed but its log names no $image_repo digest; read the release notes"
fi
if [ "$(printf '%s\n' "$digest" | wc -l)" -ne 1 ]; then
    ops_refuse "Release run $release names more than one $image_repo digest; read the release notes"
fi

# 6. The image's provenance: signed by this repository's release workflow
# for this tag, on a GitHub-hosted runner. The package and the repository
# are public, so gh reads the image and its attestation without a registry
# login. Its output goes to stderr, so stdout carries only the digest.
if ! ops_gh attestation verify "oci://$digest" --repo "$repo" \
    --signer-workflow "$repo/.github/workflows/release.yml" \
    --source-ref "refs/tags/$tag" --deny-self-hosted-runners >&2; then
    ops_refuse "The build provenance of $digest did not verify; do not deploy it (see the gh output above and release run $release)"
fi
ops_log "verified the build provenance of $digest"
printf '%s\n' "$digest"
