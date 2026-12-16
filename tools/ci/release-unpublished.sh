#!/usr/bin/env bash
# Ask GitHub whether GITHUB_REF_NAME's release is still unpublished (#3241).
#
# A published release never changes (HT-R-007), and its version is never used
# again. So release.yml asks before it starts a test run, and again before it
# builds and pushes an image, which a re-run would otherwise put under the
# published version's image tag. Its recovery job asks before it says what to
# do, since deleting a published release is never the answer.
#
# Exit status: 0 not published; 3 published; 1 no answer after three tries.
# Only 0 lets a release go on. Needs GITHUB_REPOSITORY and a GH_TOKEN that may
# read contents.
set -euo pipefail

tag="${GITHUB_REF_NAME}"
for pause in 5 15 0; do
    status=0 began=${SECONDS}
    # GitHub finds only published releases by tag: a draft's is a 404.
    answer="$(timeout 60 gh api \
        "repos/${GITHUB_REPOSITORY}/releases/tags/${tag}" --jq .draft 2>&1)" || status=$?
    case "${status} ${answer}" in
        "0 false")
            echo "::error::${tag} is already published, and a published release never changes: delete nothing, and release any change under the next version."
            exit 3 ;;
        "0 true" | *"(HTTP 404)"*)
            echo "${tag} is not published."
            exit 0 ;;
    esac
    echo "Reading ${tag}'s release failed after $((SECONDS - began)) s (exit ${status}; 124 is the 60 s limit): ${answer}"
    sleep "${pause}"
done
echo "::error::Cannot tell whether ${tag} is published. Delete nothing until you know (gh release view ${tag} --json isDraft); if it is not, re-run this run's failed jobs."
exit 1
