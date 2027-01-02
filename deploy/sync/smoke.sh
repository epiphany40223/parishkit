#!/usr/bin/env bash
# Smoke-test a built ParishKit Sync image by digest, alone and behind the
# Caddy image it names (#2209; deployment spec, Release and image, HTTPS).
#
#   deploy/sync/smoke.sh IMAGE EXPECTED_VERSION
#
# IMAGE is a digest reference (name@sha256:...) or a local image ID
# (sha256:...), never a tag, so what is tested is exactly what was built.
# EXPECTED_VERSION is the X.Y.Z that `parishkit-sync --version` must print.
#
# The container runtime is $SYNC_IMAGE_RUNTIME, else podman (the VMs'
# runtime, used in CI), else docker. The Caddy image is the digest the Sync
# image's io.parishkit.sync.caddy-image label names; it must also equal
# deploy/sync/caddy-image. Everything the test creates is named after this
# process and removed on exit, pass or fail. Every wait is bounded, and a
# wait that runs out says what it waited for, its limit and the time spent.
set -euo pipefail
# The script's own stderr, kept as fd 3, so a failure or timeout is always
# reported there, even from a call whose stderr is redirected into a file
# (the log read below), which cleanup then deletes.
exec 3>&2

usage() {
    echo "usage: $0 IMAGE EXPECTED_VERSION" >&2
    exit 2
}
[ $# -eq 2 ] || usage
IMAGE=$1
EXPECTED_VERSION=$2
case "$IMAGE" in
*@sha256:* | sha256:*) ;;
*)
    echo "smoke: $IMAGE is not a digest reference or image ID" >&2
    exit 2
    ;;
esac

HERE=$(cd "$(dirname "$0")" && pwd)
RT=${SYNC_IMAGE_RUNTIME:-}
if [ -z "$RT" ]; then
    if command -v podman >/dev/null; then RT=podman; else RT=docker; fi
fi
# Bounds, in seconds; CI and slow machines may raise them. Every runtime
# call has one: STEP_LIMIT for a container run or pull, CALL_LIMIT for a
# quick call (inspect, create, port, cleanup), HEALTH_LIMIT for the whole
# wait for /health. A command that ignores the timeout's TERM is killed
# KILL_GRACE seconds later, so no call can outlive its limit for long.
HEALTH_LIMIT=${SYNC_SMOKE_HEALTH_LIMIT:-90}
STEP_LIMIT=${SYNC_SMOKE_STEP_LIMIT:-120}
CALL_LIMIT=30
KILL_GRACE=10
CURL_LIMIT=10

HOST=sync.smoke.test
TAG=pk-sync-smoke-$$
NET=$TAG-net
WORK=$(mktemp -d)
# Every container this run starts, so cleanup removes each one, even a
# one-off left running by an interrupted client.
CONTAINERS=("$TAG-version" "$TAG-create-key" "$TAG-migrate" "$TAG-collectstatic"
    "$TAG-sync" "$TAG-caddy" "$TAG-host-event" "$TAG-bootstrap"
    "$TAG-first-key" "$TAG-first-key-host" "$TAG-backup" "$TAG-restore"
    "$TAG-restore-check" "$TAG-maintenance" "$TAG-schema"
    "$TAG-check-database")
# A shell command as the root of a container (the runtime may itself run without
# root), on the directory in which the first key and the backup are made.
AS_ROOT=(run --rm --name "$TAG-first-key-host" --network none --user 0:0
    --entrypoint sh -v "$WORK/first:/first" "$IMAGE" -c)
# Every volume it creates (named $TAG-<name>).
VOLUMES=(data static keys caddy-data caddy-config)

log() { echo "smoke: $*"; }
fail() {
    echo "smoke: FAIL: $*" >&3
    exit 1
}

# Whether a status from `timeout LIMIT` that started at START means the
# limit ran out: 124, or 137 (killed after the grace) once the limit has
# passed. A container that dies of SIGKILL early (say the OOM killer) also
# exits 137, and that is not a timeout.
timed_out() {
    local status=$1 limit=$2 start=$3
    [ "$status" -eq 124 ] ||
        { [ "$status" -eq 137 ] && [ $((SECONDS - start)) -ge "${limit%.*}" ]; }
}

