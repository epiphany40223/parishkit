#!/usr/bin/env bash
# Release Stewardship by merging its Release Please pull request (#3241).
# Release Please (.github/workflows/release-please.yml) then tags the merge
# commit and drafts the GitHub Release, and the tag starts release.yml. See
# docs/guides/stewardship-operator-scripts.md.
#
# Merge first, then test (the default): the tag fixes the commit, so main may
# move on at once (#2659). release.yml runs the full CI suite on the tag,
# unless a full run that covers that tree exists already, and publishes the
# draft only once it has passed. A failure publishes nothing and spends the
# version number.
#
# Test first (--test-first), for a major version, which this insists on, or
# any release with manual prerequisites: a failed one would be costly. The
# run that covers the release must pass before this merges. A release is
# main's head plus the version, so that is a run on main's head, and main
# must hold still from its start until the merge.
#
# Steps, stopping at the first failure:
#   1. Check that the git remote is the GitHub repository; fetch main; find
#      the one open release pull request. Check that it is ready: built on
#      main's head by a Release Please run that succeeded there (an older one
#      would leave the newest changes out of the version and the changelog);
#      titled for VERSION; mergeable; and every check main's branch rules
#      require of it passed. GitHub is not left to refuse: the login used
#      here may be one that its rules let through. Check that the version
#      file says VERSION and that no tag for it exists, here or on the
#      remote; that this gh can run step 5's gh attestation verify with its
#      flags; that the tree needs no earlier release first
#      (release_evidence.py release-order, #1834); and that the release
#      record's floor and manual prerequisites would pass release.yml's
#      check-tag (tools/ci/release_record.py floor, #3517).
#   2. Ask which full CI run covers the release, by release.yml's own rule
#      (release_evidence.py select). A failed one is refused: release.yml
#      would refuse it too, after the version was spent. With --test-first
#      there must be one (CI_RUN_ID, when given, must be it); watch it with
#      ci-watch.sh until it has passed. This never starts a run.
#   3. Ask for the tag name to be typed (skipped with --yes; waited for
#      STEWARDSHIP_CONFIRM_MINUTES, then recorded as a timeout); check the
#      run, the pull request and main's head once more; and merge the pull
#      request, only at the head checked here. Merging it is what releases,
#      so running this needs a release's authorization
#      (docs/specs/intro/spec.md, "Versioning and releases").
#   4. Wait for the release.yml run that Release Please's tag starts (with
#      its full CI run, up to two hours or so), and read the published image
#      digest from its "Application image:" line.
#   5. Verify the image's build provenance with gh attestation verify: it
#      must be signed by this repository's release.yml for the tag, on a
#      GitHub-hosted runner (#392 M2). Only then print the digest on stdout;
#      a failed verification prints nothing there and exits 1.
#
# Once step 3 has merged, a re-run refuses (the pull request is closed):
# watch the release.yml run instead; its GitHub Release names the digest. A
# release.yml run that fails says in its summary how to recover.
#
# Usage: tools/stewardship-ops/release.sh [-h] [--yes] VERSION
#        tools/stewardship-ops/release.sh [--yes] --test-first VERSION [CI_RUN_ID]
#
# Exit status: 0 published; 1 a refusal or failure; 2 a usage error; 3 a
# wait passed its limit (recorded as lib.sh's ops_timeout describes).
#
# Configuration (environment variables):
#   STEWARDSHIP_GH_REPO        repository (default epiphany40223/parishkit)
#   STEWARDSHIP_GIT_REMOTE     git remote for that repository (default origin)
#   STEWARDSHIP_IMAGE_REPO     image repository whose digest is printed
#                              (default ghcr.io/epiphany40223/parishkit/stewardship)
#   STEWARDSHIP_PYTHON         Python 3.11 or newer (default python3)
#   STEWARDSHIP_FIND_MINUTES   how long to wait for Release Please's tag to
#                              start release.yml (default 15, 1 to 1440)
#   STEWARDSHIP_WATCH_MINUTES  ci-watch.sh's limit for --test-first's CI run
#                              (default 120, 1 to 1440)
#   STEWARDSHIP_RELEASE_MINUTES  ci-watch.sh's limit for the release.yml run,
#                              its full CI run included (default 360, 1 to
#                              1440)
#   STEWARDSHIP_POLL_SECONDS   pause between checks (default 60, 1 to 3600)
#   STEWARDSHIP_CONFIRM_MINUTES  how long step 3 waits for the tag name to be
#                              typed (default 60, 1 to 1440)

