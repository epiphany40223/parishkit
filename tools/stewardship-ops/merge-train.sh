#!/usr/bin/env bash
# Merge a release train's pull requests into main, in train order, and
# name the commit to release: the last pull request's own merge commit,
# whose tree the train's full CI run covers (#158, #2659). See
# docs/guides/stewardship-test-efficiency.md#release-trains.
#
# Usage: tools/stewardship-ops/merge-train.sh [-h] TRAIN PR:SHA [PR:SHA ...]
#
# TRAIN is the tested train head (a commit or a ref such as
# origin/train/2026-10-12a; fetch it first). Each PR:SHA names a pull
# request and the head commit the train merged, in the train's order. The
# pull requests must be branches of this repository; forks are not
# supported.
#
# main need not stand still. Other commits may land on it before, between
# and after the train's merges (a Sync merge, say). A commit that is not
# the train's is judged by the release evidence rule (release_evidence.py
# covers, for Stewardship): one that changes only docs-safe paths or
# another product's own is tolerated, since the train's run still covers
# the release with release.sh's re-check; one that changes Stewardship or
# shared paths stops the train, since then it would not.
#
# To resume a train that stopped partway (a failed merge, a timeout), fix
# the cause and run the script again with the same arguments: the pull
# requests already merged, a prefix of the list, are skipped.
#
# Steps, stopping at the first failure, before anything merges:
#   1. Check that the git remote is the GitHub repository, fetch main, and
#      require that each SHA is in TRAIN. Ask GitHub which pull requests
#      have merged (a resumed train): they must be the first ones listed,
#      each merge commit a merge of its tested SHA, in main's history, in
#      train order. If any remain, judge the commits on main's first-parent
#      history since TRAIN's base that are not train merges (FOREIGN-CHANGE
#      below).
#   2. Ask release_evidence.py which full CI run decides for TRAIN, by the
#      release rule in its strict --product all form (every product's
#      paths and jobs count, see the test-efficiency guide's release
#      evidence section); it must be completed and successful. A pass on a
#      later attempt (failed jobs re-run) is printed as RERUN for the train
#      record. Then refuse any unmerged pull request from a fork or whose
#      head branch is main: step 5 lists runs by branch name, so that
#      branch's runs would not be the pull request's own.
# Then, for each pull request in order that has not merged yet:
#   3. Fetch main and judge the commits that landed on it since the train's
#      last merge (or its base), as step 1 does: each stretch of main's
#      first-parent history between train merges must change only paths
#      the rule tolerates, or print FOREIGN-CHANGE and stop before this
#      pull request merges. Then require that its head is still SHA,
#      retarget it to main if it was stacked and mark it ready if it is a
#      draft.
#   4. Admin-merge it with a merge commit pinned to SHA
#      (--match-head-commit), retrying while GitHub recomputes
#      mergeability. Read its merge commit from the pull request itself
#      (never main's head, which may have moved on), fetch main, and
#      require that the merge commit is in main's history, merged SHA, and
#      follows the train's earlier merges.
#   5. Cancel that pull request's unfinished pull_request CI runs on SHA, if
#      any (usually the one that marking a draft ready started, #2451); the
#      train's run is its evidence. Dispatched runs (merge or release
#      evidence, the nightly run), pushes to main and tag runs are never
#      cancelled: ci.yml's main-tree-evidence job is main's check.
# Finally, compare the last pull request's merge commit with TRAIN under
# the same rule (release_evidence.py covers): print TREE-EQUAL when the
# trees are identical, TREE-COVERED when they differ only in paths the rule
# tolerates (release.sh re-checks those before tagging), then
# RELEASE-COMMIT and that commit's SHA, to pass to release.sh --commit.
# Otherwise print TREE-DIFFERS and exit 1: the train's run is not that
# commit's evidence, so do not tag it until a full run covering its tree
# has passed. It prints the commands that start one on a branch at the
# commit, and release.sh -h describes the routes. Commits that land on
# main after the last merge do not matter: they are not released.
#
# Exit status: 0 every pull request merged and the train's run covers the
# release commit; 1 a refusal, a failed merge, FOREIGN-CHANGE, TREE-DIFFERS
# or a comparison git could not make; 2 a usage error; 3 a gh or git call
# passed its limit (recorded as lib.sh's ops_timeout describes; check the
# pull requests before re-running, since a merge may have landed).
#
# Configuration (environment variables):
#   STEWARDSHIP_GH_REPO      repository (default epiphany40223/parishkit)
#   STEWARDSHIP_GIT_REMOTE   git remote for that repository (default origin)
#   STEWARDSHIP_PYTHON       Python 3.11 or newer (default python3)
#   STEWARDSHIP_MERGE_TRIES  merge attempts per pull request, and reads of
#                            its merge commit once it merged (default 6, 1
#                            to 100)
#   STEWARDSHIP_POLL_SECONDS pause between merge attempts, between merge
#                            commit reads, and between ready-run listings
#                            (default 20, 1 to 3600)
#   STEWARDSHIP_READY_RUN_TRIES listings while waiting for a ready run to
#                            cancel, a best-effort runner saving (default 3,
#                            1 to 100)