# Run a command under a time limit: limited WHAT LIMIT COMMAND...
# A timeout (or the kill after it) fails the run, saying what timed out,
# the limit and the time spent; any other failure says its exit status.
limited() {
    local what=$1 limit=$2 start=$SECONDS status=0
    shift 2
    timeout --kill-after="$KILL_GRACE" "$limit" "$@" || status=$?
    [ $status -eq 0 ] && return 0
    if timed_out $status "$limit" $start; then
        fail "$what timed out (limit ${limit}s, elapsed $((SECONDS - start))s)"
    fi
    fail "$what exited with status $status"
}

# A unit's own value for KEY (HealthCmd, HealthTimeout, ...), read from its
# quadlet in host/; fails the run if the unit has none.
unit_value() {
    local value
    value=$(sed -n "s/^$2=//p" "$HERE/host/$1")
    [ -n "$value" ] || fail "$1 has no $2"
    echo "$value"
}

# Caddy's health check must see a hung Caddy, not only a listening socket:
# the kernel still accepts connections for a stopped process. Stop Caddy
# from outside (its PID 1 ignores a SIGSTOP from inside), run the check,
# resume Caddy, and require the check's own failure (status 1, grep
# finding no HTTP answer, with nothing on stderr): any other status means
# the runtime could not run it (Podman's own errors are 125-127), or it
# timed out, and proves nothing. Docker reports its own errors with status
# 1, but on stderr, where the check itself (grep -q, nc) prints nothing.
# Podman's non-fatal warnings there are ignored, in both its forms: WARN[...]
# on a terminal, time="..." level=warning msg="..." otherwise.
caddy_check_fails_when_stopped() {
    local check limit status=0
    check=$(unit_value parishkit-sync-caddy.container HealthCmd)
    limit=$(unit_value parishkit-sync-caddy.container HealthTimeout)
    limit=${limit%s}
    limited "stopping Caddy" "$CALL_LIMIT" "$RT" kill --signal STOP "$TAG-caddy" >/dev/null
    quietly "Caddy's health check against a stopped Caddy" "$limit" \
        sh -c '"$@" 2>"$0"' "$WORK/stopped-caddy.err" \
        "$RT" exec "$TAG-caddy" sh -c "$check" || status=$?
    limited "resuming Caddy" "$CALL_LIMIT" "$RT" kill --signal CONT "$TAG-caddy" >/dev/null
    [ $status -ne 0 ] || fail "Caddy's health check passed with Caddy stopped"
    [ $status -eq 1 ] ||
        fail "Caddy's health check against a stopped Caddy exited with status $status, not the check's own failure (1)"
    ! grep -qv -e '^WARN\[' -e '^time="[^"]*" level=warning ' "$WORK/stopped-caddy.err" ||
        fail "Caddy's health check against a stopped Caddy did not run: $(cat "$WORK/stopped-caddy.err")"
}

# A best-effort call: quietly [--show] WHAT LIMIT COMMAND... runs it
# bounded, never fails the run and returns the command's status; a timeout
# is still reported on stderr with what, the limit and the time spent. The
# command's output is discarded, or sent to stderr with --show.
quietly() {
    local out=/dev/null
    if [ "$1" = --show ]; then
        out=/dev/stderr
        shift
    fi
    local what=$1 limit=$2 start=$SECONDS status=0
    shift 2
    timeout --kill-after="$KILL_GRACE" "$limit" "$@" >"$out" 2>&1 || status=$?
    if [ $status -ne 0 ] && timed_out $status "$limit" $start; then
        echo "smoke: $what timed out (limit ${limit}s, elapsed $((SECONDS - start))s)" >&3
    fi
    return $status
}