set -euo pipefail
here=$(CDPATH='' cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh disable=SC1091
. "$here/lib.sh"

usage() {
    echo "usage: $0 [-h] [--yes] VERSION | $0 [--yes] --test-first VERSION [CI_RUN_ID]" >&2
}

yes=0 test_first=0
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
        --test-first)
            test_first=1
            shift
            ;;
        *) break ;;
    esac
done
if [ $# -lt 1 ] || [ $# -gt $((test_first + 1)) ] || [[ $1 == -* ]]; then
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
# Only a breaking change gives X.0.0: manual prerequisites, or a platform no
# longer supported (docs/specs/intro/spec.md, "Commit messages").
if [[ $version == *.0.0 ]] && [ "$test_first" != 1 ]; then
    ops_refuse "$version is a major version, whose release is tested before it is merged: start a full run on main, hold main still, and use --test-first"
fi
# Release tags are stewardship-vVERSION since 1.24.0 (#2203; the prefix is
# tools/release_tags.py's TAG_PREFIX); earlier releases were vVERSION.
tag=stewardship-v$version old_tag=v$version
# Release Please's branch and title for this component
# (.github/release-please/stewardship.json).
branch="release-please--branches--main--components--stewardship"
title="chore(release): release stewardship $version"
repo=${STEWARDSHIP_GH_REPO:-epiphany40223/parishkit}
remote=${STEWARDSHIP_GIT_REMOTE:-origin}
image_repo=${STEWARDSHIP_IMAGE_REPO:-ghcr.io/epiphany40223/parishkit/stewardship}
python=${STEWARDSHIP_PYTHON:-python3}
find_minutes=${STEWARDSHIP_FIND_MINUTES:-15}
watch_minutes=${STEWARDSHIP_WATCH_MINUTES:-120}
release_minutes=${STEWARDSHIP_RELEASE_MINUTES:-360}
poll=${STEWARDSHIP_POLL_SECONDS:-60}
ops_require_bounded STEWARDSHIP_WATCH_MINUTES "$watch_minutes" 1 1440
ops_require_bounded STEWARDSHIP_RELEASE_MINUTES "$release_minutes" 1 1440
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

# main's head, and the release pull request. A fork's branch may carry the
# same name, so only this repository's own counts.
ops_limited 120 "git fetch of main" "${git[@]}" fetch -q --no-tags "$remote" "+refs/heads/main:refs/remotes/$remote/main"
main_head=$("${git[@]}" rev-parse "$remote/main")
listed=""
ops_capture listed ops_gh pr list --repo "$repo" --state open --base main --head "$branch" \
    --json number,headRefOid,isCrossRepository \
    -q '.[] | select(.isCrossRepository | not) | "\(.number) \(.headRefOid)"' ||
    ops_refuse "Cannot list the open release pull requests"
read -r pull pull_head <<<"$listed" || true
if ! [[ ${pull:-} =~ ^[0-9]+$ && ${pull_head:-} =~ ^[0-9a-f]{40}$ ]]; then
    ops_refuse "No open Release Please pull request ($branch): nothing user-visible has merged since the last release, or it has merged already (then watch the release.yml run for $tag, whose GitHub Release names the digest)"
fi
ops_limited 120 "git fetch of #$pull's head" "${git[@]}" fetch -q --no-tags "$remote" "$pull_head"

# Release Please builds the branch as one commit on main's head, so its tree
# is exactly what merging it onto that head releases, and every check below
# judges the pull request's own commit.
rebuild="gh workflow run release-please.yml --repo $repo --ref main -f product=stewardship"
built=$("${git[@]}" rev-list --parents -n 1 "$pull_head")
if [ "$built" != "$pull_head $main_head" ]; then
    ops_refuse "Release pull request #$pull ($pull_head) was built on ${built#* }, not on main's head $main_head, so it may lack main's newest changes; rebuild it ($rebuild), wait for its checks, then run this again"
fi
committed=$("${git[@]}" show "$pull_head:src/parishkit/stewardship/version.py" |
    sed -n 's/^VERSION = "\([^"]*\)".*/\1/p') || committed=""
if [ "$committed" != "$version" ]; then
    ops_refuse "Release pull request #$pull would release version '$committed', not $version"
fi
# Either name for this version means it was released (or is being).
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
ops_log "release pull request #$pull ($pull_head) onto main ($main_head): version $version"

# Set the variable $1 to the output of the gh call after $2, which says what
# it reads; refuse, saying so, when it fails.
read_gh() {
    local name=$1 what=$2
    shift 2
    ops_capture "$name" ops_gh "$@" || {
        read_status=$?
        [ "$read_status" = "$OPS_TIMEOUT_STATUS" ] && exit "$OPS_TIMEOUT_STATUS"
        ops_refuse "Cannot read $what"
    }
}

# Refuse unless the pull request is ready to merge now: $1 says when. Asked
# in step 1 and again just before merging, never left to GitHub, whose rules
# let some logins through (and gh itself lets a state it read as UNKNOWN
# through).
require_ready() {
    local state="" head="" named="" required checks builds name bucket found tries=0
    # GitHub answers UNKNOWN while it works the state out, which it starts to
    # do when asked.
    while :; do
        read_gh state "pull request #$pull" pr view "$pull" --repo "$repo" \
            --json headRefOid,mergeStateStatus,title \
            -q '"\(.headRefOid) \(.mergeStateStatus) \(.title)"'
        read -r head state named <<<"$state"
        if [ "$state" != UNKNOWN ] || [ "$tries" -ge 5 ]; then
            break
        fi
        tries=$((tries + 1))
        ops_sleep "$((poll < 10 ? poll : 10))"
    done
    if [ "$head" != "$pull_head" ]; then
        ops_refuse "$1, #$pull's head is ${head:-unreadable}, not the $pull_head checked here; run this again"
    fi
    # Release Please takes the tag's version from the title.
    if [ "$named" != "$title" ]; then
        ops_refuse "$1, #$pull is titled '$named', not '$title', which names the tag; rebuild it ($rebuild)"
    fi
    # The branch rules' own list, so a check that never reported is missed.
    read_gh required "main's required checks" api "repos/$repo/rules/branches/main" \
        -q '.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context'
    if [ -z "$required" ]; then
        ops_refuse "main's branch rules require no check at all, which cannot be right"
    fi
    read_gh checks "#$pull's checks" pr checks "$pull" --repo "$repo" \
        --json bucket,name -q '.[] | "\(.bucket) \(.name)"'
    while IFS= read -r name; do
        found=$(while read -r bucket check; do
            [ "$check" != "$name" ] || echo "$bucket"
        done <<<"$checks" | sort -u)
        if [ "$found" != pass ]; then
            ops_refuse "$1, #$pull's required check $name has not passed (${found:-not reported}); wait for it or fix it, then run this again"
        fi
    done <<<"$required"
    case $state in
        CLEAN | UNSTABLE | HAS_HOOKS) ;;
        *)
            ops_refuse "$1, GitHub says #$pull cannot be merged ($state) although its required checks passed: it may need an approval"
            ;;
    esac
    # The newest build of this pull request on main's head. The names are
    # release-please.yml's run-name.
    read_gh builds "the Release Please runs on $main_head" run list --repo "$repo" \
        --workflow release-please.yml --branch main --commit "$main_head" --limit 50 \
        --json displayTitle,status,conclusion \
        -q '.[] | select(.displayTitle == "Release Please (build: stewardship)") | "\(.status)/\(.conclusion)"'
    builds=${builds%%$'\n'*}
    if [ "$builds" != completed/success ]; then
        ops_refuse "$1, the newest Release Please build on main's head $main_head is ${builds:-missing}, not completed/success; run one ($rebuild), then run this again"
    fi
}
require_ready "Before anything else"

