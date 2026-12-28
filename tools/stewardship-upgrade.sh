#!/usr/bin/env bash
# Upgrade a stewardship deployment to a published release digest, following
# the deployment runbook's Upgrade steps 1-6 one for one
# (docs/guides/stewardship-deployment-runbook.md#upgrade), or with
# --rollback move it back to a previous release digest following the
# runbook's Rollback section. Unlike tools/stewardship-dev-deploy.sh it
# builds nothing, accepts only a release digest, requires a completed backup
# with its off-host copy before web stops, and runs on a deployment in
# Production as well as in Testing.
#
# An upgrade carries the deployment's bulk send batch size over into the
# re-rendered documents (the bulk Family send itself is the only path since
# #2520, so there is no switch to carry); a rollback renders the previous
# release's own bulk default. Both modes start every application service
# with debug logging off. Each step prints a UTC timestamp and how long the
# previous step took; the whole log is also kept on the host under /var/log.
#
# A rollback is image-only: it renders the previous image's upgrade check
# and refuses, before anything stops, unless the check proves that the
# schema and every runtime grant already match that image. Anything else
# (a release that migrated or added a grant) needs the runbook's
# database-restore rollback, which this script never attempts. The previous
# release's static tree comes from the copy an upgrade kept at
# cache/static.<digest>, or is collected again in the previous image.
#
# Usage: tools/stewardship-upgrade.sh [--rollback]
#
# Configuration (environment variables):
#   STEWARDSHIP_HOST        ssh destination (required)
#   STEWARDSHIP_UUID        deployment UUID (required)
#   STEWARDSHIP_IMAGE       release image to move to,
#                           ${STEWARDSHIP_IMAGE_REPO}@sha256:<hex> (required);
#                           with --rollback, the previous release's digest
#   STEWARDSHIP_ROOT        runtime root (default /opt/parishkit)
#   STEWARDSHIP_PROJECT     Compose project name (default stewardship)
#   STEWARDSHIP_YAML        deployment YAML on the host
#                           (default /etc/parishkit/stewardship-deployment.yaml)
#   STEWARDSHIP_IMAGE_REPO  image repository
#                           (default ghcr.io/epiphany40223/parishkit/stewardship)
#   STEWARDSHIP_SCHEMA_CHANGE  1 when the release notes announce a schema or
#                           grant change; otherwise the upgrade refuses,
#                           before anything stops, unless the advisory
#                           upgrade check proves migration and grants would
#                           change nothing. Refused with --rollback: a
#                           rollback never migrates.
#   STEWARDSHIP_USERS_OPERATION, STEWARDSHIP_USERS_OPERATOR,
#   STEWARDSHIP_USERS_REASON, STEWARDSHIP_USERS_ADMINISTRATORS
#                           all four, only for the release whose notes
#                           announce the users upgrade (#952): a new
#                           operation UUID, who runs it and why, and the
#                           comma-separated Administrators its preview
#                           lists. Step 4 then converts the sign-in rules
#                           between the release's two migrations (host
#                           half's header). Refused with --rollback.
#   STEWARDSHIP_BESIDE_UPDATER  1 to upgrade a server that has the updater's
#                           state, which the host half otherwise refuses
#                           (HT-R-033 of the ParishKit host-tooling spec);
#                           only when its updater cannot
#   STEWARDSHIP_WITHOUT_INTERNET  1 to bring back a site that is down
#                           already while the server's internet connection
#                           is bad (#4023): nothing is fetched, and the
#                           backup's off-site copy follows later. The host
#                           half refuses it while web runs, and names it
#                           when it is what is needed.
#   STEWARDSHIP_HOST_SUDO   1 to run the host half as `sudo -n [env NAME=...]
#                           bash` and the pruning as `sudo -n bash`, for an
#                           operator whose ssh login is not root (a private
#                           sudo wrapper would drop the variables above);
#                           0 or unset (the default) runs both as before.
#   STEWARDSHIP_PRUNE       on (default), dry-run or off: after a successful
#                           run, remove old release images from the host
#                           with tools/stewardship-prune-images.sh (#1661),
#                           keeping the started and the replaced release;
#                           dry-run only lists what it would remove, off
#                           skips pruning. It is skipped, with a message,
#                           unless the host half reported the replaced
#                           release as a digest of the repository different
#                           from the started one. A pruning failure is a
#                           warning, never a failure. The default was
#                           dry-run until the Administrator reviewed a
#                           Production dry-run log (#1671).
#   STEWARDSHIP_PRUNE_TIMEOUT  seconds the pruning ssh may run (default
#                           1200, 1-86400); on expiry it is killed, what
#                           was killed, the limit and the elapsed time are
#                           logged, and the run still exits 0.
#   STEWARDSHIP_UPGRADE_TIMEOUT  seconds the host half's ssh may run as a
#                           whole (default 172800, two days; 1-604800); on
#                           expiry it is killed, logged like the pruning's,
#                           and the run exits 124. The host half bounds each
#                           of its own steps; this only ends an ssh that
#                           hangs.
#   STEWARDSHIP_OPS_LOG     file a timeout of either ssh call is appended to
#                           as well as printed (default
#                           ~/.local/state/parishkit/stewardship-ops.log,
#                           the operator scripts' log)
#
#   STEWARDSHIP_KEEP_RELEASES  how many newest other release images the
#                           pruning keeps besides those (1-99, default 4)
#   STEWARDSHIP_KEEP_BUILD_CACHE  1 to leave Docker's build cache alone
#
# Both ssh calls run under a time limit, so the script needs `timeout`
# (coreutils, or the system's own on recent macOS) or `gtimeout`; without
# one it refuses before any ssh.