# Remove everything this run created. On failure, show the end of the
# servers' logs first (they hold no secrets: the setup token is never
# logged, and the keys never leave the keyring volume).
cleanup() {
    local status=$?
    if [ $status -ne 0 ]; then
        for name in "$TAG-sync" "$TAG-caddy"; do
            quietly "inspecting $name" "$CALL_LIMIT" \
                "$RT" container inspect "$name" || continue
            echo "---- last log lines of $name" >&2
            quietly --show "reading $name's log" "$CALL_LIMIT" \
                "$RT" logs --tail 40 "$name" || true
        done
    fi
    # One call per object: Podman 4.9 refuses a whole rm when any name in
    # it is missing (the one-off containers are gone already, --rm) and
    # then removes none of them, which left the servers, and the network
    # and volumes they hold, running.
    local name
    for name in "${CONTAINERS[@]}"; do
        quietly "removing container $name" "$CALL_LIMIT" "$RT" rm -fv "$name" || true
    done
    quietly "removing the network" "$CALL_LIMIT" "$RT" network rm "$NET" || true
    for name in "${VOLUMES[@]}"; do
        quietly "removing volume $TAG-$name" "$CALL_LIMIT" "$RT" volume rm "$TAG-$name" || true
    done
    # Both belong to the image's user, so this process cannot empty them.
    if [ -e "$WORK/first/new" ] || [ -e "$WORK/first/backup" ]; then
        quietly "removing the first key and the backup" "$CALL_LIMIT" \
            "$RT" "${AS_ROOT[@]}" 'rm -rf /first/new /first/backup' || true
    fi
    rm -rf "$WORK"
    exit $status
}
trap cleanup EXIT

# Hardened flags for every Sync container, which the installer's quadlet
# (#2225) must match: no capabilities, no privilege gain, a read-only root
# filesystem. SQLite and gunicorn need a writable /tmp (SQLite's temporary
# files, gunicorn's worker heartbeat), so it is a private tmpfs.
HARDENED=(--cap-drop ALL --security-opt no-new-privileges --read-only --tmpfs /tmp)
# Caddy's, which its quadlet matches too: the same, but it may bind ports
# 80 and 443. It writes only its /data and /config volumes.
CADDY_HARDENED=(--cap-drop ALL --cap-add NET_BIND_SERVICE
    --security-opt no-new-privileges --read-only --tmpfs /tmp)

# 1. Alone: no network, nothing writable. The image must start and report
# exactly the version being released.
log "runtime: $RT; image: $IMAGE"
got=$(limited "--version" "$STEP_LIMIT" "$RT" run --rm --name "$TAG-version" \
    --network none "${HARDENED[@]}" "$IMAGE" --version)
[ "$got" = "parishkit-sync $EXPECTED_VERSION" ] ||
    fail "--version printed '$got', expected 'parishkit-sync $EXPECTED_VERSION'"
log "ok: --version is $EXPECTED_VERSION"

# 2. The image pair: the Caddy digest the image names, which must be the
# repository's pin.
CADDY=$(limited "reading the image's labels" "$CALL_LIMIT" "$RT" image inspect \
    --format '{{ index .Config.Labels "io.parishkit.sync.caddy-image" }}' "$IMAGE")
PINNED=$(tr -d '[:space:]' <"$HERE/caddy-image")
case "$CADDY" in
*@sha256:*) ;;
*) fail "the image's Caddy label is not a digest reference: '$CADDY'" ;;
esac
[ "$CADDY" = "$PINNED" ] ||
    fail "the image names Caddy $CADDY, but deploy/sync/caddy-image pins $PINNED"
log "ok: paired Caddy image is $CADDY"
limited "pulling $CADDY" "$STEP_LIMIT" "$RT" pull --quiet "$CADDY" >/dev/null

# 3. Sync behind Caddy on a private network, as the installer runs it. The
# runtime picks the network's subnet (so runs never collide), which Sync
# then trusts for forwarded headers.
limited "creating the network" "$CALL_LIMIT" "$RT" network create "$NET" >/dev/null
case "$(basename "$RT")" in
podman) subnets='{{ range .Subnets }}{{ .Subnet }} {{ end }}' ;;
*) subnets='{{ range .IPAM.Config }}{{ .Subnet }} {{ end }}' ;;
esac
# The || true and the check on the next line already cover a grep that ends
# early (SIGPIPE to the writer), so SC2337 does not apply here.
# shellcheck disable=SC2337
SUBNET=$(limited "reading the network's subnet" "$CALL_LIMIT" \
    "$RT" network inspect --format "$subnets" "$NET" | tr ' ' '\n' | grep -m1 '\.' || true)
[ -n "$SUBNET" ] || fail "the network $NET has no IPv4 subnet"
cat >"$WORK/sync.yaml" <<EOF
allowed_hosts: [$HOST]
trusted_proxies: [$SUBNET]
EOF
chmod 0644 "$WORK/sync.yaml"
for volume in "${VOLUMES[@]}"; do
    limited "creating volume $volume" "$CALL_LIMIT" \
        "$RT" volume create "$TAG-$volume" >/dev/null
