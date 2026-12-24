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
# and no credential, and sees the checkout read-only.
set -euo pipefail

test_file=${1:?usage: $0 TEST_FILE [BASE]}
base=${2:-parishkit-stewardship:development-tests}
# Seconds. A run that hangs fails by the test's own limits, with its logs: about
# 100 seconds after the start for the last hand-over, on a developer's machine,
# so `limit` leaves a slower runner room for that. It is for what those miss:
# the test is interrupted, which prints where it was, and killed a grace later.
# All of it (340 with the build's own grace) fits in the CI step's limit.
build_limit=120 limit=180 grace=30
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
trap 'rm -f "$built"' EXIT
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
    --env PYTHONPATH=/checkout/src --env PYTHONDONTWRITEBYTECODE=1 \
    --env PARISHKIT_CONTAINER_TESTS=1 --env PARISHKIT_RUN_WHOLE_UPDATE_TEST=1 \
    --entrypoint timeout "$image" --signal=INT --kill-after="$grace" \
    "$limit" python3 -m pytest "$test_file" -p no:cacheprovider --require-no-skips \
    -v --durations=5 </dev/null &
client=$!
# In the background, so that a trap runs at once; a second wait, after one,
# is for the container's end.
wait "$client" || status=$?
[ "$interrupted" -eq 0 ] || { wait "$client" || true; exit "$interrupted"; }
timed_out "the whole-update test" "$status" "$began" "$limit"
exit "$status"