# Some frozen schema files need an earlier release to have shipped another
# (#1834: the digest retirement needs the report email conversion already
# deployed); a release carrying both could never be deployed. The table and
# its reasons are in release_evidence.py; it logs each refusal.
order=0 began=$SECONDS
ops_lookup "the release-order check" "$python" "$here/release_evidence.py" release-order \
    --commit "$pull_head" --checkout "$checkout" --remote "$remote" || order=$?
if [ "$order" = "$OPS_TIMEOUT_STATUS" ]; then
    ops_timeout "a git call in the release-order check (named above)" "its own limit" "$began"
fi
if [ "$order" != 0 ]; then
    ops_refuse "#$pull cannot be released yet: it needs an earlier release first (named above); not merging"
fi

# The release record's floor and manual prerequisites (#3517; host-tooling
# spec, HT-R-015 and P-16). release.yml's check-tag refuses a release that
# breaks their rules only once its tag exists, which spends the number, so
# ask the same now of the pull request's own tree: its floor, its
# prerequisites file (with docs/, whose guides the entries name) and the
# tool that reads them, against the release before it. check-tag stays the
# backstop, and alone asks GitHub whether the floor is a release.
previous="" found=0 began=$SECONDS
ops_capture previous ops_lookup "the previous-release lookup" "$python" \
    "$here/release_evidence.py" previous-release --commit "$pull_head" \
    --checkout "$checkout" --remote "$remote" || found=$?