done
SYNC_MOUNTS=(
    -v "$TAG-data:/parishkit/sync"
    -v "$TAG-static:/parishkit/sync/static"
    -v "$WORK/sync.yaml:/parishkit/config/sync.yaml:ro"
)
# What the installer and the updater ask the image: asked CALL [FIELD=VALUE]...
# sets WORDS to the words that their own tables of calls have for it, so the two
# never differ: parishkit.sync.host.calls, and for the first key, which only the
# installer makes, install_config (both use the standard library alone).
WORDS=()
asked() {
    PYTHONPATH="$HERE/../../src" PYTHONDONTWRITEBYTECODE=1 python3 -c '
import sys
from parishkit.sync.host import calls, install_config
fields = dict(pair.split("=", 1) for pair in sys.argv[2:])
table = {**calls.CALLS, **install_config.CALLS}
print(*calls.inside(sys.argv[1], table=table, **fields), sep="\n")' "$@" >"$WORK/words" ||
        fail "the hooks' table of calls does not give '$*'"
    mapfile -t WORDS <"$WORK/words"
}
# One named, hardened, offline run of a parishkit-sync command: as the table
# has it, but create-key, which the host command runs.
one_off() {
    local command=$1 mounts=("${SYNC_MOUNTS[@]}")
    shift
    WORDS=("$command")
    [ "$command" = create-key ] || asked "${command/-/ }"
    # What only looks can only read, in the table too.
    [ "$command" != restore-check ] || mounts=("${mounts[@]/%":/parishkit/sync"/:/parishkit/sync:ro}")
    limited "$command" "$STEP_LIMIT" "$RT" run --rm --name "$TAG-$command" \
        --network none "${HARDENED[@]}" "${mounts[@]}" "$@" "$IMAGE" "${WORDS[@]}"
}
# The event of an update called $1 is recorded; whether that is new is $2.
event() {
    local got
    echo '{"format": 1, "event": "update.done", "id": "'"$1"'", "time": "2027-01-01T00:00:00Z", "to": "smoke"}' \
        >"$WORK/event.json"
    got=$(one_off host-event --interactive <"$WORK/event.json")
    case "$got" in
    *"\"recorded\": $2,"*) ;;
    *) fail "host-event answered '$got', expected recorded to be $2" ;;
    esac
}
one_off create-key -v "$TAG-keys:/parishkit/credentials/sync-keys" >/dev/null
one_off migrate >/dev/null
one_off collectstatic >/dev/null
# As each update does: on a migrated database and a directory that is full.
one_off migrate >/dev/null
one_off collectstatic >/dev/null
# How the host's tools check a change to sync.yaml: the image says what it reads.
got=$(one_off bootstrap)
case "$got" in
'{"format": 1, "bootstrap": {'*"\"trusted_proxies\": [\"$SUBNET\"]"*) ;;
*) fail "bootstrap answered '$got', expected it to trust $SUBNET" ;;
esac
log "ok: create-key, bootstrap, and migrate and collectstatic twice"
# The schema as an update reads it, here while Sync is down; once more when it runs.
SCHEMA=$(one_off schema)
case "$SCHEMA" in
*'"format":"parishkit-schema-fingerprint"'*'"migrations":{"'*'"product":"sync"'*) ;;
*) fail "schema-fingerprint answered '$SCHEMA'" ;;
esac

# Whether the database is this release's; here too both ways.
one_off check-database >/dev/null

# The first key as the installer makes it: into a new directory of the host's
# that belongs to the image's user, mounted at the keyring's path on the host.
# The key is never read: only names, kinds, owners, modes and its size are.
mkdir "$WORK/first"
limited "making the first key's directory" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'mkdir -m 0700 /first/new && chown 10001:10001 /first/new'
asked "create key"
limited "making the first key" "$STEP_LIMIT" "$RT" run --rm --name "$TAG-first-key" \
    --network none "${HARDENED[@]}" -v "$WORK/first/new:${WORDS[1]}:rw" \
    "$IMAGE" "${WORDS[@]}" >/dev/null