set -euo pipefail

# STEWARDSHIP_SSH_OPTIONS, stewardship_ssh_setup and stewardship_ssh_failed:
# both ssh calls require a post-quantum key exchange (#2594).
# shellcheck source=stewardship-ops/ssh-kex.sh disable=SC1091
. "$(CDPATH='' cd "$(dirname "$0")" && pwd)/stewardship-ops/ssh-kex.sh"

mode=upgrade
case "$#:${1-}" in
    0:) ;;
    1:--rollback) mode=rollback ;;
    *) echo "usage: $0 [--rollback]" >&2; exit 2 ;;
esac

host=${STEWARDSHIP_HOST:?set STEWARDSHIP_HOST to the ssh destination}
uuid=${STEWARDSHIP_UUID:?set STEWARDSHIP_UUID to the deployment UUID}
image=${STEWARDSHIP_IMAGE:?set STEWARDSHIP_IMAGE to the release digest}
root=${STEWARDSHIP_ROOT:-/opt/parishkit}
project=${STEWARDSHIP_PROJECT:-stewardship}
yaml=${STEWARDSHIP_YAML:-/etc/parishkit/stewardship-deployment.yaml}
repo=${STEWARDSHIP_IMAGE_REPO:-ghcr.io/epiphany40223/parishkit/stewardship}
schema_change=${STEWARDSHIP_SCHEMA_CHANGE:-0}
prune=${STEWARDSHIP_PRUNE:-on}
keep=${STEWARDSHIP_KEEP_RELEASES:-4}
# Removing roughly 70 images one at a time and clearing the build cache takes
# a few minutes on the host; 1200 s leaves a wide margin while still
# bounding an unattended run that would otherwise hang on a stuck ssh or
# Docker daemon.
prune_timeout=${STEWARDSHIP_PRUNE_TIMEOUT:-1200}
# The host half's ssh as a whole: above the host half's worst case, the sum
# of its own limits along its longest path (the pre-upgrade backup's 2.7 h
# and the off-site copy's 4.7 h among them), which is about a day; two days
# by default. It only ends an ssh that hangs while its network stays up (the
# keepalives below end one whose network has gone); the host half bounds
# each of its own steps.
upgrade_timeout=${STEWARDSHIP_UPGRADE_TIMEOUT:-172800}

