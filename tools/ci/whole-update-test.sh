#!/bin/bash
# Run the whole-update test (#3830) in a container made for it alone.
#
#   tools/ci/whole-update-test.sh tests/stewardship/test_whole_update.py [BASE]
#
# The test runs the real updater as a server does: as root, by its real paths,
# with stand-ins written over /usr/bin/docker and others. So it needs a
# container that is thrown away (PS-R-018), and root in it, since the updater
# refuses anyone else. That root has no user namespace, which is PS-R-019's
# proposed exception; its terms are the options of `docker run` below. BASE is
# an image with the development requirements installed for its `python3`, by
# default the one that stewardship-compose-core builds; what a server has
# besides is added to it. That needs the network; the test itself has none,
# and no credential, and sees the checkout read-only, and the source of the
# newest release before it, which one test updates from (#3842;
# tools/ci/older_release.py finds it, or says that nothing of the run is newer
# than that release: then that test is left out). With no such release to be
# had, CI fails, and any other run leaves that test out and says so.
set -euo pipefail

test_file=${1:?usage: $0 TEST_FILE [BASE]}
base=${2:-parishkit-stewardship:development-tests}
# Seconds. In CI the tests took 110 without the update from an older release and
# the one that goes back (#3214), which should add about 30 and 25, and the two
# with a changed deployment YAML (#4181), about 35 together: on a faster machine
# all of them took 143, the first two 22 and 19. A run that hangs fails by
# the test's own limits, with its logs, at most some 80 seconds later than it
# would have ended: `limit` leaves one of them room for that. It is for what
# those miss: the test is interrupted, which prints where it was, and killed a
# grace later. All of it (450 with the build's own grace, and at most 80 for
# the older release) fits in the CI step's limit.
build_limit=120 limit=290 grace=30
older_test=test_an_update_from_an_older_release_ends_with_this_one
name=parishkit-whole-update-$(date -u +%Y%m%dT%H%M%SZ)-$$

timed_out() {
    # timed_out WHAT STATUS BEGAN LIMIT: say so when `timeout` ended WHAT, with
    # its limit and the time it took (PS-R-014).
    local elapsed=$((SECONDS - $3))
    if [ "$2" -eq 124 ] || { [ "$2" -eq 137 ] && [ "$elapsed" -ge "$4" ]; }; then
        echo "TIMEOUT: $1 stopped after ${elapsed}s (limit ${4}s)" >&2
    fi
}

cd "$(dirname "$0")/../.."
# This build's own image runs, by its ID: another run may move the tag, which
# only makes old images easy to find.
built=$(mktemp)
older=$(mktemp -d)
trap 'rm -rf "$built" "$older"' EXIT
# Before the build, since it is quick to fail.
why='' left_out=()
if ! python3 tools/ci/older_release.py "$older"; then
    if [ "${CI-}" = true ]; then
        echo "::error::The whole-update test has no older release to update from (above)."
        exit 1
    fi
    why="there is no older release to update from"
elif [ ! -d "$older/src" ]; then
    why="nothing it runs is newer than that release"
fi
if [ -n "$why" ]; then
    echo "LEFT OUT: $older_test: $why (above)."
    left_out=(--deselect "$test_file::$older_test")
fi
began=$SECONDS status=0
timeout --foreground --kill-after=10 "$build_limit" \
    docker build --build-arg BASE="$base" --tag parishkit-whole-update:test \
    --iidfile "$built" - <<'DOCKERFILE' || status=$?
ARG BASE
FROM ${BASE}
USER 0:0
RUN apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=20 update \
    && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=20 install -y \
        --no-install-recommends ca-certificates jq python3 tzdata util-linux \
    && touch /etc/parishkit-whole-update-test
DOCKERFILE
timed_out "building the test's image" "$status" "$began" "$build_limit"
[ "$status" -eq 0 ] || exit "$status"
image=$(<"$built")
[[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "The build gave no image ID." >&2; exit 1; }

# HUP, INT or TERM ends this very container, by its name (PS-R-010, PS-R-016);
# one that cannot be reached ends at its own limit.
interrupted=0
# shellcheck disable=SC2317,SC2329 # the traps call it
interrupt() {
    interrupted=$1
    timeout 20 docker kill --signal=TERM "$name" >/dev/null || true
}
trap 'interrupt 129' HUP
trap 'interrupt 130' INT
trap 'interrupt 143' TERM
began=$SECONDS
docker run --rm --init --name "$name" --network none --pids-limit 512 \
    --user 0:0 --env HOME=/root --tmpfs /run:mode=0755 \
    --cap-drop ALL --cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER \
    --security-opt no-new-privileges \
    --mount "type=bind,source=$PWD,target=/checkout,readonly" --workdir /checkout \
    --mount "type=bind,source=$older,target=/older-release,readonly" \
    --env PYTHONPATH=/checkout/src --env PYTHONDONTWRITEBYTECODE=1 \
    --env PARISHKIT_CONTAINER_TESTS=1 --env PARISHKIT_RUN_WHOLE_UPDATE_TEST=1 \
    --entrypoint timeout "$image" --signal=INT --kill-after="$grace" \
    "$limit" python3 -m pytest "$test_file" -p no:cacheprovider --require-no-skips \
    -v --durations=5 ${left_out[@]+"${left_out[@]}"} </dev/null &
client=$!
# In the background, so that a trap runs at once; a second wait, after one,
# is for the container's end.
wait "$client" || status=$?
[ "$interrupted" -eq 0 ] || { wait "$client" || true; exit "$interrupted"; }
timed_out "the whole-update test" "$status" "$began" "$limit"
exit "$status"