if [ "$found" = "$OPS_TIMEOUT_STATUS" ]; then
    ops_timeout "a git call in the previous-release lookup (named above)" "its own limit" "$began"
fi
if [ "$found" != 0 ] || [ -z "$previous" ]; then
    # The order check above has just listed the remote's tags, so this is
    # a tree with no earlier release, which check-tag refuses by itself.
    ops_log "no release before #$pull (said above): its floor is not checked here"
else
    tree=$(mktemp -d) || ops_refuse "Cannot make a directory for #$pull's floor check"
    copied=0
    "${git[@]}" archive "$pull_head" tools/ci/release_record.py tools/release_tags.py \
        tools/stewardship-release-prerequisites.toml src/parishkit/schema_fingerprint.py docs |
        tar -x -C "$tree" || copied=$?
    floor="" checked=0
    if [ "$copied" = 0 ]; then
        ops_capture floor "$python" "$tree/tools/ci/release_record.py" floor \
            --tag "$tag" --previous "$previous" || checked=$?
    fi
    rm -rf "$tree"
    if [ "$copied" != 0 ]; then
        ops_refuse "Cannot copy the release record tool and its files from #$pull ($pull_head); not merging"
    fi
    if [ "$checked" != 0 ]; then
        printf '%s\n' "$floor" >&2
        ops_refuse "#$pull's release record would break the floor or manual prerequisite rules (named above), and release.yml would refuse it after its number was spent: fix main first; not merging"
    fi
    ops_log "#$pull installs over $floor or later (the floor; $previous is the release before it)"
fi

# Step 5 verifies the image with gh attestation verify; a gh too old for it
# or its flags would otherwise fail there, after the release, with a
# misleading "did not verify". Ask its help text now.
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

