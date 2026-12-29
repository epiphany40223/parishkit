#!/usr/bin/env bash
# Remove old stewardship release images from the host that runs the
# deployment (#1661), following the operations specification's Production
# upgrades rules (docs/specs/stewardship/operations/spec.md#production-upgrades).
# Every upgrade pulls a new release image and Docker never removes one, so
# without this the host's disk fills with releases nobody will run again.
# tools/stewardship-upgrade.sh uploads and runs it after a successful
# upgrade or rollback; an operator may also run it on the host directly,
# for example as a preview:
#
#   ssh -o KexAlgorithms=sntrup761x25519-sha512@openssh.com -o ControlPath=none \
#       HOST bash -s -- --dry-run < tools/stewardship-prune-images.sh
#
# (Those options require a post-quantum key exchange, as the tools' own ssh
# calls do: #2594. A login that may use Docker only through sudo writes
# `HOST sudo -n bash -s -- --dry-run`.)
#
# Usage: stewardship-prune-images.sh [--repo REPO] [--keep N]
#            [--protect IMAGE]... [--dry-run] [--keep-build-cache]
#
#   --repo REPO        the release repository whose images are candidates
#                      (default ghcr.io/epiphany40223/parishkit/stewardship)
#   --keep N           how many of the newest other release images to keep
#                      besides the ones below (1-99, default 4)
#   --protect IMAGE    an image never to remove, by reference or ID: the
#                      upgrade passes the release it started and the one it
#                      replaced (the rollback target); repeatable
#   --dry-run          print what would be removed; remove nothing
#   --keep-build-cache leave Docker's build cache alone
#
# STEWARDSHIP_PRUNE_CALL_TIMEOUT (seconds, 1-86400, default 600) limits each
# docker call; the upgrade's own STEWARDSHIP_PRUNE_TIMEOUT bounds the whole
# run from the laptop.
#
# What it keeps: every image a container on the host uses (running or
# stopped, any project), every --protect image, every image that also
# carries a reference outside REPO, and the N newest remaining release
# images by creation time. The rest of REPO's images are removed one by one
# by image ID with `docker image rm`, never forced, so Docker itself also
# refuses an image a container uses or another repository shares. It never
# touches volumes or other repositories, and never runs `docker image
# prune`, `docker system prune` or any other blanket image, container or
# volume prune. The build cache (`docker builder prune`) holds no images or
# volumes; a host that only pulls releases never needs it.
#
# It prints each image kept or removed and the free space of Docker's root
# before and after, and appends the same lines to
# ${STEWARDSHIP_LOG_DIR:-/var/log}/stewardship-prune-TIMESTAMP.log when that
# directory is writable. It exits 1 when a removal or the build cache prune
# failed (the caller treats that as a warning) and 2 on a usage error.
#
# On a server with the updater's state, and only there, it first takes the
# updater's locks and keeps them until it ends, so that it cannot remove an
# image an update has just pulled. It exits 1, with nothing removed, when
# another run holds one, or an update did not finish and is not marked failed
# (#3556; HT-R-033 of the ParishKit host-tooling specification). Run it as
# root there. A --dry-run asks nothing.
#
# Run by the updater itself, as a step of an update, it takes no lock and
# reads no record: the updater holds the locks (#3828). It goes by
# PARISHKIT_UPDATE_RUN_ID, the updater's run ID, but only when the process
# that started it has the updater's lock files open, as the updater's lock
# holder does; so the variable alone, left in a person's shell, changes
# nothing. A later release's updater may run this copy, so neither may change.
# Its docker calls then stay in the lock holder's process group (`in_group`).

set -euo pipefail

