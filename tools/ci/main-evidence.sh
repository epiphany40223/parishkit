#!/usr/bin/env bash
# Report, or supply, the full CI run that covers main's head (#158, #2787).
#
# Usage:
#   tools/ci/main-evidence.sh report COMMIT
#   tools/ci/main-evidence.sh nightly
#
# For each product (Stewardship, then Sync) release_evidence.py select, the
# release gate's own rule (#662, per product since #2208), names the full
# CI run that decides for the commit: one on an identical tree, or on one
# differing only in docs-safe paths or the other product's own.
#
# report is ci.yml's main-tree-evidence job, on every push to main. It
# passes when every product's deciding run passed or is still pending (its
# own result is the signal), fails when a deciding run did not pass or a
# lookup failed, and only notes a product no run covers yet: it never
# dispatches (#2787). The nightly run below supplies that evidence, once a
# night instead of once per merge.
#
# nightly is nightly-evidence.yml, on its schedule or a manual dispatch. It
# reads main's head itself and dispatches one full run on main of only the
# products no run covers: "CI (sync: all)" or "CI (stewardship: all)" for
# one, "CI (jobs: all)" (every product's jobs) for both. A covered product
# (passed or pending) gets no new run, because release evidence counts only
# the newest qualifying full run: a "CI (jobs: all)" run dispatched for
# Sync would also become Stewardship's deciding run for every tree that
# differs from main's only in Sync's paths (such as a release commit main
# has passed by Sync merges), so its failure, cancellation or mere pending
# state would withdraw or delay Stewardship's passing evidence mid-release.
# A product whose deciding run did not pass (or whose lookup failed) gets no
# run either: a fresh run of the same tree could turn a real failure green
# on a retry, so a human decides (fix main, whose new tree has no deciding
# run, or dispatch by hand); the check then fails, after dispatching for the
# other products. A dispatch tests whatever main's head is when it runs, so
# main's head is read again just before it; when main moved during the
# check, the new head is checked instead, up to NIGHTLY_ATTEMPTS times.
# After a dispatch it waits until the new run is listed (up to
# NIGHTLY_APPEAR_POLLS polls), so a check queued behind it in the workflow's
# concurrency group sees that run instead of dispatching a second one.
#
# Needs GITHUB_REPOSITORY and GH_TOKEN (nightly also an "origin" remote and
# actions: write); a checkout with main's history, as release_evidence.py
# diffs candidate commits against the commit.
set -euo pipefail

# test_release_evidence.py pins this list to release_evidence.py's PRODUCTS.
products="stewardship sync"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
evidence="${here}/../stewardship-ops/release_evidence.py"

# decide P returns 0 when a run covers P's tree at $commit (passed, or
# pending: its own result is the signal), 1 when the deciding run did not
# pass for P (or the lookup failed), and 2 when no run covers it.
decide() {
    local product="$1" selection run status conclusion head docs run_attempt
    # Assigned first: decide runs where set -e does not stop a failure.
    selection="$(python3 "${evidence}" select \
        --product "${product}" --repo "${GITHUB_REPOSITORY}" --commit "${commit}")" || {
        echo "::error::Cannot look up the ${product} full CI run for main's tree; re-run this job."
        return 1
    }
    read -r run status conclusion head docs run_attempt <<<"${selection:-}" || true
    case "${status:-}" in
        completed)
            if test "${conclusion}" = success; then
                echo "${product}: full CI run ${run} passed on ${head}, which has main's tree (${docs} paths differ, none outside the docs-safe paths and those owned by another product)."
                if test "${run_attempt:-1}" -gt 1; then
                    echo "::warning::Full CI run ${run} passed on attempt ${run_attempt}: failed jobs were re-run before it passed."
                fi
                return 0
            fi
            echo "::error::The newest ${product} full CI run of main's tree, run ${run} on ${head}, did not pass (${conclusion}). Fix main, or re-run that run or dispatch a full run on main (gh workflow run ci.yml --ref main -f jobs=all -f product=${product}) if the failure was not real."
            return 1
            ;;
        "" | unreadable)
            if test "${status:-}" = unreadable; then
                echo "Full CI run ${run} is newer than any qualifying ${product} run, but its commit ${head} cannot be fetched."
            fi
            return 2
            ;;
        *)
            echo "::notice::${product}: full CI run ${run} on ${head}, which covers main's tree, is ${status}; its own result is this commit's evidence."
            return 0
            ;;
    esac
}

# Set failed (0 or 1) and missing (the products no run covers) for $commit.
check() {
    local product result
    failed=0 missing=""
    for product in ${products}; do
        result=0
        decide "${product}" || result=$?
        case "${result}" in
            1) failed=1 ;;
            2) missing="${missing:+${missing} }${product}" ;;
        esac
    done
}