# shellcheck disable=SC2016
got=$(limited "looking at the first key" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'cd /first/new && stat -c "%F %u:%g %a" . &&
    ls -A | while read -r name; do stat -c "%n %F %u:%g %a %s" "$name"; done')
expected=$'^directory 10001:10001 700\nsync-[0-9]{8}T[0-9]{6}Z\\.key regular file 10001:10001 400 45$'
[[ $got =~ $expected ]] || fail "the first key is not as the installer needs it: $got"
limited "removing the first key" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" 'rm -rf /first/new'
log "ok: the installer's first key"

# A backup as the host command's `backup DIR` asks for it, in the same words
# (tests/sync/host/test_backup.py). It is written anew, without who is signed in,
# and nothing else may be left beside it.
limited "making a person's backup directory" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'mkdir -m 0700 /first/person && chown 10001:10001 /first/person'
limited "making a person's backup" "$STEP_LIMIT" "$RT" run --rm --name "$TAG-backup" \
    --network none "${HARDENED[@]}" "${SYNC_MOUNTS[@]}" \
    -v "$WORK/first/person:/parishkit/backup" \
    "$IMAGE" backup /parishkit/backup/sync.sqlite3 >/dev/null
got=$(limited "looking at a person's backup" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'cd /first/person && ls -A && head -c 15 sync.sqlite3')
[ "$got" = $'sync.sqlite3\nSQLite format 3' ] ||
    fail "a person's backup is not one database alone: $got"
limited "removing a person's backup" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'rm -rf /first/person'
log "ok: a backup without who is signed in"

# The database's copy as an update asks for it before it changes anything: into a
# directory that belongs to the image's user, like the first key's.
limited "making the backup's directory" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'mkdir -m 0700 /first/backup && chown 10001:10001 /first/backup'
one_off backup -v "$WORK/first/backup:/parishkit/backup" >/dev/null
got=$(limited "looking at the backup" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'cd /first/backup && stat -c "%n %F %u:%g" * && head -c 15 sync.sqlite3')
expected=$'sync.sqlite3 regular file 10001:10001\nSQLite format 3'
[ "$got" = "$expected" ] || fail "the backup is not as an update needs it: $got"
# And put back, as an update that fails does it: root's copy, which the image's user
# can only read. What was written since is gone: the same event is new once more.
event back true
limited "having the backup be root's" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" \
    'cd /first/backup && chown 0:10001 . * && chmod 0750 . && chmod 0440 *'
one_off restore-check -v "$WORK/first/backup:/parishkit/restore:ro" >/dev/null
# The look alone changed nothing: the event is there still.
event back false
one_off restore -v "$WORK/first/backup:/parishkit/restore:ro" >/dev/null
event back true
limited "removing the backup" "$STEP_LIMIT" "$RT" "${AS_ROOT[@]}" 'rm -rf /first/backup'
log "ok: a copy of the database before an update, and put back"

# The flag as an update has it up before it starts a Sync that was down. The second
# call finds it up, and leaves its reason. Sync is asked for it once it runs.
changed=true
for reason in "Before it starts" "Another"; do
    asked "maintenance on stopped" reason="$reason"
    got=$(limited "maintenance on, while Sync is down" "$CALL_LIMIT" \
        "$RT" run --rm --name "$TAG-maintenance" --network none \
        "${HARDENED[@]}" "${SYNC_MOUNTS[@]}" "$IMAGE" "${WORDS[@]}")
    [ "$got" = "{\"format\": 1, \"maintenance\": true, \"changed\": $changed}" ] ||
        fail "maintenance on, while Sync is down, answered '$got'"
    changed=false
done

mkdir "$WORK/status"
limited "starting Sync" "$STEP_LIMIT" "$RT" run -d --name "$TAG-sync" \
    --network "$NET" --network-alias parishkit-sync "${HARDENED[@]}" "${SYNC_MOUNTS[@]}" \
    -v "$TAG-keys:/parishkit/credentials/sync-keys:ro" \
    -v "$WORK/status:/parishkit/updates:ro" "$IMAGE" >/dev/null
# The production Caddyfile with one line added to its global block,
# local_certs, so Caddy's own CA issues the test host's certificate. Nothing
# else differs (tests/sync/test_image.py runs this same awk program).
SMOKE_CADDYFILE_AWK='{ print } $0 == "\tadmin off" { print "\tlocal_certs"; added = 1 } END { exit !added }'
awk "$SMOKE_CADDYFILE_AWK" "$HERE/Caddyfile" >"$WORK/Caddyfile" ||
    fail "the Caddyfile has no admin off line to add local_certs after"
chmod 0644 "$WORK/Caddyfile"
limited "starting Caddy" "$STEP_LIMIT" "$RT" run -d --name "$TAG-caddy" \
    --network "$NET" -p 127.0.0.1::80 -p 127.0.0.1::443 "${CADDY_HARDENED[@]}" \
    -e SYNC_HOST="$HOST" -e SYNC_UPSTREAM=parishkit-sync:8000 \
    -v "$WORK/Caddyfile:/etc/caddy/Caddyfile:ro" \
    -v "$TAG-static:/srv/static:ro" \
    -v "$TAG-caddy-data:/data" -v "$TAG-caddy-config:/config" "$CADDY" >/dev/null

# Only Caddy publishes ports; Sync's gunicorn is reachable only on the
# private network.
published=$(limited "listing Sync's ports" "$CALL_LIMIT" "$RT" port "$TAG-sync")
[ -z "$published" ] || fail "the Sync container publishes a port: $published"
port_of() {
    limited "reading Caddy's port $1" "$CALL_LIMIT" "$RT" port "$TAG-caddy" "$1" |
        head -1 | sed 's/.*://'
}
HTTP_PORT=$(port_of 80)
HTTPS_PORT=$(port_of 443)
[ -n "$HTTP_PORT" ] && [ -n "$HTTPS_PORT" ] || fail "Caddy published no ports"

# curl through Caddy by name, trusting only Caddy's own local CA (fetched
# below), so the certificate is checked rather than ignored.
CA=$WORK/caddy-root.crt
https() {
    curl --silent --show-error --max-time "$CURL_LIMIT" --cacert "$CA" \
        --resolve "$HOST:$HTTPS_PORT:127.0.0.1" "$@"
}

# Whether Caddy's local CA exists yet and /health answers 200 through
# HTTPS. Each call in it is bounded, so the wait below always gets to check
# its deadline.
healthy() {
    quietly "copying Caddy's local CA" "$CURL_LIMIT" "$RT" cp \
        "$TAG-caddy:/data/caddy/pki/authorities/local/root.crt" "$CA" &&
        [ "$(https -o "$WORK/health.json" -w '%{http_code}' \
            "https://$HOST:$HTTPS_PORT/health" 2>/dev/null)" = 200 ]
}

# Wait for /health through HTTPS. The limit covers Sync's start (modules,
# gunicorn) and Caddy issuing its certificate.
start=$SECONDS
until healthy; do
    if [ $((SECONDS - start)) -ge "$HEALTH_LIMIT" ]; then
        fail "waited for /health through HTTPS: limit ${HEALTH_LIMIT}s, elapsed $((SECONDS - start))s"
    fi
    sleep 2
done
log "ok: /health answered through HTTPS after $((SECONDS - start))s"
grep -q '"status": *"ok"' "$WORK/health.json" ||
    fail "/health did not report ok: $(cat "$WORK/health.json")"

# The installer's units' own health checks (#2225), read from the quadlets
# and run as Podman runs them (a shell command) in the running containers,
# each within its unit's HealthTimeout, as Podman enforces: each must
# pass, and Sync's must not make Django log a refused host.
for pair in "parishkit-sync.container:$TAG-sync" "parishkit-sync-caddy.container:$TAG-caddy"; do
    unit=${pair%%:*}
    check=$(unit_value "$unit" HealthCmd)
    limit=$(unit_value "$unit" HealthTimeout)
    limited "$unit's health check ($check)" "${limit%s}" \
        "$RT" exec "${pair#*:}" sh -c "$check"
done
caddy_check_fails_when_stopped

# The image's commands for the host (deployment spec): what the updater asks
# the running container, and an event it records in a one-off, sent twice.
# answers EXPECTED CALL [FIELD=VALUE]... requires that exact line from Sync.
answers() {
    local expected=$1 what=$2 got
    shift
    asked "$@"
    got=$(limited "$what" "$CALL_LIMIT" "$RT" exec "$TAG-sync" "${WORDS[@]}")
    [ "$got" = "$expected" ] || fail "$what answered '$got', expected '$expected'"
}
reports_maintenance() {
    asked health
    limited "reading /health" "$CALL_LIMIT" "$RT" exec "$TAG-sync" "${WORDS[@]}" \
        >"$WORK/asked.json"
    grep -q "\"maintenance\": $1[,}]" "$WORK/asked.json" ||
        fail "/health does not report maintenance as $1: $(cat "$WORK/asked.json")"
}
# It was up from the start, and a call in a Sync that runs sets its own reason.
reports_maintenance true
answers "Before it starts" flag
answers '{"format": 1, "maintenance": true, "changed": false}' \
    "maintenance on" reason="Smoke test"
answers "Smoke test" flag
answers '{"format": 1, "maintenance": false, "changed": true}' "maintenance off"
reports_maintenance false
# The scheduler counts one step for a few milliseconds of each pass, every 5
# seconds, though none runs. So one "no" means nothing, and five do.
idle() {
    local tries=1
    asked idle
    until quietly --show "idle" "$CALL_LIMIT" "$RT" exec "$TAG-sync" "${WORDS[@]}"; do
        [ "$tries" -lt 5 ] || fail "Sync was not idle $tries times in a row"
        tries=$((tries + 1))
        sleep 1
    done
}
idle
event smoke true
event smoke false
log "ok: maintenance, --json, --idle and host-event"
got=$(one_off schema)
[ "$got" = "$SCHEMA" ] || fail "the schema read beside a running Sync differs: $got"
one_off check-database >/dev/null
log "ok: the schema's fingerprint, the same while Sync is down and while it runs, and the database is this release's"

# Read the log on its own first: a read that fails must fail the run, not
# leave nothing for the check below to find (fail reports on fd 3).
limited "reading Sync's log" "$CALL_LIMIT" "$RT" logs "$TAG-sync" >"$WORK/sync.log" 2>&1
if grep -i 'DisallowedHost\|Invalid HTTP_HOST' "$WORK/sync.log"; then
    fail "Sync logged a refused host during the health checks"
fi
log "ok: the units' health checks pass, Caddy's fails for a stopped Caddy, and Sync logged no refused host"

# HSTS on HTTPS responses, and HTTP redirected to HTTPS.
https -o /dev/null -D "$WORK/headers" "https://$HOST:$HTTPS_PORT/health"
grep -qi '^strict-transport-security: *max-age=' "$WORK/headers" ||
    fail "no Strict-Transport-Security header through HTTPS"
log "ok: HSTS"
# HTTP/3 is off: no Alt-Svc offers a UDP endpoint nothing publishes.
if grep -qi '^alt-svc:' "$WORK/headers"; then
    fail "Caddy advertises Alt-Svc (HTTP/3 should be off): $(grep -i '^alt-svc:' "$WORK/headers")"
fi
log "ok: no Alt-Svc (HTTP/3 off)"
redirect=$(curl --silent --show-error --max-time "$CURL_LIMIT" -o /dev/null \
    -w '%{http_code} %{redirect_url}' \
    --resolve "$HOST:$HTTP_PORT:127.0.0.1" "http://$HOST:$HTTP_PORT/health") ||
    fail "the HTTP request to Caddy's port 80 failed (limit ${CURL_LIMIT}s)"
case "$redirect" in
30[178]\ https://$HOST/*) log "ok: HTTP redirects to HTTPS" ;;
*) fail "HTTP did not redirect to HTTPS: $redirect" ;;
esac

# A page through Caddy (proxied to Django), then one of the hashed static
# files it links, served by Caddy from the collected directory and cached
# for good; its unhashed original is served but never marked immutable,
# since its content changes with each release.
https -L -o "$WORK/page.html" "https://$HOST:$HTTPS_PORT/"
asset=$(grep -o '/static/[^"]*\.[0-9a-f]\{12\}\.css' "$WORK/page.html" | head -1)
[ -n "$asset" ] || fail "the first page links no hashed stylesheet"
static() {
    https -o /dev/null -D "$WORK/static-headers" -w '%{http_code}' \
        "https://$HOST:$HTTPS_PORT$1"
}
[ "$(static "$asset")" = 200 ] || fail "static $asset did not answer 200"
grep -qi '^cache-control:.*immutable' "$WORK/static-headers" ||
    fail "static $asset is not served as immutable"
[[ $asset =~ ^(.*)\.[0-9a-f]{12}\.css$ ]] || fail "unexpected asset name $asset"
original=${BASH_REMATCH[1]}.css
[ "$(static "$original")" = 200 ] || fail "static $original did not answer 200"
if grep -qi '^cache-control:.*immutable' "$WORK/static-headers"; then
    fail "static $original (unhashed) is served as immutable"
fi
log "ok: page proxied; $asset immutable, $original not"

log "PASS"