repo=ghcr.io/epiphany40223/parishkit/stewardship
keep=4
dry_run=0
build_cache=1
protect=()
usage="usage: $0 [--repo REPO] [--keep N] [--protect IMAGE]... [--dry-run] [--keep-build-cache]"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --repo) [ "$#" -ge 2 ] || { echo "$usage" >&2; exit 2; }; repo=$2; shift 2 ;;
        --keep) [ "$#" -ge 2 ] || { echo "$usage" >&2; exit 2; }; keep=$2; shift 2 ;;
        --protect) [ "$#" -ge 2 ] || { echo "$usage" >&2; exit 2; }; protect+=("$2"); shift 2 ;;
        --dry-run) dry_run=1; shift ;;
        --keep-build-cache) build_cache=0; shift ;;
        *) echo "$usage" >&2; exit 2 ;;
    esac
done
# At least one other release stays, so even a run that was told nothing
# about the replaced release leaves a recent rollback target on the host.
[[ $keep =~ ^[1-9][0-9]?$ ]] || { echo "--keep must be 1-99; refusing." >&2; exit 2; }
[[ $repo =~ ^[a-z0-9][a-z0-9./_-]*$ ]] || { echo "--repo must be a repository name; refusing." >&2; exit 2; }
call_limit=${STEWARDSHIP_PRUNE_CALL_TIMEOUT:-600}
if ! [[ $call_limit =~ ^[1-9][0-9]{0,4}$ ]] || [ "$call_limit" -gt 86400 ]; then
    echo "STEWARDSHIP_PRUNE_CALL_TIMEOUT must be 1-86400 seconds; refusing." >&2
    exit 2
fi
timeout_cmd=""
# GNU's first. Where `timeout` is uutils' (Ubuntu 26.04), GNU's is
# `gnutimeout`: the KILL of uutils' reaches only its own child, so what that
# started may go on, and $(...) would wait for it past the limit (#3563).
for t in gnutimeout timeout gtimeout; do
    if command -v "$t" >/dev/null 2>&1; then
        timeout_cmd=$t
        break
    fi
done
[ -n "$timeout_cmd" ] || {
    echo "No timeout command (GNU coreutils; on macOS: brew install coreutils); refusing." >&2
    exit 2
}

logdir=${STEWARDSHIP_LOG_DIR:-/var/log}
log=/dev/null
if [ -w "$logdir" ]; then
    log=$logdir/stewardship-prune-$(date -u +%Y%m%dT%H%M%SZ).log
fi
say() {
    # Print a line and keep it in the host log.
    printf '%s\n' "$*" | tee -a "$log"
}

# `timeout`'s option in the updater's own run, set below; else empty. The
# lock holder keeps the locks until nothing in its process group runs, and a
# stop of the updater's goes to that group (R-LCK-8), but `timeout` leads its
# command in a group of its own unless told --foreground (#3828). At the limit
# it then signals the docker client alone, which is enough: a plugin does the
# work of none of the calls the updater has this script make.
in_group=()
docker() {
    # Every docker call below has its own limit (PS-R-012): TERM at the
    # limit, KILL 10 s later (PS-R-013). A kill is logged with what, the
    # limit and the elapsed time (PS-R-014), to the host log and stderr
    # (never into an ID or list captured from stdout). A hung daemon then
    # fails the call, which the code below already treats as a failure.
    # timeout runs the docker program from PATH, not this function.
    # `without_locks` is `updater_hold`'s (below).
    local started=$SECONDS rc=0
    "$timeout_cmd" ${in_group[@]+"${in_group[@]}"} --kill-after=10 "$call_limit" ${without_locks[@]+"${without_locks[@]}"} docker "$@" || rc=$?
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $((SECONDS - started)) -ge "$call_limit" ]; }; then
        printf '%s\n' "    TIMEOUT: docker $1 ${2-} killed after $((SECONDS - started))s (limit ${call_limit}s)" |
            tee -a "$log" >&2
    fi
    return "$rc"
}

free_kb() {
    # Free space (KiB) of the filesystem holding Docker's data, POSIX df.
    df -Pk "$docker_root" 2>/dev/null | awk 'NR == 2 { print $4 }'
}