# Watch run $1 with ci-watch.sh (its lines on stderr, so stdout carries only
# the digest) for up to $2 minutes, ignoring the failed jobs whose ids $3
# lists. A watch that timed out ends this script with the same status.
watch() {
    # ${3-}: the release run's watch passes no ignore list, and set -u
    # (bash 4 and later) refuses an unset $3 in a substitution.
    local status=0 ignore=${3-}
    # A job this shell waits for, so a signal stops the watch at once; the
    # watch limits each of its own calls, and the watch as a whole.
    STEWARDSHIP_WATCH_MINUTES=$2 STEWARDSHIP_WATCH_IGNORE_JOBS=${ignore//$'\n'/ } ops_job "the watch of CI run $1" \
        "$here/ci-watch.sh" "$1" >&2 || status=$?
    if [ "$status" = "$OPS_TIMEOUT_STATUS" ]; then
        exit "$OPS_TIMEOUT_STATUS"
    fi
    return "$status"
}

# Set chosen, status, conclusion, head and docs from the deciding full run
# for the pull request's tree, as release.yml will choose it for the merge
# commit, which has the same tree (all empty when none qualifies). A failed
# lookup ends the script.
# The script limits each git and gh call itself (logging what, limit and
# elapsed on stderr; ops_lookup records each) and exits 3 when it gives up
# at one, recorded here too. Once a run is named, the script also reads it
# directly (#730) and re-reads a run listing that omits it, shows it in a
# stale state or lets another run decide, a bounded number of times,
# min(STEWARDSHIP_POLL_SECONDS, 10) seconds apart, scaled per retry. The
# listing decides, as for release.yml, and only when it agrees with the
# direct read: a persistent disagreement decides no run, so neither a stale
# listed success nor a run release.yml could not see is ever released on.
evidence() {
    local line found=0 start=$SECONDS given=()
    if [ -n "$run" ]; then
        given=(--run "$run" --retry-seconds "$((poll < 10 ? poll : 10))")
    fi
    ops_capture line ops_lookup "the release evidence lookup" "$python" \
        "$here/release_evidence.py" select --repo "$repo" --commit "$pull_head" \
        --checkout "$checkout" --remote "$remote" ${given[@]+"${given[@]}"} || found=$?
    if [ "$found" = "$OPS_TIMEOUT_STATUS" ]; then
        ops_timeout "a git or gh call in the release evidence lookup (named above)" "its own limit" "$start"
    fi
    if [ "$found" != 0 ]; then
        ops_refuse "Cannot look up the release evidence for #$pull"
    fi
    read -r chosen status conclusion head docs attempt <<<"$line" || true
}

# Merge first: no run is needed yet, but one that covers the release and did
# not pass would fail it. $1 says when.
require_no_failure() {
    evidence
    case ${status:-none} in
        none)
            ops_log "no full CI run covers #$pull yet: release.yml will start one on $tag" ;;
        unreadable)
            ops_refuse "$1, full CI run $chosen is newer than any that covers #$pull, but its commit $head cannot be fetched from $remote, so release.yml would refuse; restore the branch that holds it, or wait for a newer full run" ;;
        completed)
            if [ "$conclusion" != success ]; then
                ops_refuse "$1, full CI run $chosen covers #$pull and did not pass ($conclusion), so release.yml would refuse: fix main, or re-run that run's failed jobs if the failure was not the code's"
            fi
            ops_log "full CI run $chosen on $head already covers #$pull: release.yml will not run another" ;;
        *)
            ops_log "full CI run $chosen on $head covers #$pull and is $status: release.yml will wait for it" ;;
    esac
}

# The deciding run must be $run and must have passed; $1 says when.
require_evidence() {
    evidence
    if [ "${chosen:-}" != "$run" ]; then
        ops_refuse "$1, the full CI run release.yml will check for #$pull is '${chosen:-none}', not $run; re-run with it once it passes"
    fi
    if [ "$status/$conclusion" != completed/success ]; then
        ops_refuse "CI run $run is $status/$conclusion, not completed/success"
    fi
}

# 2. The CI run that covers the release, if there is one.
if [ "$test_first" != 1 ]; then
    require_no_failure "Before merging"
else
    evidence
    if [ -n "$run" ]; then
        if [ "${chosen:-}" = "$run" ] && [ "$status" = unreadable ]; then
            ops_refuse "The commit $head of CI run $run cannot be fetched from $remote, so release.yml could not verify it; keep (or restore) the branch that holds it, or start a new full run on main"
        fi
        if [ "${chosen:-}" != "$run" ]; then
            ops_refuse "CI run $run is not the full CI run that release.yml will check for #$pull on main ($main_head) (that is '${chosen:-none}'); see release_evidence.py"
        fi
    elif [ -n "${chosen:-}" ] && [ "$status" != unreadable ] &&
        { [ "$status" != completed ] || [ "$conclusion" = success ]; }; then
        run=$chosen
    else
        ops_refuse "No passing or pending full CI run covers #$pull on main ($main_head) (deciding run '${chosen:-none}', ${status:-no run}/${conclusion:-}). Start one with gh workflow run ci.yml --repo $repo --ref main -f jobs=all -f product=stewardship, merge nothing to main before this release, and once the run appears run this again with its id"
    fi
    ops_log "CI run $run on $head ($docs paths differ from what #$pull would release, none outside the docs-safe paths, the version files and those owned by another product)"

    # Watch it, then check that it still decides and that it passed. Another
    # product's own jobs (sync-tests) cannot fail Stewardship's evidence
    # (#2208); release_evidence.py names them, as it judges them.
    # Assigned first, so a failed call is refused rather than ignored.
    foreign=$("$python" "$here/release_evidence.py" foreign-jobs) ||
        ops_refuse "Cannot read the other products' job ids from release_evidence.py"
    if ! watch "$run" "$watch_minutes" "$foreign"; then
        ops_refuse "CI run $run did not pass; not merging"
    fi
    require_evidence "After the watch"
    # A pass after re-running failed jobs is still evidence; say so (#158).
    if [ "${attempt:-1}" -gt 1 ]; then
        ops_log "CI run $run passed on attempt $attempt, after its failed jobs were re-run"
    fi