hex=${image#"${repo}@sha256:"}
if [ "$hex" = "$image" ] || ! [[ $hex =~ ^[0-9a-f]{64}$ ]]; then
    echo "STEWARDSHIP_IMAGE must be ${repo}@sha256:<64 lowercase hex>; refusing." >&2
    exit 1
fi
case "$prune" in on | dry-run | off) ;; *)
    echo "STEWARDSHIP_PRUNE must be on, dry-run or off; refusing." >&2; exit 1 ;;
esac
if ! [[ $prune_timeout =~ ^[1-9][0-9]{0,4}$ ]] || [ "$prune_timeout" -gt 86400 ]; then
    echo "STEWARDSHIP_PRUNE_TIMEOUT must be 1-86400 seconds; refusing." >&2; exit 1
fi
if ! [[ $upgrade_timeout =~ ^[1-9][0-9]{0,5}$ ]] || [ "$upgrade_timeout" -gt 604800 ]; then
    echo "STEWARDSHIP_UPGRADE_TIMEOUT must be 1-604800 seconds; refusing." >&2; exit 1
fi
[[ $keep =~ ^[1-9][0-9]?$ ]] || { echo "STEWARDSHIP_KEEP_RELEASES must be 1-99; refusing." >&2; exit 1; }
# Both ssh calls are time-limited (PS-R-012), so a timeout command is needed
# before anything reaches the host: coreutils' timeout (also the system's own
# on recent macOS, with the same options) or Homebrew's gtimeout. Without
# one the pruning used to run unbounded; now nothing runs.
limiter=""
for t in timeout gtimeout; do
    if command -v "$t" >/dev/null 2>&1; then
        limiter=$t
        break
    fi
done
if [ -z "$limiter" ]; then
    echo "Neither timeout nor gtimeout is installed, so the ssh calls could not be time-limited;" >&2
    echo "On a Mac, run: brew install coreutils (it provides gtimeout). Refusing." >&2
    exit 1
fi
if [ "$mode" = rollback ] && [ "$schema_change" != 0 ]; then
    echo "A rollback never migrates; unset STEWARDSHIP_SCHEMA_CHANGE. Refusing." >&2
    echo "A release that changed the schema needs the runbook's database-restore rollback." >&2
    exit 1
fi

# The users upgrade's inputs reach the host half as an environment prefix
# (ssh forwards no variables), and only when set, so every other run's
# command line is exactly what it was. The host half validates them.
users_env=""
for name in STEWARDSHIP_USERS_OPERATION STEWARDSHIP_USERS_OPERATOR \
    STEWARDSHIP_USERS_REASON STEWARDSHIP_USERS_ADMINISTRATORS; do
    [ -z "${!name-}" ] || users_env+="$name=$(printf '%q' "${!name}") "
done
if [ -n "$users_env" ] && [ "$mode" = rollback ]; then
    echo "A rollback never converts; unset the STEWARDSHIP_USERS_* variables. Refusing." >&2
    exit 1
fi

# Only the host half can see whether the server has the updater's state, so
# the operator's word for it travels the same way, and only when given.
case "${STEWARDSHIP_BESIDE_UPDATER:-0}" in
    0) beside="" ;;
    1) beside="STEWARDSHIP_BESIDE_UPDATER=1 " ;;
    *) echo "STEWARDSHIP_BESIDE_UPDATER must be 0 or 1; refusing." >&2; exit 1 ;;
esac

# Only the host half can see whether the site is down, so this travels so too.
case "${STEWARDSHIP_WITHOUT_INTERNET:-0}" in
    0) offline="" ;;
    1) offline="STEWARDSHIP_WITHOUT_INTERNET=1 " ;;
    *) echo "STEWARDSHIP_WITHOUT_INTERNET must be 0 or 1; refusing." >&2; exit 1 ;;
esac

# Through `env`, so the prefix survives STEWARDSHIP_HOST_SUDO's sudo (below).
host_env=""
[ -z "$users_env$beside$offline" ] || host_env="env $users_env$beside$offline"