# This script reaches the host alone, so it carries a copy of the next block.
# BEGIN updater state and locks (#3550). This block is kept identical in
# tools/stewardship-upgrade-host.sh, tools/stewardship-ops/pk-restore and
# tools/stewardship-prune-images.sh
# (tests/stewardship/host/test_recovery_tools.py compares the copies).
# On a server with the updater, a recovery tool takes the updater's locks and
# never writes its files (HT-R-033 of the ParishKit host-tooling
# specification). These are the files and locks, in the updater's order, of
# src/parishkit/stewardship/host/paths.py and src/parishkit/hosttools.
updater_dir=/var/lib/parishkit-stewardship
updater_locks=(/run/parishkit-server.lock /run/parishkit-stewardship-install.intent
    /run/parishkit-stewardship-install.lock)
# How long to wait for each lock, in seconds.
updater_wait=5
updater_runbook=docs/guides/stewardship-deployment-runbook.md#on-a-server-with-the-updater
# What a run that held the locks says at its end; empty on any other server.
updater_next=""
# What each call's `timeout` starts its command through, once updater_hold has
# the locks (#3555). Empty on any other server, whose calls it leaves alone.
without_locks=()
updater_here() {
    # Whether this server has the updater's state. Its directory alone, which
    # is made before the updater is in use, is not state; one that cannot be
    # looked into may hold some, which updater_hold then refuses.
    local name
    [ -e "$updater_dir" ] || [ -L "$updater_dir" ] || return 1
    [ -d "$updater_dir" ] && [ -x "$updater_dir" ] || return 0
    for name in state.json changing handoff; do
        if [ -e "$updater_dir/$name" ] || [ -L "$updater_dir/$name" ]; then return 0; fi
    done
    return 1
}
updater_json() {
    # updater_json NAME PROGRAM: print what the jq PROGRAM makes of the JSON
    # object in the updater's file NAME. Returns 1, having said so, unless the
    # file is whole and only this script's user (root) can change it, as the
    # updater itself asks of it, and PROGRAM finds what it needs there.
    local file=$updater_dir/$1 sound
    sound=$(find "$updater_dir" "$file" -maxdepth 0 -uid "$EUID" ! -perm /022 \
        \( -type d -o -type f -links 1 -size -65537c \) 2>/dev/null | wc -l) || sound=0
    if [ "$sound" -eq 2 ] &&
        jq -ers "select(length == 1) | .[0] | select(type == \"object\") | $2" "$file" 2>/dev/null; then
        return 0
    fi
    echo "The updater's $file is missing, damaged or not root's alone, so it cannot be known" >&2
    echo "whether an update is unfinished. See $updater_runbook" >&2
    return 1
}
updater_hold() {
    # Take the updater's three locks, which this shell keeps until it exits
    # (descriptors 4, 5 and 6), then read its records. Returns 1, having said
    # why it refuses. A hand-off record is no reason to: that run stopped
    # nothing (HT-R-051).
    #
    # A script killed outright leaves the call it waits for working, so the
    # locks must outlast it. The call's own `timeout` sees to that: it has
    # them too, waits for the call, and ends it at its limit. Its command gets
    # none, or a client left in the background would keep them for good; the
    # `sh` closes them and becomes the command, so the process that gets a
    # signal, and the status, are the same as without it. It closes them
    # first: where `sh` is bash, `exec "$@" 4<&-` may hand on a copy.
    without_locks=(sh -c 'exec 4<&- 5<&- 6<&-; exec "$@"' sh)
    local path fd=4 rc mask change
    mask=$(umask)
    umask 077
    for path in "${updater_locks[@]}"; do
        rc=1
        # Opened for writing, which makes a missing file and empties none.
        if case $fd in
            4) exec 4<>"$path" ;;
            5) exec 5<>"$path" ;;
            6) exec 6<>"$path" ;;
        esac 2>/dev/null &&
            [ -n "$(find "$path" -maxdepth 0 -type f -links 1 -uid "$EUID" ! -perm /077 2>/dev/null)" ]; then
            rc=0
            flock -E 75 -w "$updater_wait" "$fd" || rc=$?
        fi
        if [ "$rc" -eq 75 ]; then
            echo "TIMEOUT: waiting for the updater's lock $path gave up after ${updater_wait}s (limit ${updater_wait}s)." >&2
            echo "An install, update, recovery tool, image clean-up or development deploy is running, or" >&2
            echo "the last Docker call of one that was killed. Only one runs at a time: let it finish." >&2
            echo "Find it with: sudo fuser -v $path" >&2
            return 1
        elif [ "$rc" -ne 0 ]; then
            echo "The updater's lock $path could not be taken. It must be root's own plain file," >&2
            echo "mode 0600. Never remove a lock file: another run may hold it." >&2
            return 1
        fi
        fd=$((fd + 1))
    done
    umask "$mask"
    updater_json state.json '.release | select(type == "string" and . != "")' >/dev/null || return 1
    if [ -e "$updater_dir/changing" ] || [ -L "$updater_dir/changing" ]; then
        change=$(updater_json changing 'select((.failed | type) == "boolean" and
            ([.to_release, .stage] | map(type) == ["string", "string"])) |
            "\(.failed) \(.to_release | tojson) (at \(.stage | tojson))"') || return 1
        if [ "${change%% *}" != true ]; then
            echo "The updater's change to ${change#* } did not finish and is not marked failed: the" >&2
            echo "updater must undo it or mark it failed first. See $updater_runbook" >&2
            return 1
        fi
        echo "    the updater's change to ${change#* } is marked failed; this run goes on from there"
    fi
    updater_next="    Next: the updater still has the release it recorded before this run, and refuses every update while another one runs. When $updater_runbook says so, record the one that runs with: sudo parishkit-stewardship-update --record-running (if its --help does not list that option yet, leave the updater as it is)."
}
# END updater state and locks (#3550).
: "$updater_next" # for tools that change the release; pruning does not
under_updater() {
    # Whether the updater runs this script (header). Its lock holder, which
    # starts the script, keeps the server-wide and the deployment lock, never
    # the intent lock (R-LCK-11 of Sync's host-tooling specification).
    [ -n "${PARISHKIT_UPDATE_RUN_ID-}" ] || return 1
    local path fd
    for path in "${updater_locks[0]}" "${updater_locks[2]}"; do
        for fd in "/proc/$PPID/fd"/*; do
            [ ! "$fd" -ef "$path" ] || continue 2
        done
        return 1
    done
}

if [ "$dry_run" = 1 ]; then
    say "==> Pruning $repo images (dry run: nothing is removed)"
else
    say "==> Pruning $repo images"
fi
[ "$log" = /dev/null ] || say "    Log: $log"
# On a server with the updater (header), before anything is asked or removed.
if [ "$dry_run" = 0 ] && under_updater; then
    in_group=(--foreground)
elif [ "$dry_run" = 0 ] && updater_here; then
    [ -z "${PARISHKIT_UPDATE_RUN_ID-}" ] ||
        say "    PARISHKIT_UPDATE_RUN_ID is set, but what started this run has not the updater's locks: taking them"
    # What it says goes through a file, also to the host log: in a pipeline a
    # subshell would take the locks, and lose them as it ends.
    held=1
    said=$(mktemp)
    updater_hold >"$said" 2>&1 || held=0
    tee -a "$log" <"$said"
    rm -f "$said"
    [ "$held" = 1 ] || { say "==> Nothing was removed: this server's updater stands in the way (above)"; exit 1; }
fi
docker_root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)
[ -d "$docker_root" ] || docker_root=/
before=$(free_kb || true)
# Any failure while finding what to keep stops the run before anything more
# is removed: an incomplete keep list must never decide a removal.
trap 'say "    WARNING: pruning stopped (line $LINENO failed); nothing more is removed"' ERR

# The kept image IDs, one "ID reason" per line (bash 3.2 on a macOS test
# machine has no associative arrays). A container's .Image is its image's
# ID whatever reference it was created from; stopped containers count too.
kept=""
containers=$(docker ps --all --quiet --no-trunc)
if [ -n "$containers" ]; then
    # shellcheck disable=SC2086 # container IDs hold no whitespace
    kept=$(docker inspect --format '{{.Image}} used by a container' $containers)
fi
# The protected images, resolved to IDs. Only Docker's "No such image"
# means one is not on the host (just noted); any other lookup failure, such
# as a daemon error, stops the run, since that protection would be lost.
# Docker's error text goes to a file so it never mixes into the ID.
errf=$(mktemp)
trap 'rm -f "$errf"' EXIT
for ref in ${protect[@]+"${protect[@]}"}; do
    [ -n "$ref" ] || continue
    if id=$(docker image inspect --format '{{.Id}}' "$ref" 2>"$errf") && [ -n "$id" ]; then
        kept+=$'\n'"$id protected ($ref)"
    elif grep -q "No such image" "$errf"; then
        say "    protected image not on this host: $ref"
    else
        say "    WARNING: could not look up protected image $ref: $(head -1 "$errf")"
        false
    fi
done
reason() {
    # Why image ID $1 is kept, or nothing when no rule above keeps it.
    awk -v id="$1" '$1 == id { $1 = ""; sub(/^ /, ""); print; exit }' <<<"$kept"
}

# Every candidate as "created id size refs", newest first. Created is
# RFC 3339 in UTC, so it sorts as text.
candidates=$(
    docker image ls --no-trunc --quiet --filter "reference=$repo" | sort -u |
        while read -r id; do
            [ -z "$id" ] || docker image inspect --format \
                '{{.Created}} {{.Id}} {{.Size}} {{join .RepoTags ","}},{{join .RepoDigests ","}}' "$id"
        done | sort -r
)

failed=0
newest=0
removed=0
while read -r _created id size refs; do
    [ -n "$id" ] || continue
    name=${refs#,}
    name=${name%%,*}
    name=${name:-$id}
    why=$(reason "$id")
    # An image that also carries a reference outside the repository is
    # someone else's too; the filter's own matching is not trusted alone.
    if [ -z "$why" ]; then
        IFS=, read -ra all <<<"$refs"
        for ref in ${all[@]+"${all[@]}"}; do
            [ -z "$ref" ] || [[ $ref == "$repo:"* || $ref == "$repo@"* ]] ||
                why="also named outside $repo ($ref)"
        done
    fi
    if [ -z "$why" ] && [ "$newest" -lt "$keep" ]; then
        newest=$((newest + 1))
        why="one of the $keep newest"
    fi
    if [ -n "$why" ]; then
        say "    keep   $name ($why)"
    elif [ "$dry_run" = 1 ]; then
        say "    would remove $name ($((size / 1048576)) MB)"
    elif out=$(docker image rm "$id" 2>&1 </dev/null); then
        removed=$((removed + 1))
        say "    removed $name ($((size / 1048576)) MB)"
    else
        failed=1
        say "    WARNING: could not remove $name: $(head -1 <<<"$out")"
    fi
done <<<"$candidates"

if [ "$build_cache" = 0 ]; then
    say "    build cache kept (--keep-build-cache)"
elif [ "$dry_run" = 1 ]; then
    say "    would clear the build cache"
elif out=$(docker builder prune --force 2>&1 </dev/null); then
    say "    build cache cleared: $(tail -1 <<<"$out")"
else
    failed=1
    say "    WARNING: could not clear the build cache: $(head -1 <<<"$out")"
fi

after=$(free_kb || true)
if [ -n "$before" ] && [ -n "$after" ]; then
    say "==> Removed $removed image(s); freed $(((after - before) / 1024)) MB" \
        "($((before / 1024)) MB free before, $((after / 1024)) MB after)"
else
    say "==> Removed $removed image(s)"
fi
exit "$failed"