set -euo pipefail
here=$(CDPATH='' cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh disable=SC1091
. "$here/lib.sh"

usage() {
    echo "usage: $0 [-h] TRAIN PR:SHA [PR:SHA ...]" >&2
}

if [ "${1-}" = -h ] || [ "${1-}" = --help ]; then
    sed -n '2,/^$/{s/^# \{0,1\}//;p;}' "$0"
    exit 0
fi
if [ $# -lt 2 ] || [[ $1 == -* ]]; then
    usage
    exit 2
fi
train=$1
shift
for item in "$@"; do
    if ! [[ $item =~ ^[1-9][0-9]*:[0-9a-f]{7,40}$ ]]; then
        ops_refuse "Each pull request must be PR:SHA, such as 123:0123abc, not '$item'"
    fi
done
repo=${STEWARDSHIP_GH_REPO:-epiphany40223/parishkit}
remote=${STEWARDSHIP_GIT_REMOTE:-origin}
python=${STEWARDSHIP_PYTHON:-python3}
tries=${STEWARDSHIP_MERGE_TRIES:-6}
poll=${STEWARDSHIP_POLL_SECONDS:-20}
ready_tries=${STEWARDSHIP_READY_RUN_TRIES:-3}
ops_require_bounded STEWARDSHIP_MERGE_TRIES "$tries" 1 100
ops_require_bounded STEWARDSHIP_POLL_SECONDS "$poll" 1 3600
# Zero would skip step 5's listing, and its cancels, altogether.
ops_require_bounded STEWARDSHIP_READY_RUN_TRIES "$ready_tries" 1 100
ops_require_gh_seconds
checkout=$(CDPATH='' cd "$here/../.." && pwd)
git=(git -C "$checkout")

# Fetch main from the remote and print its head.
main_head() {
    ops_limited 120 "git fetch of main" "${git[@]}" fetch -q --no-tags "$remote" \
        "+refs/heads/main:refs/remotes/$remote/main"
    "${git[@]}" rev-parse "$remote/main"
}

# Print "STATE MERGE_COMMIT" for pull request $1, as GitHub reports it
# (MERGE_COMMIT is "-" until it has merged).
pr_merge() {
    ops_gh pr view "$1" --repo "$repo" --json state,mergeCommit \
        -q '"\(.state) \(.mergeCommit.oid // "-")"'
}

# Print the train merge commit $2 of the pull request at list index $1 as a
# full SHA, refusing unless it merged that pull request's tested head (its
# second parent) into main (its first parent) and main's history, as
# fetched last into $remote/main, holds it.
train_merge() {
    local pr=${prs[$1]} sha=${heads[$1]} commit=$2 full parents
    if ! full=$("${git[@]}" rev-parse -q --verify "$commit^{commit}") ||
        ! "${git[@]}" merge-base --is-ancestor "$full" "$remote/main"; then
        ops_refuse "#$pr's merge commit $commit is not in main's history"
    fi
    parents=$("${git[@]}" rev-parse "$full^@")
    if [ "$(printf '%s\n' "$parents" | sed -n 2p)" != "$sha" ] ||
        [ "$(printf '%s\n' "$parents" | wc -l)" -ne 2 ]; then
        ops_refuse "#$pr's merge commit $full is not a merge of its tested head $sha"
    fi
    printf '%s\n' "$full"
}

# The merge commits of the pull requests merged so far, in train order, and
# the stretches of main that judge_foreign has already found tolerable.
merges=() judged=" "

# Judge main's first-parent history from $1 back to TRAIN's base (the
# first commit TRAIN holds). The train's merges so far must all be on it, in
# train order. Every other commit on it is foreign: not the train's. The
# net change of each stretch of foreign commits (from the base or a train
# merge to the next train merge's first parent, or to $1) must be one the
# release evidence rule tolerates for Stewardship (release_evidence.py
# covers): docs-safe paths or another product's own. A stretch that
# changes Stewardship or shared paths prints FOREIGN-CHANGE and exits 1:
# the train's run would no longer cover the commit it would release.
# Stretches are judged by their net change, as the final tree check judges
# the release commit. With $2 "order-only", only the merges' order is
# checked.
judge_foreign() {
    local from=$1 mode=${2-} chain c j=0 start
    chain=$("${git[@]}" rev-list --first-parent --reverse "$from" "^$train_sha")
    if [ -n "$chain" ]; then
        # rev-list stopped at the base: the oldest listed commit's first
        # parent is the first one TRAIN holds.
        start=$("${git[@]}" rev-parse "${chain%%$'\n'*}^1")
    fi
    for c in $chain; do
        if [ "$j" -lt "${#merges[@]}" ] && [ "$c" = "${merges[$j]}" ]; then
            if [ "$mode" != order-only ]; then
                judge_stretch "$start" "$("${git[@]}" rev-parse "$c^1")"
            fi
            start=$c
            j=$((j + 1))
        fi
    done
    # Checked before the last stretch: with a merge missing, it would hold
    # train merges, not only foreign commits.
    if [ "$j" != "${#merges[@]}" ]; then
        ops_refuse "main's first-parent history at $from does not hold #${prs[$j]}'s merge commit ${merges[$j]} after the train's earlier merges, in train order"
    fi
    if [ -n "$chain" ] && [ "$mode" != order-only ]; then
        judge_stretch "$start" "$from"
    fi
}

# Judge the foreign commits from $1 to $2 on main (judge_foreign), once:
# nothing when they are the same commit or that stretch passed before.
# covers exits 1 only for a change the rule does not tolerate; any other
# failure (git could not compare them, say) is a refusal, not a verdict.
judge_stretch() {
    local status=0 began=$SECONDS
    if [ "$1" = "$2" ] || [[ $judged == *" $1..$2 "* ]]; then
        return 0
    fi
    ops_job "release_evidence.py covers" "$python" "$here/release_evidence.py" covers \
        --checkout "$checkout" --evidence "$1" --commit "$2" >/dev/null || status=$?
    if [ "$status" = "$OPS_TIMEOUT_STATUS" ]; then
        ops_timeout "a git call in release_evidence.py covers of main from $1 to $2 (named above)" "its own limit" "$began"
    fi
    if [ "$status" = 1 ]; then
        echo "FOREIGN-CHANGE: the commits on main from $1 to $2 are not this train's, and the release evidence rule does not tolerate what they change (named above: Stewardship or shared paths); the train's full CI run would not cover the commit it releases, so stop: rebuild the train on main and run its CI again"
        exit 1
    fi
    if [ "$status" != 0 ]; then
        ops_refuse "Could not compare the commits on main from $1 to $2 (named above, exit $status), so they cannot be judged; fix the cause and run the train again to resume"
    fi
    judged+="$1..$2 "
}

# Print "ID STATUS EVENT HEAD_SHA WORKFLOW_NAME" for each of branch $1's
# newest workflow runs, of any workflow.
branch_runs() {
    ops_gh run list --repo "$repo" --branch "$1" --limit 20 \
        --json databaseId,status,event,headSha,workflowName \
        -q '.[] | "\(.databaseId) \(.status) \(.event) \(.headSha) \(.workflowName)"'
}

# 1. The remote, main, the train and the pull requests' commits.
ops_require_github_remote "$checkout" "$remote" "$repo"
# Every gh, networked git and release_evidence.py call whose output is used
# is captured in this shell, not in $(...), so a signal stops it at once
# (lib.sh's ops_capture and ops_job).
main="" current="" base="" draft="" count=""
ops_capture main main_head
if ! train_sha=$("${git[@]}" rev-parse -q --verify "$train^{commit}"); then
    ops_refuse "TRAIN '$train' is not a commit in this checkout; fetch the train branch first"
fi
prs=() heads=()
for item in "$@"; do
    pr=${item%%:*} sha=${item#*:}
    if ! full=$("${git[@]}" rev-parse -q --verify "$sha^{commit}") ||
        ! "${git[@]}" merge-base --is-ancestor "$full" "$train_sha"; then
        ops_refuse "#$pr's head $sha is not in the train $train_sha"
    fi
    prs+=("$pr") heads+=("$full")
done

# The pull requests a stopped run merged, by GitHub's own record of each:
# the first ones listed, in order. main was fetched above, so each merge
# commit is checked against main's history as it is now.
for i in "${!prs[@]}"; do
    pr=${prs[$i]}
    # Captured first, so that a failed gh call stops the script.
    ops_capture fields pr_merge "$pr"
    read -r state commit <<<"$fields"
    if [ "$state" != MERGED ]; then
        continue
    fi
    if [ "${#merges[@]}" != "$i" ]; then
        ops_refuse "#$pr has merged, but #${prs[${#merges[@]}]} before it in the train has not; the train's order is broken, so finish it by hand"
    fi
    full=$(train_merge "$i" "$commit")
    merges+=("$full")
done
skip=${#merges[@]}
# With every pull request merged, nothing more lands: the merges need only
# be on main in train order, the final tree check below decides, and
# commits after the last merge do not matter. Otherwise judge what main
# gained beside the train, before anything else merges.
if [ "$skip" = "${#prs[@]}" ]; then
    judge_foreign "${merges[$((skip - 1))]}" order-only
else
    judge_foreign "$main"
fi

# 2. The train's full CI run must have passed, by the release gate's rule.
# --product all: landing a train on main needs every product's jobs green,
# with nothing forgiven for one product (#2208).
# Past a git or gh call's limit, release_evidence.py names the call on
# stderr; record it, as every timeout is.
began=$SECONDS line=""
ops_capture line ops_job "the release evidence lookup" "$python" "$here/release_evidence.py" \
    select --product all --repo "$repo" --commit "$train_sha" --checkout "$checkout" \
    --remote "$remote" || {
    status=$?
    if [ "$status" = "$OPS_TIMEOUT_STATUS" ]; then
        ops_timeout "a git or gh call in the release evidence lookup for the train $train_sha (named above)" "its own limit" "$began"
    fi
    ops_refuse "Cannot look up the full CI run for the train $train_sha"
}
read -r run status conclusion head _ attempt <<<"$line" || true
if [ "${status:-}/${conclusion:-}" != completed/success ]; then
    ops_refuse "The full CI run deciding for the train $train_sha is '${run:-none}' (${status:-no run}/${conclusion:-}), not a completed success"
fi
echo "evidence: full CI run $run on $head"
if [ "${attempt:-1}" -gt 1 ]; then
    echo "RERUN: full CI run $run passed on attempt $attempt, after its failed jobs were re-run"
fi

# Each unmerged pull request's head branch, read before anything merges:
# step 5 lists runs by branch name, so a fork's branch (which may share a
# name with any branch here) or a head named main would let it cancel runs
# that are not the pull request's own.
branches=()
for i in "${!prs[@]}"; do
    if [ "$i" -lt "$skip" ]; then
        branches+=("")
        continue
    fi
    pr=${prs[$i]}
    # Captured first, so that a failed gh call stops the script.
    ops_capture fields ops_gh pr view "$pr" --repo "$repo" --json headRefName,isCrossRepository \
        -q '"\(.headRefName) \(.isCrossRepository)"'
    read -r branch fork <<<"$fields"
    if [ "$fork" != false ]; then
        ops_refuse "#$pr comes from a fork; merge it by hand"
    fi
    if [ -z "$branch" ] || [ "$branch" = main ]; then
        ops_refuse "#$pr's head branch is '$branch'; merge it by hand"
    fi
    branches+=("$branch")
done

# 3-5. Merge each pull request in order, judging main before each.
for i in "${!prs[@]}"; do
    pr=${prs[$i]} sha=${heads[$i]}
    if [ "$i" -lt "$skip" ]; then
        echo "already merged #$pr"
        continue
    fi
    # What landed on main since the last check goes into this merge: judge
    # it first. A commit landing after this check is in the merge too; the
    # next pull request's check, or the final tree check, judges it.
    ops_capture main main_head
    judge_foreign "$main"
    ops_capture current ops_gh pr view "$pr" --repo "$repo" --json headRefOid -q .headRefOid
    if [ "$current" != "$sha" ]; then
        ops_refuse "#$pr's head is now $current, not the tested $sha; stopping before it merges"
    fi
    # Captured first, so that a failed gh call stops the script (set -e
    # ignores a failure inside a test's command substitution).
    ops_capture base ops_gh pr view "$pr" --repo "$repo" --json baseRefName -q .baseRefName
    if [ "$base" != main ]; then
        ops_gh pr edit "$pr" --repo "$repo" --base main >/dev/null
        ops_log "retargeted #$pr from $base to main"
    fi
    # Marking a draft ready starts a CI run (#2451); step 5 cancels it. The
    # runs already on the branch are noted first, so step 5 can tell the
    # ready run from the draft's own run on the same head.
    branch=${branches[$i]}
    ops_capture draft ops_gh pr view "$pr" --repo "$repo" --json isDraft -q .isDraft
    readied=0 earlier=""
    if [ "$draft" = true ]; then
        readied=1
        ops_capture earlier branch_runs "$branch"
        ops_gh pr ready "$pr" --repo "$repo" >/dev/null
    fi
    start=$SECONDS merged=0
    for try in $(seq 1 "$tries"); do
        if ops_gh pr merge "$pr" --repo "$repo" --admin --merge --match-head-commit "$sha" >/dev/null; then
            merged=1
            break
        fi
        if [ "$try" -lt "$tries" ]; then
            ops_sleep "$poll"
        fi
    done
    if [ "$merged" != 1 ]; then
        ops_log "gave up merging #$pr: limit $tries attempts, elapsed $((SECONDS - start)) s"
        ops_gh pr view "$pr" --repo "$repo" --json mergeable,mergeStateStatus >&2 || true
        ops_refuse "Could not merge #$pr"
    fi
    # The pull request's own merge commit, never main's head: anything may
    # have landed on main since. GitHub records it as the merge returns;
    # the bounded re-reads only ride out a lagging or failed read, since
    # the merge has landed and stopping here would hide that. A read past
    # its limit has recorded itself and ends the script.
    start=$SECONDS commit=-
    for try in $(seq 1 "$tries"); do
        read_status=0
        ops_capture fields pr_merge "$pr" || read_status=$?
        if [ "$read_status" = "$OPS_TIMEOUT_STATUS" ]; then
            exit "$OPS_TIMEOUT_STATUS"
        fi
        if [ "$read_status" != 0 ]; then
            ops_log "could not read #$pr's merge commit (read $try of $tries)"
            fields="UNREAD -"
        fi
        read -r state commit <<<"$fields"
        if [ "$state" = MERGED ] && [ "$commit" != - ]; then
            break
        fi
        commit=-
        if [ "$try" -lt "$tries" ]; then
            ops_sleep "$poll"
        fi
    done
    if [ "$commit" = - ]; then
        ops_log "gave up reading #$pr's merge commit: limit $tries reads, elapsed $((SECONDS - start)) s"
        ops_refuse "#$pr merged, but GitHub names no merge commit for it yet; run the train again to resume"
    fi
    ops_capture main main_head
    full=$(train_merge "$i" "$commit")
    merges+=("$full")
    echo "merged #$pr as $full"
    # The run that marking a draft ready started (#2451), and any draft
    # pull_request run still in progress, would hold runners for nothing
    # (#624). GitHub creates the ready run asynchronously, so after a ready
    # conversion keep listing (bounded by STEWARDSHIP_READY_RUN_TRIES) until a new
    # pull_request run of CI on SHA has appeared and been cancelled; a run
    # created after the last listing would otherwise run to completion on a
    # merged PR. Residual, cost-only race: a draft run on SHA that GitHub
    # created only after the snapshot looks like the ready run, which the API
    # cannot tell apart (both are pull_request runs on SHA).
    start=$SECONDS cancelled=" "
    for try in $(seq 1 "$ready_tries"); do
        # The pull request has merged, so a failed listing is logged and
        # listed again within the bound, never the end of the train (a
        # failed cancel is logged and not retried). A listing past its limit
        # is recorded and listed again too.
        listed=1
        if ! OPS_TIMEOUT_RETURNS=1 ops_capture listing branch_runs "$branch"; then
            ops_log "could not list #$pr's runs to cancel (listing $try of $ready_tries)"
            listing="" listed=0
        fi
        seen=0
        # Distinct names: step 2's evidence fields are script globals. The
        # listing comes on descriptor 3, so nothing in the loop can read it.
        while read -r -u 3 run_id run_status run_event run_head run_workflow; do
            # Only CI's pull_request runs on SHA are this pull request's
            # (CI is ci.yml's name; test_ops_scripts.py pins the two
            # together). A dispatched run on the branch may be merge or
            # release evidence, another workflow's run is not CI, and a fork
            # pull request on a same-named branch has another head.
            # An explicit if: shellcheck before 0.11 reports `A && B || C`
            # (SC2015), and the Linux dev image runs an older one.
            if ! { [ -n "$run_id" ] && [ "$run_workflow" = CI ] &&
                [ "$run_event" = pull_request ] && [ "$run_head" = "$sha" ]; }; then
                continue
            fi
            # The ready run is the one new since the ready conversion.
            if ! grep -q "^$run_id " <<<"$earlier"; then
                seen=1
            fi
            # Each run is cancelled once: a cancelled run may still be
            # winding down on the next listing.
            if [ "$run_status" != completed ] && [[ $cancelled != *" $run_id "* ]]; then
                cancelled+="$run_id "
                ops_gh run cancel "$run_id" --repo "$repo" >/dev/null </dev/null ||
                    ops_log "could not cancel run $run_id of #$pr"
            fi
        done 3<<<"$listing"
        if [ "$listed" = 1 ] && { [ "$readied" != 1 ] || [ "$seen" = 1 ]; }; then
            break
        fi
        if [ "$try" -lt "$ready_tries" ]; then
            ops_sleep "$poll"
        elif [ "$readied" = 1 ]; then
            ops_log "gave up waiting for #$pr's ready run to cancel: limit $ready_tries listings, elapsed $((SECONDS - start)) s"
        else
            ops_log "gave up listing #$pr's runs to cancel: limit $ready_tries listings, elapsed $((SECONDS - start)) s"
        fi
    done
done

# The release commit is the last pull request's merge commit. The train's
# run is its evidence when their trees differ only in what the rule
# tolerates (release.sh re-checks those paths before tagging); commits on
# main after it are not released, so they do not matter.
last=${merges[$((${#merges[@]} - 1))]} last_pr=${prs[$((${#prs[@]} - 1))]}
status=0 began=$SECONDS
ops_capture count ops_job "release_evidence.py covers" "$python" "$here/release_evidence.py" \
    covers --checkout "$checkout" --evidence "$train_sha" --commit "$last" || status=$?
if [ "$status" = "$OPS_TIMEOUT_STATUS" ]; then
    ops_timeout "a git call in release_evidence.py covers of #$last_pr's merge commit $last (named above)" "its own limit" "$began"
fi
# A full run on main's head covers $last only while main differs from it in
# tolerated paths alone, so name the route that always works: a full run on
# a branch at $last itself (release.sh -h has both).
if [ "$status" = 1 ]; then
    echo "TREE-DIFFERS: #$last_pr's merge commit $last differs from the train $train_sha beyond what the release evidence rule tolerates (named above), so the train's run is not its evidence: do not tag it until a full run covering its tree has passed. Start one on a branch at it: git push $remote $last:refs/heads/release-evidence/VERSION, then gh workflow run ci.yml --repo $repo --ref release-evidence/VERSION -f jobs=all; once that run passes, run release.sh --commit $last VERSION RUN_ID from a worktree at $last (see release.sh -h)"
    exit 1
fi
if [ "$status" != 0 ]; then
    ops_refuse "Could not compare #$last_pr's merge commit $last with the train $train_sha (named above, exit $status); fix the cause and run the train again to resume"
fi
if [ "$count" = 0 ]; then
    echo "TREE-EQUAL: #$last_pr's merge commit $last has the train's tree"
else
    echo "TREE-COVERED: #$last_pr's merge commit $last differs from the train $train_sha in $count paths, all docs-safe or another product's own; release.sh re-checks them before it tags"
fi
echo "RELEASE-COMMIT $last"
