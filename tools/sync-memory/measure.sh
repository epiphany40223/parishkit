#!/usr/bin/env bash
# measure.sh ENGINE IMAGE OUT LIMIT [SCENARIO...]: Sync's memory with the real
# portal, scheduler and supervisor, and made-up jobs (#2214 task 11.4).
#
#   ENGINE  docker or podman
#   IMAGE   a Sync image, by a name that the engine has already
#   OUT     a new directory for what is found
#   LIMIT   the container's memory, such as 340m, with no swap beside it; or
#           "none" on a small server, whose own memory is the limit then
#   SCENARIO  idle, one, two, three, greedy; all of them if none is named, but
#             without a limit "greedy" must be named, as it uses up the server's
#             memory on purpose
#
# It makes an installation of its own for each scenario, in volumes named
# pk-sync-measure-*, without a network, and removes it afterwards. It touches no
# other container, volume or file, and stops where Sync or ParishKit is installed,
# or where another measurement runs or has left something.
set -euo pipefail

[ $# -ge 4 ] || { sed -n '2,16p' "$0"; exit 2; }
engine=$1 image=$2 out=$3 limit=$4
shift 4
# For the engines 0, in any unit, is no limit.
[[ $limit =~ ^0+[a-zA-Z]*$ ]] && limit=none
if [ $# -eq 0 ]; then
    set -- idle one two three
    if [ "$limit" = none ]; then
        echo 'Without a limit "greedy" runs only if it is named.'
    else
        set -- "$@" greedy
    fi
fi
case $engine in docker | podman) ;; *) echo "ENGINE is docker or podman"; exit 2 ;; esac
for scenario; do
    case $scenario in
        idle | one | two | three | greedy) ;;
        *) echo "There is no scenario \"$scenario\"."; exit 2 ;;
    esac
done
kit=$(cd "$(dirname "$0")" && pwd)
name=pk-sync-measure
site=/usr/local/lib/python3.12/site-packages

# The installers' own places too, as root's containers aren't seen by others.
if [ -e /etc/parishkit-sync ] || [ -e /etc/parishkit ] ||
    "$engine" container inspect parishkit-sync >/dev/null 2>&1; then
    echo "Sync or ParishKit is installed here. Measure on a server without it."
    exit 1
fi
if "$engine" container inspect "$name" >/dev/null 2>&1 ||
    "$engine" volume inspect "$name-data" >/dev/null 2>&1 ||
    "$engine" volume inspect "$name-keys" >/dev/null 2>&1; then
    echo "Another measurement runs here, or was cut off. If none runs, remove what it left:"
    echo "  $engine rm -f -v $name; $engine volume rm $name-data $name-keys"
    exit 1
fi
# The image's own settings, for the made-up modules in its empty list.
base=$("$engine" run --rm --network none --entrypoint cat "$image" \
    "$site/parishkit/sync/settings/base.py")
grep -q '^SYNC_MODULES: list\[str\] = \[\]$' <<<"$base" ||
    { echo "The image has modules of its own: this kit doesn't fit it."; exit 1; }

# The last thing that can refuse, so that a refused call leaves nothing behind.
mkdir "$out" # a new one, or stop
out=$(cd "$out" && pwd)

clean() {
    "$engine" rm -f -v "$name" >/dev/null 2>&1 || true
    "$engine" volume rm pk-sync-measure-data >/dev/null 2>&1 || true
    "$engine" volume rm pk-sync-measure-keys >/dev/null 2>&1 || true
}
trap clean EXIT

cat >"$out/sync.yaml" <<'YAML'
allowed_hosts: [sync.example.org]
trusted_proxies: [127.0.0.1/32]
bind: 0.0.0.0:8000
YAML
printf '%s\n' "$base" >"$out/base.py"
cat >>"$out/base.py" <<'PYTHON'
SYNC_MODULES = [
    f"measure_module.{each}"
    for each in ("DOWNLOAD", "FIRST", "SECOND", "THIRD", "GREEDY")
]
PYTHON

mounts=(
    -v pk-sync-measure-data:/parishkit/sync
    -v pk-sync-measure-keys:/parishkit/credentials/sync-keys
    -v "$out/sync.yaml:/parishkit/config/sync.yaml:ro"
    -v "$out/base.py:$site/parishkit/sync/settings/base.py:ro"
    -v "$kit/measure_module.py:$site/measure_module.py:ro"
    -v "$kit:/kit:ro"
)
# As the unit that the installer writes (deploy/sync/host/parishkit-sync.container).
guards=(--network none --cap-drop ALL --security-opt no-new-privileges
    --read-only --tmpfs /tmp)
memory=()
[ "$limit" = none ] || memory=(--memory "$limit" --memory-swap "$limit")

once() { "$engine" run --rm "${guards[@]}" "${mounts[@]}" "$@"; }

{
    echo "Image: $image"
    "$engine" image inspect --format '{{.Id}} {{.Architecture}}' "$image"
    echo "Engine: $("$engine" --version); limit: $limit"
    once --entrypoint sh "$image" -c 'uname -rm; grep -E "MemTotal|SwapTotal" /proc/meminfo'
} >"$out/about"

for scenario; do
    echo "== $scenario"
    clean
    once "$image" create-key >/dev/null
    once "$image" migrate >/dev/null
    once "$image" collectstatic --noinput >/dev/null
    once --entrypoint python3 "$image" /kit/prepare.py "$scenario"

    "$engine" run -d --name "$name" "${guards[@]}" \
        ${memory[@]+"${memory[@]}"} "${mounts[@]}" "$image" >/dev/null
    "$engine" exec "$name" python3 /kit/pages.py 4
    jobs=1 seconds=300
    [ "$scenario" = idle ] && jobs=0 seconds=30
    "$engine" exec "$name" sh /kit/sample.sh "$seconds" "$jobs" >"$out/$scenario.samples" &
    sampler=$!
    "$engine" exec "$name" touch /parishkit/sync/measure-go
    wait "$sampler" || echo "The looking was cut off."
    # The portal must still be there, also after a job was killed.
    "$engine" exec "$name" python3 /kit/pages.py 1
    "$engine" stop -t 30 "$name" >/dev/null
    "$engine" logs "$name" >"$out/$scenario.log" 2>&1
    once --entrypoint python3 "$image" /kit/steps.py >"$out/$scenario.steps"
done
echo "Now: python3 $kit/report.py $out"