# STEWARDSHIP_HOST_SUDO=1 runs both host scripts under `sudo -n`: -n refuses
# rather than prompts, since ssh's standard input carries the script, and
# the users upgrade's `env` prefix comes after sudo, whose environment reset
# would otherwise drop it. Unset, every command line is exactly what it was.
case "${STEWARDSHIP_HOST_SUDO:-0}" in
    0) sudo="" ;;
    1) sudo="sudo -n " ;;
    *) echo "STEWARDSHIP_HOST_SUDO must be 0 or 1; refusing." >&2; exit 1 ;;
esac

stewardship_ssh_setup

# Where a timeout of either ssh call is recorded besides standard error
# (PS-R-014): the operator scripts' log (tools/stewardship-ops/lib.sh).
ops_log=${STEWARDSHIP_OPS_LOG:-${HOME:-/tmp}/.local/state/parishkit/stewardship-ops.log}
record_timeout() {
    # record_timeout LINE: print LINE on standard error and append it, with
    # the time and this script's name, to ops_log. A log that cannot be
    # written is said, and never changes the run's outcome.
    printf '%s\n' "$1" >&2
    if mkdir -p "$(dirname "$ops_log")" 2>/dev/null &&
        printf '%s %s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(basename "$0")" "$1" >>"$ops_log" 2>/dev/null; then
        echo "Recorded in $ops_log" >&2
    else
        echo "Could not append this to $ops_log" >&2
    fi
}
# Both ssh calls send a keepalive every 60 s and give up after 60 unanswered
# ones (PS-R-012): a session whose network has gone ends after about an
# hour. That is deliberately long: a dropped session ends the view, and with
# it a run that has not begun to change the site; one that has goes on to its
# end on the host (#4086; `step` there), as long as the host's `tee` has -p.
# Its log there says how it ended, and a new run refuses beside it (the
# deployment runbook's "If an upgrade was interrupted").
# The options are written out in each call, where the ssh key exchange
# test (test_ops_ssh_kex.py) reads them.