fi

# 3. Confirm; then, immediately before merging, ask again everything that can
# have changed: the covering run, the pull request and main's head. The
# answer is waited for STEWARDSHIP_CONFIRM_MINUTES (PS-R-012): past that, the
# wait is recorded as a timeout and nothing is merged. bash's read takes a
# signal at once.
if [ "$yes" != 1 ]; then
    (printf 'Type %s to release it by merging pull request #%s: ' "$tag" "$pull" >&2) ||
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
if [ "$test_first" = 1 ]; then
    require_evidence "Just before merging"
else
    require_no_failure "Just before merging"
fi
require_ready "Just before merging"
ops_capture now ops_limited 120 "git ls-remote of main" "${git[@]}" ls-remote "$remote" refs/heads/main || {
    read_status=$?
    [ "$read_status" = "$OPS_TIMEOUT_STATUS" ] && exit "$OPS_TIMEOUT_STATUS"
    ops_refuse "Cannot read main's head from $remote before merging"
}
now=${now%%[[:space:]]*}
if [ "$now" != "$main_head" ]; then
    ops_refuse "main has moved since step 1 (it is now ${now:-unreadable}, not $main_head), so #$pull no longer describes it; rebuild it ($rebuild), wait for its checks, then run this again"
fi
merged=0
OPS_TIMEOUT_RETURNS=1 ops_gh pr merge "$pull" --repo "$repo" --merge --match-head-commit "$pull_head" >&2 ||
    merged=$?
if [ "$merged" != 0 ]; then
    if [ "$merged" = "$OPS_TIMEOUT_STATUS" ]; then
        ops_log "Whether #$pull merged is unknown: check it before running this again"
        exit "$OPS_TIMEOUT_STATUS"
    fi
    ops_refuse "GitHub did not merge #$pull (see gh's message above); nothing was released"
fi
commit=""
ops_capture commit ops_gh pr view "$pull" --repo "$repo" --json mergeCommit -q .mergeCommit.oid || true
if ! [[ $commit =~ ^[0-9a-f]{40}$ ]]; then
    ops_refuse "#$pull merged, but GitHub named no merge commit ('$commit'); watch the release.yml run for $tag"
fi
ops_log "merged #$pull as $commit; main may move on"
# main can still have moved in the moment between the last check and the
# merge. release.yml tests what was tagged, and adds that change to the
# release notes; say so rather than leave a surprise.
ops_limited 120 "git fetch of $commit" "${git[@]}" fetch -q --no-tags "$remote" "$commit"
if [ "$("${git[@]}" rev-parse "$commit^{tree}")" != "$("${git[@]}" rev-parse "$pull_head^{tree}")" ]; then
    ops_log "WARNING: main moved as #$pull merged, so $tag also ships what git log $main_head..$commit^1 lists, which its changelog misses; release.yml adds it to the release notes, or refuses a breaking change"
fi

# 4. The release run on Release Please's tag, and the digest it published.
# The ids of release.yml runs for a push of the tag on the merge commit;
# none can be older than the merge, which made the commit.
release_runs() {
    ops_gh run list --repo "$repo" --workflow release.yml --branch "$tag" \
        --commit "$commit" --event push --limit 20 --json databaseId -q '.[].databaseId'
}
release="" start=$SECONDS
while :; do
    # A listing that fails or passes its limit (recorded) is tried again.
    OPS_TIMEOUT_RETURNS=1 ops_capture release release_runs || release=""
    release=${release%%$'\n'*}
    [ -z "$release" ] || break
    if [ $((SECONDS - start)) -ge $((find_minutes * 60)) ]; then
        ops_timeout "the release.yml run for $tag to appear (has the Release Please workflow tagged $commit?)" "$find_minutes minutes" "$start"
    fi
    ops_sleep "$poll"
done
ops_log "release run $release"
if ! watch "$release" "$release_minutes"; then
    ops_refuse "Release run $release did not pass; its summary says whether $tag is published all the same, and how to recover (gh run view $release --repo $repo --web)"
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

# 5. The image's provenance: signed by this repository's release workflow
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