# Set current to main's head as origin reports it now, or fail naming why
# (on stdout, where Actions reads annotations).
origin_main() {
    local heads
    # Assigned first, so a failed ls-remote fails instead of reading as a
    # head that moved.
    heads="$(git ls-remote origin refs/heads/main)" || {
        echo "::error::Cannot read main's head from origin; re-run this job."
        return 1
    }
    current="$(printf '%s\n' "${heads}" | cut -f1)"
    if test -z "${current}"; then
        echo "::error::origin reports no main branch; re-run this job."
        return 1
    fi
}

# The dispatch product input that covers the missing products in $1: the
# one product, or "all" for more than one.
dispatch_product() {
    case "$1" in
        *" "*) echo all ;;
        *) echo "$1" ;;
    esac
}

# ci.yml's main-tree-evidence: report each product's evidence, never dispatch.
report() {
    commit="$1"
    check
    if test "${failed}" = 1; then
        if test -n "${missing}"; then
            echo "No full CI run covers main's tree for ${missing} either."
        fi
        exit 1
    fi
    if test -n "${missing}"; then
        echo "::notice::No full CI run covers main's tree at ${commit} for ${missing} yet. The nightly evidence run (nightly-evidence.yml) dispatches one on main's head; to have one now, run: gh workflow run ci.yml --ref main -f jobs=all -f product=$(dispatch_product "${missing}")"
    fi
    exit 0
}

# Dispatch one full run on main of the missing products in $1, then wait
# until it is listed. Keeps the caller's failed.
dispatch() {
    local wanted="$1" product title was_failed="${failed}" poll
    product="$(dispatch_product "${wanted}")"
    if test "${product}" = all; then title="CI (jobs: all)"; else title="CI (${product}: all)"; fi
    gh workflow run ci.yml --repo "${GITHUB_REPOSITORY}" --ref main -f jobs=all -f product="${product}" || {
        echo "::error::Cannot dispatch the nightly full CI run (${title}) on main; re-run this workflow."
        exit 1
    }
    echo "::notice::No full CI run covered main's tree at ${commit} for ${wanted}, so the nightly full CI run (${title}) was dispatched on main; its result is this commit's evidence. Never cancel it: a cancelled newest run withdraws the commit's evidence."
    for ((poll = 1; poll <= ${NIGHTLY_APPEAR_POLLS:-6}; poll++)); do
        sleep "${NIGHTLY_APPEAR_SECONDS:-10}"
        check >/dev/null
        if test -z "${missing}"; then
            failed="${was_failed}"
            return 0
        fi
    done
    echo "::warning::The dispatched run is not listed yet; a check started before it is could dispatch a second one."
    failed="${was_failed}"
}

# nightly-evidence.yml: dispatch one full run of main's uncovered products.
nightly() {
    local attempt
    for ((attempt = 1; attempt <= ${NIGHTLY_ATTEMPTS:-3}; attempt++)); do
        origin_main || exit 1
        commit="${current}"
        # release_evidence.py diffs candidates against this commit, so the
        # checkout must hold it even when main moved after the checkout.
        git fetch --quiet --no-tags origin "+refs/heads/main:refs/remotes/origin/main" || {
            echo "::error::Cannot fetch main from origin; re-run this job."
            exit 1
        }
        check
        if test -z "${missing}"; then
            if test "${failed}" = 1; then
                echo "::error::A deciding full CI run of main's tree at ${commit} did not pass, so no nightly run was dispatched for it: fix main, or dispatch one by hand if the failure was not real."
                exit 1
            fi
            echo "Every product's evidence covers main's head ${commit}; no nightly run is needed."
            exit 0
        fi
        # A dispatch tests main's head when it runs, not ${commit}.
        origin_main || exit 1
        if test "${current}" = "${commit}"; then
            dispatch "${missing}"
            if test "${failed}" = 1; then
                echo "::error::Another product's deciding full CI run of main's tree at ${commit} did not pass, and no nightly run was dispatched for it: fix main, or dispatch one by hand if the failure was not real."
            fi
            exit "${failed}"
        fi
        echo "main moved from ${commit} to ${current} during the check; checking the new head."
    done
    echo "::error::main kept moving; no nightly run was dispatched. Re-run this workflow."
    exit 1
}

case "${1:-}" in
    report)
        test "$#" -eq 2 || { echo "usage: $0 report COMMIT" >&2; exit 2; }
        report "$2"
        ;;
    nightly)
        test "$#" -eq 1 || { echo "usage: $0 nightly" >&2; exit 2; }
        nightly
        ;;
    *)
        echo "usage: $0 report COMMIT | $0 nightly" >&2
        exit 2
        ;;
esac