# As in the dev deploy tool: upload the host half
# (tools/stewardship-upgrade-host.sh) to a file and run it from there,
# because `docker compose run` would otherwise read the rest of the script
# from ssh's stdin.
args=$(printf '%q ' "$repo" "$image" "$root" "$project" "$yaml" "$uuid" "$schema_change" "$mode")
host_script=$(CDPATH='' cd "$(dirname "$0")" && pwd)/stewardship-upgrade-host.sh
[ -f "$host_script" ] || { echo "Missing $host_script; refusing." >&2; exit 1; }
prune_script=${host_script%/*}/stewardship-prune-images.sh
[ "$prune" = off ] || [ -f "$prune_script" ] || { echo "Missing $prune_script; refusing." >&2; exit 1; }
# The host half's output is also kept here, so the pruning below can read
# which release it replaced (its last line) and keep that rollback target.
transcript=$(mktemp)
trap 'rm -f "$transcript"' EXIT
set +e
started=$(date -u +%s)
# Limited by upgrade_timeout (above). --foreground keeps ssh in the
# terminal's process group, so Ctrl-C still reaches it as before; KILL
# follows TERM 30 s later.
# `--`: a destination that starts with `-` is never read as an ssh option
# (PS-R-001).
# shellcheck disable=SC2029 # $args is meant to expand here, %q-quoted for the host
"$limiter" --foreground --kill-after=30 "$upgrade_timeout" \
    ssh "${STEWARDSHIP_SSH_OPTIONS[@]}" -o ServerAliveInterval=60 -o ServerAliveCountMax=60 -- "$host" "f=\$(mktemp) && cat > \"\$f\" && ${sudo}${host_env}bash \"\$f\" $args; rc=\$?; rm -f \"\$f\"; exit \$rc" <"$host_script" |
    tee "$transcript"
rc=${PIPESTATUS[0]}
set -e
# 124 (or 137, KILL after TERM) at the limit is the limit's; the host half's
# own exit status is passed on as it is.
elapsed=$(( $(date -u +%s) - started ))
if { [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; } && [ "$elapsed" -ge "$upgrade_timeout" ]; then
    record_timeout "TIMEOUT: the $mode's ssh to $host killed after ${elapsed}s (limit ${upgrade_timeout}s); the host half may still be running, so check its log in /var/log on the host"
fi
# 255 is ssh's own, also for a connection that broke in the middle.
if [ "$rc" -eq 255 ] || { [ "$elapsed" -ge "$upgrade_timeout" ] && [ "$rc" -ne 0 ]; }; then
    echo "If the $mode had begun, it may still go on, on the host. Before you repeat it, see" >&2
    echo "docs/guides/stewardship-deployment-runbook.md, \"If an upgrade was interrupted\"." >&2
fi
[ "$rc" -eq 0 ] || stewardship_ssh_failed "$rc" || exit "$rc"
[ "$prune" != off ] || exit 0

# Prune old release images only after a run that succeeded (#1661). The
# protected images are the release just started and the replaced one; the
# prune script also keeps every image a container uses and the newest
# STEWARDSHIP_KEEP_RELEASES others. Its failure never fails the upgrade.
# The replaced release is the rollback target, so it must be known: the
# host half's last line names it, and unless that line names a release
# digest of this repository (it may be missing, reworded, or empty when the
# old Compose file had no web image), nothing is pruned. A re-run of the
# same digest replaced itself, so the release before it is not known by
# name either; that run skips pruning too and the next upgrade prunes.
previous=$(tail -n 1 "$transcript" | sed -n "s/^    Record in the operators' notes\. Replaced release: //p")
previous_hex=${previous#"${repo}@sha256:"}
if [ "$previous_hex" = "$previous" ] || ! [[ $previous_hex =~ ^[0-9a-f]{64}$ ]]; then
    echo "WARNING: the host half did not report the replaced release as a ${repo} digest;" >&2
    echo "         old release images are not pruned, so the rollback target stays on the host." >&2
    exit 0
fi
if [ "$previous" = "$image" ]; then
    echo "==> Not pruning old release images: this run replaced $image with itself (a re-run)," >&2
    echo "    so the release before it is not known; the next upgrade prunes." >&2
    exit 0
fi
prune_args=(--repo "$repo" --keep "$keep" --protect "$image" --protect "$previous")
[ "$prune" = on ] || prune_args+=(--dry-run)
[ "${STEWARDSHIP_KEEP_BUILD_CACHE:-0}" = 0 ] || prune_args+=(--keep-build-cache)
args=$(printf '%q ' "${prune_args[@]}")
# The pruning runs unattended after the upgrade, so it is bounded: a hung
# ssh or Docker daemon must not hold the run open forever. A kill is logged
# with what was killed, the limit and the elapsed time, also in ops_log. The
# host-side script is killed with the ssh session only if sshd hangs it up,
# which is why the message tells the operator to check the host.
started=$(date -u +%s)
prune_rc=0
# shellcheck disable=SC2029 # as above
"$limiter" --kill-after=10 "$prune_timeout" \
    ssh "${STEWARDSHIP_SSH_OPTIONS[@]}" -o ServerAliveInterval=60 -o ServerAliveCountMax=60 -- "$host" "f=\$(mktemp) && cat > \"\$f\" && ${sudo}bash \"\$f\" $args; rc=\$?; rm -f \"\$f\"; exit \$rc" <"$prune_script" || prune_rc=$?
if [ "$prune_rc" -eq 124 ] || [ "$prune_rc" -eq 137 ]; then
    record_timeout "TIMEOUT: the pruning ssh to $host killed after $(( $(date -u +%s) - started ))s (limit ${prune_timeout}s)"
    echo "WARNING: pruning old release images timed out; the $mode itself succeeded." >&2
    echo "         Check the host's /var/log/stewardship-prune-*.log and re-run the pruning if needed." >&2
elif [ "$prune_rc" -ne 0 ]; then
    stewardship_ssh_failed "$prune_rc" || true
    echo "WARNING: pruning old release images failed (see above); the $mode itself succeeded." >&2
fi
