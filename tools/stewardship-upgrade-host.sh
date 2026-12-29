#!/usr/bin/env bash
# The host half of tools/stewardship-upgrade.sh: the deployment runbook's
# Upgrade steps 1-6 (docs/guides/stewardship-deployment-runbook.md#upgrade)
# and its Rollback, run on the host that runs the deployment. Nothing in it
# is meant to be run by hand, but as the runbook's "Without a checkout" and "A
# site that is down while the internet is bad" say, so a change of the
# arguments changes both. tools/stewardship-upgrade.sh uploads it over
# ssh and runs it in `production` mode on a deployment in Testing or in
# Production; tools/stewardship-local.sh (through its VM half) runs it in
# `local` mode on the local laptop environment's deployment (#476), so a
# local deploy follows the same steps as a Production upgrade.
#
# Usage: stewardship-upgrade-host.sh REPO IMAGE ROOT PROJECT YAML UUID SCHEMA_CHANGE MODE [local BUILD]
#
#   MODE is upgrade or rollback. Without the trailing arguments the profile
#   is production; `local BUILD` selects local mode, BUILD being the packed
#   checkout in the VM (for deploy/stewardship/Dockerfile.faketime).
#
# Production mode must stay byte-identical: a good run with eight arguments
# and without the updater's run ID (below) behaves and prints exactly as the
# heredoc it was extracted from; one that fails says more (#3492). Local mode differs in exactly these ways
# (local-environment specification, "Operator script"):
#   - it refuses unless ROOT carries the local marker and YAML says
#     `profile: local`, so it can never run on another deployment;
#   - IMAGE is the LOCAL image tag built inside the VM, which must exist
#     already; it is not pulled and no registry digest is checked (a
#     PostgreSQL, Valkey or Caddy image that moves is still fetched);
#   - the backup is still required, but LOCAL has no off-host target, so
#     an off-site state of not_configured is accepted alongside uploaded;
#   - the off-site uploader's contract checks (#235: the backup profile's
#     route out, the Engine and Compose versions, the INPUT drop, the
#     uploader's cron line, a running release with `upload`) only report,
#     never refuse;
#   - the services keep the deployment's clock mode (the faketime override
#     is added when the marker says fake, and the derived fake-clock image
#     of the new application image is built after the retarget);
#   - the services keep the deployment's debug-logging setting: the caller's
#     PARISHKIT_DEBUG_LOGGING (the VM half exports the deployment record's)
#     instead of Production's unconditional 0;
#   - the public origin is probed through Caddy's own CA, by the Server
#     header, since before the wizard the application answers 503;
#   - for BG-12's rehearsal, the caller may choose the modeled SMTP latency
#     (PARISHKIT_LOCAL_SMTP_LATENCY_MS, milliseconds) the retarget renders;
#     unset or "keep" carries the current value over. A rollback never
#     renders the latency (the previous release may not know the setting,
#     and its loader would refuse it after web had stopped). Production mode
#     never reads the variable;
#   - the caller may choose which ParishSoft pk-local reads (#1399):
#     PARISHKIT_LOCAL_PARISHSOFT=real|fake, unset or "keep" carrying the
#     current choice over. Like the latency, a rollback never renders the
#     real API (it falls back to the fake), and Production mode never reads
#     the variable;
#   - census publication (#1884) is rendered on while pk-local reads the
#     fake ParishSoft, the only one it may write to, and off with the real
#     API (the loader refuses it there). A rollback never renders it: a
#     release before #1884 refuses it in the local profile;
#   - the caller may set the forced mail redirect (#1399):
#     PARISHKIT_LOCAL_MAIL_REDIRECT=ADDRESS|off, unset or "keep" carrying the
#     current one over. A rollback never renders it: the previous release
#     may not know it, and without it a real Workspace key is refused, so
#     the rollback fails closed. Production mode never reads the variable.
#
# In both modes the export download window (#1398) is carried over, and
# PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES (15-240) changes it.
# A rollback by hand never passes it on, for the same reason as the latency: it
# is 60 minutes there unless the deployment YAML sets it.
#
# An upgrade carries the bulk send batch (`bulk_send_batch`, #2520) over
# when it is not the default 20. The bulk Family send is the only path since
# #2520, so there is no switch to carry; a v1.33.0 deployment with the switch
# off moves to the bulk path by a normal upgrade. A rollback by hand passes no
# bulk variable at all and renders the previous release's own default.
#
# In both modes, the release that converts sign-in rules to users (#952)
# needs the offline conversion between two migrations (operations
# specification, "Users upgrade from sign-in rules"). The operator supplies
# it through four variables, all or none, on an upgrade only:
# STEWARDSHIP_USERS_OPERATION (a new UUID; the same one resumes an
# interrupted run), STEWARDSHIP_USERS_OPERATOR and STEWARDSHIP_USERS_REASON
# (who and why, recorded on the conversion) and
# STEWARDSHIP_USERS_ADMINISTRATORS (the comma-separated Administrators the
# preview lists, which the conversion must keep). With them, step 4 migrates
# to the users upgrade's base, applies the grants, prints the preview,
# converts, and only then migrates the rest and applies the grants again.
# Without them, a release that needs the conversion stops at its migration
# (the swap refuses an unconverted configuration) with the maintenance page
# up, and the run is repeated with them. A repeat after a base migration
# that stopped partway reuses the first run's backup (step 1). No address
# is ever written here.
#
# Run by the updater (#3216; the ParishKit host-tooling specification,
# HT-R-047, which holds the progress file's contract): the updater sets
# PARISHKIT_UPDATE_RUN_ID, its run ID, and PARISHKIT_UPDATE_PROGRESS_FILE, the
# absolute path of a file that does not exist yet. Both are its alone: without
# the run ID nothing below that asks `under_update` does anything, and the
# second variable is never read. With it, and only then, this script
#   - writes its progress to that file, each line on disk before the step it
#     announces (`announce`);
#   - pulls nothing, and refuses an image that is not on the host;
#   - asks for the public address at the local proxy, not through DNS;
#   - neither stops nor starts the scheduler, which the updater stopped;
#   - prints no command that starts services: the updater says what to do;
#   - starts no background service before web is healthy, and stops a web
#     that is not, so that the maintenance page shows;
#   - gives the backup and its off-site copy one limit of 45 minutes;
#   - keeps a shell waiting beside it until its last call has ended;
#   - ends in every phase once its output has no reader (#4086);
#   - in a rollback, carries the export download window and the bulk send
#     batch over (#4082);
#   - in a rollback, goes on without its backup's off-site copy (#4116), once
#     that backup is proved whole on this server: the updater goes back only
#     from an update that stopped web, so whose own backup was copied;
#   - leaves the updater's state and locks to the updater (next).
#
# Under the updater alone, MODE may also be `check` (#3664): an upgrade's last
# checks again (step 6, "Checking"), for a change that failed only there. It
# refuses if web does not run, skips everything from step 1 to the start of the
# services, and so stops, starts and changes nothing; all it runs besides is
# the source check's one-off containers. It refuses too where all but those
# checks may not be done (`caddy_as_rendered`). Otherwise it is an upgrade's
# run, its log and its progress file included.
#
# For a site that is down already while the server's internet connection is
# bad (#4023; operations specification, "Production upgrades"), a person may
# set STEWARDSHIP_WITHOUT_INTERNET=1. The run then fetches nothing and refuses
# an image that is not on the host, asks for the public address at the local
# proxy, holds the off-site copy lock from the start, and goes on once its own
# backup is proved whole on this server (`backup_is_here`), saying that the
# off-site copy is still to come. It refuses while web runs. A run that finds
# web stopped and fails for want of the internet names it.
#
# On a server with the updater's state, and only there, a run the updater did
# not start refuses an upgrade unless STEWARDSHIP_BESIDE_UPDATER=1, and
# otherwise takes the updater's locks first (#3550; HT-R-033; `updater_hold`).

set -euo pipefail
# shellcheck disable=SC2034 # REPO is validated by the laptop half; kept for the fixed argument order
repo=$1 image=$2 root=$3 project=$4 yaml=$5 uuid=$6 schema_change=$7 mode=$8
profile=${9:-production}
build=${10-}
case "$profile" in
    production) ;;
    local) [ -n "$build" ] || { echo "local mode needs the packed checkout directory; refusing." >&2; exit 2; } ;;
    *) echo "usage: $0 REPO IMAGE ROOT PROJECT YAML UUID SCHEMA_CHANGE MODE [local BUILD]" >&2; exit 2 ;;
esac
[ "$profile" = production ] || [ -z "${PARISHKIT_UPDATE_RUN_ID+set}" ] ||
    { echo "the updater runs only the production profile; refusing." >&2; exit 2; }
# STEWARDSHIP_LOG_DIR lets the tests run this half without /var/log. ssh
# does not forward environment variables by default, so a real run logs
# under /var/log unless the operator deliberately set it on the host.
logdir=${STEWARDSHIP_LOG_DIR:-/var/log}
# The last checks alone (header), else an upgrade like any other.
checks_only=0
if [ "$mode" = check ]; then
    [ -n "${PARISHKIT_UPDATE_RUN_ID-}" ] ||
        { echo "only the updater runs the last checks alone; refusing." >&2; exit 2; }
    checks_only=1 mode=upgrade
fi
log=$logdir/stewardship-$mode-$(date -u +%Y%m%dT%H%M%SZ).log
# Run by hand, a connection that breaks while the site is down must not end the
# run (#4086). So where this server's `tee` has -p (it is asked: GNU's and
# uutils' have it, a Mac's has not) the log's tee goes on without a reader, and
# a `cat` behind it shows the output. That one dies at the first line after the
# break, as the tee itself does otherwise, and `step` then decides (`unwatched`).
# Under the updater nothing of this: its pipe and its signals end the run.
view_pid=""
if [ -z "${PARISHKIT_UPDATE_RUN_ID+set}" ] && tee -p </dev/null >/dev/null 2>&1; then
    exec 11> >(exec cat)
    view_pid=$!
    exec > >(exec tee -p -a "$log" >&11 11>&-) 2>&1
    tee_pid=$!
    exec 11>&-
else
    exec > >(tee -a "$log") 2>&1
    tee_pid=$!
fi
# The log, reachable from inside a pipeline whose output is filtered.
exec 3>&2
echo "Log: $log"

# What a failure means depends on how far the run got: before web stops,
# the current release is put back as it was; with web stopped but nothing
# retargeted yet, every service is simply started again; after the retarget,
# the maintenance page stays up until the run is repeated or the other
# direction is taken (runbook, step 6 and Rollback).
phase=prepare
resumed=0
# A site that is down and a bad internet connection (header): whether the
# person set the variable, whether the run is at, or failed in, a step that
# needs the internet, and whether its backup has no off-site copy yet.
without_internet=0
stuck_on_internet=0
copy_missing=0
# By hand: the online services that did not run although web did (step 1).
idle=()
# The background services that kept restarting when step 1 stopped them (#4091).
looping=""
# Whether this run has started web (step 6): it may then run, though unhealthy.
web_tried=0
# Where the last lines send whoever rolls back a run that left web down.
roll_back="runbook, Rollback"
# What those lines say of a web that started healthy.
web_now="is serving"
work=$(mktemp -d)

# Under the updater (header): the run ID makes `under_update` 1. Set but empty
# is a fault of the updater's, refused by `start_progress`, never an ordinary
# run, which would pull.
under_update=0
[ -z "${PARISHKIT_UPDATE_RUN_ID+set}" ] || under_update=1
if [ "$under_update" = 1 ]; then
    # The updater's lock holder keeps the locks until nothing in its process
    # group runs (R-LCK-8), but each call's `timeout` leads a group of its own,
    # so it would not see a call that goes on once this script is killed
    # (#3561). This shell, in the holder's group, waits for them all: every
    # command started from here on inherits descriptor 7, and the `read` ends
    # with the last one that has it. So never close 7 for a command. It waits
    # through a signal to the group, as the clean-up's calls do, and keeps
    # nothing of the log's, whose tee would otherwise wait for it.
    exec 7> >(
        trap : HUP INT TERM
        exec >/dev/null 2>&1 3>&-
        while read -r _ || [ "$?" -gt 128 ]; do :; done
    )
fi
# The contract of the progress file (HT-R-047). The updater reads this line
# from its copy of the script before it runs it: a number, alone on its line.
progress_contract=1
# Empty until the file exists, in every other run, and again once a line could
# not be written: the functions below then do nothing.
progress_file=""
# One small file flushed to disk, behind whatever the disk still has to write.
progress_limit=120
# Whether `finish` could not start again something this run had stopped.
undo_failed=0
progress() {
    # progress LINE: append LINE to the progress file and flush it to disk.
    # Returns 1 when that failed. Nothing is written after a failure, so the
    # file never has a gap or a line after a torn one, and no `outcome=` line
    # tells its reader that a line may be missing.
    [ -n "$progress_file" ] || return 0
    if printf '%s\n' "$1" 2>/dev/null >>"$progress_file" &&
        limited "$progress_limit" "flushing the progress file to disk" sync "$progress_file"; then
        return 0
    fi
    echo "Could not write '$1' to the progress file $progress_file." >&2
    progress_file=""
    return 1
}
announce() {
    # announce LINE: `progress` for a line that names the next act, called
    # before `phase` moves on (but after it for phase=online, which states a
    # fact). A line that cannot be written ends the run while all it stopped
    # can be started again, and never from the retarget on (phase offline),
    # where stopping would only leave the site down.
    progress "$1" && return 0
    case "$phase" in
        offline | online) echo "    the run goes on; nothing more is written there." >&2 ;;
        *) echo "Stopping before the next step; nothing was retargeted." >&2; exit 1 ;;
    esac
}
report_outcome() {
    # The last lines, from `finish` with the run's exit status RC: what it
    # started again, then how the run ended (HT-R-035's outcomes). A run that
    # found web down (`resumed`) is never `abandoned`: nothing is started.
    local outcome=failed
    case "$1:$phase:$resumed" in
        0:*) outcome="done" ;;
        *:prepare:0) outcome=abandoned ;;
        *:background:0 | *:stopped:0)
            if [ "$undo_failed" = 0 ]; then
                progress undone=yes || true
                outcome=abandoned
            fi ;;
    esac
    progress "outcome=$outcome" || true
}
stop_unseen_web() {
    # Under the updater, a run that fails before web was seen healthy leaves
    # the maintenance page up, not a web that does not work. Stopping a web
    # that never started does nothing.
    [ "$under_update" = 1 ] || return 0
    echo "==> Stopping web if it runs: it was not seen healthy, and the maintenance page must show."
    compose_quiet "$stop_limit" "stopping web, not seen healthy" stop web ||
        echo "    that failed: if web runs, the site may show errors, not the maintenance page." >&2
}
told=()
tell() {
    # tell LINE: print a line of the clean-up, which `finish` then looks for
    # in the log.
    echo "$1"
    told+=("$1")
}
without_looping() {
    # without_looping SERVICE...: those that did not keep restarting, one a line.
    local service
    for service in "$@"; do
        [[ " $looping " == *" $service "* ]] || echo "$service"
    done
}
start_looping() {
    # The clean-up starts each service that kept restarting again as it was, and
    # without a wait: it may never be healthy.
    [ -n "$looping" ] || return 0
    # shellcheck disable=SC2086 # one service name per word
    if compose_quiet "$query_limit" "starting what kept restarting" start $looping; then
        tell "==> Kept restarting before this run, and started again: $looping."
    else
        undo_failed=1
        tell "==> Kept restarting before this run, and NOT started again: $looping."
    fi
}
start_again() {
    # start_again WHAT SERVICE...: the clean-up starts again what the run
    # stopped, and says last how that ended and what is left to do.
    local what=$1 service running down="" site="The site is down."
    shift
    if compose_quiet "$up_limit" "$what" up --detach --wait --wait-timeout "$wait_timeout" "$@"; then
        tell "==> Started again, on the release they ran before: $*."
        return 0
    fi
    undo_failed=1
    if running=$(limited "$query_limit" "listing the running services" "${dc[@]}" ps --services --status running); then
        for service in "$@"; do grep -qxF "$service" <<<"$running" || down+=" $service"; done
        : "${down:= none, but not all of them are healthy}"
        ! grep -qxF web <<<"$running" || site="Web runs."
    else
        down=" not known" site="Nor is it known whether web runs: Docker does not answer."
    fi
    if [ "$under_update" = 1 ]; then
        # No command here: after an earlier try that went further, services
        # are stopped on purpose, which only the updater knows (#3832, #3834).
        tell "==> NOT everything started again. Still stopped:$down. $site The scheduler, left to the updater, is stopped. Do not start anything from here: the updater's own last lines, on its screen and in /var/log/parishkit/stewardship-update.log, say what to do."
        return 0
    fi
    tell "==> NOT everything started again. Still stopped:$down. $site Once \`docker ps\` answers: ${dc[*]} up --detach --wait $*"
}
finish() {
    rc=$?
    # Nothing cuts this clean-up short, which would leave services stopped: a
    # first signal during it is caught and only noted (PS-R-016), and a line
    # that cannot be printed, its reader gone with that signal, does not end
    # it. Each limit of a call here counts towards the updater's grace: add a
    # new one to test_no_call_of_the_host_half_outlasts_the_updaters_grace.
    trap 'echo "    a signal came during the clean-up, which goes on" >>"$log"' HUP INT TERM
    trap : PIPE
    set +e
    # Output back to the log first: bash runs a trap, and an exit, inside
    # the call it interrupted with that call's redirections in place, so
    # after a signal during `oneoff ... >/dev/null` these lines would
    # otherwise be lost. Through the tee (fd 3, its copy of the tee pipe)
    # while it runs; once a dropped ssh session has ended it (SIGPIPE),
    # straight to the file, so the restarts below, whose signals are no
    # longer ignored, do not die writing to its pipe. fd 3 is the file from
    # here on, since the tee may still die: `limited` records a restart's
    # expired limit there (PS-R-014).
    if [ "${output_gone-0}" = 0 ] && kill -0 "$tee_pid" 2>/dev/null; then
        exec >&3 2>&3 || true
    else
        exec >>"$log" 2>&1 || true
    fi
    exec 3>>"$log"
    if [ "$rc" -ne 0 ]; then
        # Before the lines that say how the site is left, which stay the last.
        [ "$copy_missing" = 0 ] || tell "$copy_note"
        if [ "$stuck_on_internet$resumed$under_update$profile" = 110production ]; then
            tell "==> If this server's internet connection is the cause and will not be back soon, run"
            tell "    the same command again with STEWARDSHIP_WITHOUT_INTERNET=1 set. It uses only what"
            tell "    is on this server, where this release must be already ($runbook,"
            tell "    \"A site that is down while the internet is bad\")."
        fi
        case "$phase:${#idle[@]}" in
            prepare:0 | background:0) ;;
            prepare:* | background:*)
                tell "==> Not running since before this run: ${idle[*]}. Email and alerts may wait for them."
                tell "    If nobody stopped them on purpose, start them: ${dc[*]} up --detach --wait ${idle[*]}" ;;
        esac
        case "$phase" in
            prepare) tell "==> Failed before anything stopped; nothing changed." ;;
            background | stopped) if [ "$resumed" = 1 ]; then
                # Web was already down when this run began (below): the
                # database may be in a state the services refuse, so nothing
                # is started and the maintenance page stays up.
                tell "==> Failed before the retarget, with web already stopped when this run began:"
                tell "    nothing is started; caddy serves the maintenance page. Re-run with the same"
                tell "    digest (with the STEWARDSHIP_USERS_* variables if the release notes announce"
                tell "    the users upgrade)$beside_again, or roll back ($roll_back)."
            elif [ "$phase${background:-${looping:-none}}$under_update" = backgroundnone0 ]; then
                tell "==> Failed before web stopped; no background service ran, so none is started."
            elif [ "$phase" = background ]; then
                tell "==> Failed before web stopped; restarting the background services."
                restart_background
            else
                # Nothing was retargeted, so the current release's documents
                # are intact: start every online service of the file again,
                # including any that restarted meanwhile and was stopped too.
                tell "==> Failed with web stopped but nothing retargeted; starting everything again."
                start_looping
                # shellcheck disable=SC2046 # one service name per word
                start_again "starting every online service again" $(without_looping "${wanted[@]}")
            fi ;;
            online)
                tell "==> Failed after web started healthy: $image $web_now."
                if [ "$mode" = rollback ]; then
                    tell "    Fix forward with a corrected release (runbook, Rollback)."
                else
                    tell "    Fix forward or roll back (runbook, Rollback)."
                fi
                [ -z "$updater_next" ] || tell "$updater_next" ;;
            offline)
                stop_unseen_web
                if [ "$web_tried$under_update" = 10 ]; then
                    tell "==> Failed: web was started, but was not seen healthy. If visitors see errors and not"
                    tell "    the maintenance page, stop it: ${dc[*]} stop web"
                else
                    tell "==> Failed with web stopped: caddy serves the maintenance page."
                fi
                if [ "$mode" = rollback ]; then
                    tell "    Re-run the rollback with the same digest, or upgrade again; if retarget-image"
                    tell "    refused, see the runbook's Rollback section (a field the newer release added)."
                else
                    tell "    Re-run with the same digest$beside_again, or roll back ($roll_back)."
                fi ;;
        esac
    fi
    report_outcome "$rc"
    # Only now: the restarts above write their output there.
    rm -rf "$work"
    # Let tee flush the last lines before ssh exits. Closing these lets it
    # end, except after an exit inside a redirected call: bash then still
    # holds the copy of the pipe it keeps to restore when that call returns,
    # so the tee ends only once this shell has. It is given at most 5 s, and
    # waited for only once it has ended (a wait would never return). Its
    # number came straight from $!, and kill -0 sends no signal. Closing 7 lets
    # the shell that waits for the calls end meanwhile (under the updater).
    # The `cat` that shows the output, where there is one, ends after the tee.
    exec >&- 2>&- 3>&- 7>&-
    tries=0
    while kill -0 "$tee_pid" 2>/dev/null || kill -0 "${view_pid:-$tee_pid}" 2>/dev/null; do
        [ "$tries" -lt 50 ] || exit "$rc"
        sleep 0.1
        tries=$((tries + 1))
    done
    wait "$tee_pid" 2>/dev/null || true
    # A dropped session's tee dies before it writes a line to the file. `cat`,
    # since after a failed write bash's own echo may print the line twice.
    for line in ${told[@]+"${told[@]}"}; do
        grep -qxF -- "$line" "$log" || cat <<<"$line" >>"$log"
    done
    exit "$rc"
}
trap finish EXIT
# The background call the run is waiting for (its $!, read straight into
# this variable): a one-off's client, or the release pull. Empty otherwise.
job=""
NEWLINE='
'
job_running() {
    # job_running PID: whether PID, a $! of this shell, is still one of its
    # running jobs, so not yet reaped and still the process it started
    # (PS-R-009 as the process-safety spec's shell scripts section defines
    # "unreaped" for a shell): one whole line of `jobs -rp`, which is only
    # compared with PID, never used as a process ID (PS-R-006). A job may
    # still end and be reaped between this check and a signal: the spec's
    # shell reaping window, an allowed risk. A process substitution, such as
    # the run log's tee, is never a job, so it is never signalled or waited
    # for here (a wait for the tee would not return).
    case ${1-} in
        '' | *[!0123456789]*) return 1 ;;
    esac
    case $NEWLINE$(jobs -rp)$NEWLINE in
        *"$NEWLINE$1$NEWLINE"*) return 0 ;;
    esac
    return 1
}
stop_job() {
    # Stop the background call (`job`), if it still runs: TERM, up to 5 s
    # for it to end, KILL if it has not, then wait for it (PS-R-013,
    # PS-R-015), checking just before each signal that it still runs. A
    # job that has ended was reaped as it ended.
    #
    # A one-off's job is GNU `timeout`, which makes itself the leader of
    # its own process group (its group ID is its PID) and relays TERM to
    # that group, but a KILL sent to it reaches only itself: the `docker
    # compose run` client, if it ignored TERM, would be left behind holding
    # the log's pipe (fd 3), so the tee and the ssh session would stay open
    # until it ended on its own. So the KILL goes to the group whose ID is
    # the job's PID, which job_running has just confirmed is our running
    # job (PS-R-006, PS-R-009). The grace is not lengthened past timeout's
    # --kill-after instead: that would hold an interrupted run 30 s or
    # more. A job that leads no group (the release pull, or a `timeout`
    # that has not yet made its group) has no group of that ID: only the
    # job itself or this shell could have made one, and the ID cannot be
    # reused while the job is unreaped. That kill then fails and the job
    # alone is sent KILL.
    local pid=$job tries=0
    job=""
    job_running "$pid" || return 0
    kill -s TERM "$pid" 2>/dev/null || true
    while [ "$tries" -lt 50 ] && job_running "$pid"; do
        sleep 0.1
        tries=$((tries + 1))
    done
    if job_running "$pid"; then
        echo "    the background call $pid did not end within 5s of TERM; sent KILL"
        kill -s KILL -- "-$pid" 2>/dev/null || kill -s KILL "$pid" 2>/dev/null || true
    fi
    wait "$pid" 2>/dev/null || true
}
# The program that ends a call at its limit: GNU's timeout. Where `timeout` is
# uutils' (Ubuntu 26.04), GNU's is `gnutimeout`: the KILL of uutils' reaches
# only its own child, so what that started may go on, and $(...) would wait
# for it past the limit (#3563). Everywhere else this is plain `timeout`.
timeout_cmd=$(command -v gnutimeout || echo timeout)
# Time limits for the Docker and Compose calls (PS-R-012). Each is far above
# what its call takes on a slow host: a limit only ends a call that hangs,
# and a deploy must never be killed while it is merely slow. A call past its
# limit gets TERM, then KILL 30 s later (GNU timeout, PS-R-013), and its
# kill is logged (`limited`, below; PS-R-014).
#
# A question to Docker or Compose (ls, ps, config, inspect, kill, rm) or to
# PostgreSQL in the running postgres service (a read-only catalog query, a
# health probe): about a second each, so a minute means the daemon or the
# database is stuck.
query_limit=60
# The upgrade check itself, a read of the catalog that takes seconds; the
# hba check's render in the image has the same 300 s.
check_limit=300
# One short command in the target image, in a container of its own:
# collect-static, the upgrade check's rendering and retarget-image take
# seconds to a minute, even with a cold image on a loaded host.
render_limit=600
# The release pull: a few hundred MB, minutes on a slow line. Nothing has
# stopped yet, and a repeat resumes the layers already fetched, so an hour
# costs nothing but the wait.
pull_limit=3600
# Compose's own wait for health in `up --wait` (--wait-timeout): a service
# is checked every 2 s during its 120 s start period, then once a minute,
# and three failed checks mark it unhealthy, about 5 minutes in all
# (runtime_topology.PYTHON_HEALTHCHECK); 15 minutes is three times that.
wait_timeout=900
# A Compose stop, and an `up`, which may first stop a running container it
# recreates: each service gets its stop grace (runtime_budget's
# drain_seconds, at most 1800 s) before Docker kills it, then 300 s for a
# loaded daemon. An `up` then also waits up to wait_timeout for health.
stop_limit=$((1800 + 300))
up_limit=$((stop_limit + wait_timeout))
# A backup run, the pre-upgrade backup. It
# must outlast backup.BACKUP_RUN_MIN_OUTER_SECONDS (9075 s: the scheduled
# backup lock wait 1800, DUMP_SECONDS 7200, the dump's stop grace 10 and
# reap 5, and two stream waits of 30; #2671 step 7), so that the backup's
# own stop and its record come first (PS-R-013), plus 600 s for its files
# step and manifest. This file is shipped alone and cannot read that
# constant: keep the two in step.
backup_limit=$((9075 + 600))
# The off-site uploader's run: its wait for the copy lock, the four-hour copy
# budget and a margin.
copy_wait=1800
uploader_limit=$((copy_wait + 4 * 3600 + 600))
# Reading a backup set once to check it (`backup_is_here`): seconds for a
# parish's, so half an hour means a disk that hangs.
verify_limit=1800
# The wait for the copy lock of a run without the internet, whose site is down.
offline_copy_wait=120
# The copy's limit where the updater goes back (#4116), the site being down: two
# of the uploader's longest waits for a stalled upload (backup_drive's
# UPLOAD_SECONDS, five minutes), so that one stall does not lose the copy. It is
# part of copy_window.
back_copy_limit=600
# Under the updater, one limit for the backup, its off-site copy and the waits
# for the copy lock, counted from the backup's start: the background services
# are stopped meanwhile, and the window is short. It is below the backup's own
# limit, so a backup that reaches it is killed and its container removed: a
# recorded exception (operations specification, at
# BACKUP_RUN_MIN_OUTER_SECONDS).
copy_window=2700
copy_began=""
share_copy_window() {
    # Cut the limits above to what is left of copy_window, at least a second
    # (0 would mean no limit to `timeout`). The wait for the copy lock ends
    # half a minute earlier, so that a copy still running is reported as one
    # and not as a kill. A clock set back gives no more than the whole window.
    [ "$under_update" = 1 ] || return 0
    local now left
    now=$(date -u +%s)
    [ -n "$copy_began" ] || copy_began=$now
    left=$((copy_window - (now - copy_began)))
    [ "$left" -le "$copy_window" ] || left=$copy_window
    [ "$left" -ge 1 ] || left=1
    backup_limit=$left uploader_limit=$left
    [ "$copy_wait" -le $((left - 30)) ] || copy_wait=$((left > 31 ? left - 30 : 1))
}
limited() {
    # limited SECONDS WHAT COMMAND...: run COMMAND under GNU timeout
    # (TERM at SECONDS, KILL 30 s later) and return its status. It runs as
    # a background job this shell waits for, so a signal's trap runs at once
    # and stops it (stop_job, PS-R-016); its standard input is this
    # function's (a background job's would be /dev/null), and the copy
    # lock's descriptors stay with this shell. An expired limit (124, or
    # 137 at the limit) is logged on fd 3, the run's log, with what ran, the
    # limit and the elapsed time (PS-R-014), and the one-off container a
    # caller named in `oneoff_name` is killed and removed by that name,
    # since killing its client leaves it running.
    # `without_locks`, here and in every timed call, is `updater_hold`'s.
    #
    # The call becomes `job` only when the run is waiting for no other: a
    # signal's trap calls this through stop_oneoff while `job` still holds
    # the call the signal interrupted, which stop_job must find next. The
    # trap's own call is then waited for through $! alone (no other job
    # starts meanwhile), and nothing signals it but its limit: later
    # signals do nothing during the cleanup. `job` is only ever set from $!
    # or emptied, never put back from a copy (PS-R-006; the scan in
    # tests/stewardship/test_ops_pid_checks.py holds it to that). A later
    # signal, caught by a no-op during the cleanup, ends `wait` early while
    # the call runs on, so the wait is repeated until the call has ended.
    local limit=$1 what=$2 started rc=0 elapsed nested=0
    shift 2
    [ -z "${job-}" ] || nested=1
    started=$(date -u +%s)
    "$timeout_cmd" --kill-after=30 "$limit" ${without_locks[@]+"${without_locks[@]}"} "$@" <&0 8<&- 9<&- &
    [ "$nested" = 1 ] || job=$!
    wait "$!" || rc=$?
    while job_running "$!"; do
        rc=0
        wait "$!" || rc=$?
    done
    if [ "$rc" -gt 128 ]; then
        # A signal's, if it came as the call ended: the shell kept the call's.
        rc=0
        wait "$!" || rc=$?
    fi
    [ "$nested" = 1 ] || job=""
    elapsed=$(( $(date -u +%s) - started ))
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ "$elapsed" -ge "$limit" ]; }; then
        echo "TIMEOUT: $what killed after ${elapsed}s (limit ${limit}s)" >&3
        [ -z "${oneoff_name-}" ] || stop_oneoff "time limit" >&3
    fi
    return "$rc"
}
# The one-off container that runs, by name; empty when none does.
oneoff_name=""
stop_oneoff() {
    # stop_oneoff WHY: kill and remove the running one-off container, if
    # there is one, saying so. Its `docker compose run` client ends with it;
    # a signal's trap then stops the client too (stop_job).
    local name=$oneoff_name
    [ -n "$name" ] || return 0
    oneoff_name=""
    limited "$query_limit" "killing the one-off container $name" docker kill "$name" >/dev/null 2>&1 || true
    if limited "$query_limit" "removing the one-off container $name" docker rm --force "$name" >/dev/null 2>&1; then
        echo "    one-off container $name killed and removed ($1)"
    else
        echo "    one-off container $name was already gone, or could not be removed ($1): look with \`docker ps\` before a repeat"
    fi
}
# A signal (Ctrl-C or kill on the host, HUP from a terminal that closes; SIGPIPE
# once a dropped ssh session has ended a tee without -p) ends the run like a
# failure, in every phase, but first kills
# and removes the one-off container a step-4 command left running (`oneoff`
# below): stopping the `docker compose run` client alone leaves it running.
# Then it stops the background call the run was waiting for (`job`: a
# one-off's client or the release pull), TERM before KILL, and waits for it
# (stop_job). Its lines go straight to the log file, since the terminal may
# be gone.
interrupted() {
    # interrupted NAME NUMBER: the trap of one signal; exits 128+NUMBER.
    # Later signals are caught and do nothing, never ignored, so the
    # cleanup's children (docker kill, finish's restarts) start with every
    # signal at its default (PS-R-003, PS-R-016).
    trap : INT TERM HUP PIPE
    # SIGPIPE here means the log's tee has gone (finish then writes to the
    # file directly).
    [ "$1" != PIPE ] || output_gone=1
    # fd 3 goes to the file as well: `limited` records an expired limit of
    # stop_oneoff's docker kill or rm there, and the tee may be gone.
    {
        echo "INTERRUPTED: SIG$1 received in phase $phase"
        stop_oneoff "SIG$1"
        stop_job
    } >>"$log" 2>&1 3>&1
    exit $((128 + $2))
}
trap 'interrupted INT 2' INT
trap 'interrupted TERM 15' TERM
trap 'interrupted HUP 1' HUP
trap 'interrupted PIPE 13' PIPE
# A signal that was ignored when this script started (under nohup, or as a
# background job of a non-interactive shell) cannot be trapped, so it could
# never stop the run cleanly; refuse instead (the process-safety spec's
# shell scripts section). bash then lists no trap of ours for it. The list
# goes to a file, not $(...), which is a subshell. An ignored CHLD would be
# inherited by every child (PS-R-003). PIPE is not checked: the spec does
# not ask it, and with it ignored a write to a dropped session fails
# instead of signalling.
trap : CHLD
for signal_name in HUP INT TERM CHLD; do
    trap -p "$signal_name" >"$work/trap"
    read -r trap_line <"$work/trap" || trap_line=""
    case $trap_line in
        # bash in POSIX mode lists the signal without its SIG prefix.
        "trap -- 'interrupted $signal_name "* | "trap -- ':' "*) ;;
        *)
            trap - CHLD
            echo "SIG$signal_name was ignored when this script started, so the run could not be" >&2
            echo "stopped cleanly; start it without SIG$signal_name ignored. Refusing." >&2
            exit 2 ;;
    esac
done
trap - CHLD

# The generated Compose files pass this through to every application service.
# Production starts every service with debug logging off; local mode keeps
# the deployment's own setting, which the VM half exported before running
# this script. `debug` is what the final checks expect in every container.
if [ "$profile" = local ]; then
    export PARISHKIT_DEBUG_LOGGING=${PARISHKIT_DEBUG_LOGGING:-0}
else
    export PARISHKIT_DEBUG_LOGGING=0
fi
debug=$PARISHKIT_DEBUG_LOGGING
services="$root/config/services"
clock_dir="$root/run/local/clock"
clock=real
if [ "$profile" = local ]; then
    # Local mode acts only on the local environment's deployment: the marker
    # the operator script writes after provisioning, the LOCAL profile in the
    # deployment YAML, and an image tag of the LOCAL pattern that was built
    # inside the VM already (specification, "Operator script" and "Fake
    # clock"). All of it is refused before anything is read or stopped.
    [ -f "$root/.parishkit-local" ] ||
        { echo "$root does not carry the local marker $root/.parishkit-local; refusing local mode." >&2; exit 1; }
    grep -qE '^[[:space:]]*profile:[[:space:]]*local[[:space:]]*$' "$yaml" 2>/dev/null ||
        { echo "$yaml does not say 'profile: local'; refusing local mode." >&2; exit 1; }
    [[ $image =~ ^parishkit-stewardship-local:[0-9a-f]{40}(-dirty)?-[0-9]+$ ]] ||
        { echo "$image is not a LOCAL image tag (parishkit-stewardship-local:<commit>[-dirty]-<epoch>); refusing." >&2; exit 1; }
    limited "$query_limit" "inspecting $image" docker image inspect "$image" >/dev/null 2>&1 ||
        { echo "The image $image is not in the VM; build it first (the operator script does). Refusing." >&2; exit 1; }
    # The persisted clock mode, as every command of the VM half reads it: a
    # missing or unknown marker is an error, not a default.
    clock=$(cat "$clock_dir/mode" 2>/dev/null || echo missing)
    case "$clock" in
        fake|normal) ;;
        *) echo "The clock-mode marker $clock_dir/mode says '$clock'; expected fake or normal. Refusing." >&2; exit 1 ;;
    esac
fi
# shellcheck disable=SC2054 # the tmpfs options are one comma-separated word
isolated=(docker run --rm --init --network none --user 10001:10001 --read-only
    --cap-drop ALL --security-opt no-new-privileges:true
    --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777)
# Under the updater no `docker run` may pull.
no_pull=()
[ "$under_update" = 0 ] || no_pull=(--pull never)
isolated+=(${no_pull[@]+"${no_pull[@]}"})
runbook=docs/guides/stewardship-deployment-runbook.md

began=$(date -u +%s)
last=$began
unwatched() {
    # Whether the output has lost its reader (`view_pid`, a $! of this shell, at
    # the top). kill -0 sends no signal.
    [ -n "$view_pid" ] && ! kill -0 "$view_pid" 2>/dev/null
}
last_look() {
    # last_look LINE: the `cat` finds out only at a line after the break: give
    # it one, and a moment, before a step that must not go on unseen.
    [ -z "$view_pid" ] || { echo "$1"; sleep 0.5; }
}
step() {
    # Timestamp each step and say how long the previous one took.
    #
    # And once nobody sees the output any more: before the retarget, end here.
    # The clean-up then leaves the site up, as it was, and whoever pressed
    # Ctrl-C at another computer (which looks the same from here) meant that; a
    # run nobody watches must not take the site down. With the site down for
    # good unless the run ends well (from the retarget on, or since before the
    # run), go on.
    if unwatched; then
        case "$phase:$resumed" in
            offline:* | online:* | *:1)
                view_pid=""
                echo "    the connection that showed this output is gone; the run goes on, and this log has the rest" ;;
            *)
                echo "The connection that showed this output is gone, and nothing was retargeted: ending the run." >&2
                exit 141 ;;
        esac
    fi
    now=$(date -u +%s)
    echo "==> $(date -u +%H:%M:%S) (+$((now - last))s) $*"
    last=$now
}
quiet() {
    # Compose progress lines add nothing to an upgrade log.
    grep -vE ' (Creat|Start|Stop|Wait|Running|Healthy|Recreat)' || true
}
compose_quiet() {
    # compose_quiet SECONDS WHAT ARGS...: `docker compose ARGS` for this
    # project (`dc`) under `limited`, then its output (both streams) through
    # `quiet`, and its status. The output goes through a file rather than a
    # pipe: a pipeline would run the call in a subshell, which a signal's
    # trap could neither interrupt at once nor stop.
    local limit=$1 what=$2 rc=0
    shift 2
    limited "$limit" "$what" "${dc[@]}" "$@" >"$work/compose.out" 2>&1 || rc=$?
    quiet <"$work/compose.out"
    return "$rc"
}
# Each one-off container `oneoff` starts is named after this run and its
# step, so a kill can reach the container itself by name.
oneoff_prefix="$project-$mode-$(date -u +%Y%m%dT%H%M%SZ)-$$"
start_progress() {
    # Under the updater, before anything is read or asked: make the progress
    # file, new and 0600. The updater keeps its directory for itself.
    [ "$under_update" = 1 ] || return 0
    local file=${PARISHKIT_UPDATE_PROGRESS_FILE-} why=""
    if [ -z "$PARISHKIT_UPDATE_RUN_ID" ]; then
        why="PARISHKIT_UPDATE_RUN_ID is empty"
    elif ! (umask 077 && set -o noclobber && : >"$file") 2>/dev/null; then
        # noclobber opens a file that is not there with O_EXCL.
        why="could not make the progress file '$file', which must be new"
    elif ! limited "$progress_limit" "flushing the progress file's directory to disk" sync "${file%/*}"; then
        why="could not flush the progress file's directory to disk"
    fi
    [ -z "$why" ] || { echo "$why; refusing." >&2; exit 2; }
    progress_file=$file
    announce "contract=$progress_contract"
    announce phase=prepare
}
start_progress
withhold_values() {
    # Copy a failed command's output, withholding what may carry database
    # values such as addresses: a PostgreSQL DETAIL line, and each Python
    # traceback's frames and message, of which only the exception's class
    # is kept (up to a following chained traceback or ERROR: line). The
    # operator commands print only a reviewed line, an exception class and
    # a SQLSTATE; this guards whatever escapes them.
    awk '
        /^Traceback \(most recent call last\):/ {
            tb = 1; print "Traceback withheld (it may carry database values)"; next
        }
        tb == 1 && /^[ \t]/ { next }
        tb == 1 { sub(/:.*/, ""); print "Exception class: " $0; tb = 2; next }
        tb == 2 && /^(The above exception|During handling of the above exception|ERROR: )/ { tb = 0 }
        tb == 2 { next }
        /^[ \t]*DETAIL:/ { print "DETAIL withheld"; next }
        { print }
    '
}
oneoff() {
    # oneoff SECONDS WHAT STEP SERVICE [ARGS...]: `docker compose run` one
    # SERVICE container named after this run and STEP, killing it (TERM,
    # then KILL 30 s later) once SECONDS have passed. Prints the command's
    # last output line, or on a failure all of its output (into the run's
    # log too) less what may carry database values (`withhold_values`),
    # since the last line alone may be empty or a generic refusal that
    # hides the cause. The client runs in the background and
    # the shell waits for it, so a signal's trap runs at once rather than
    # after the command. On an expired limit (124, or 137 at the limit) the kill is
    # logged on fd 3, the run's log, with what ran, the limit and the
    # elapsed time, and the container is killed and removed by name, since
    # killing the client leaves it running. Returns the command's status
    # (124 or 137 after a kill), so the caller stops.
    local limit=$1 what=$2 started rc=0 elapsed
    oneoff_name=$oneoff_prefix-$3
    shift 3
    started=$(date -u +%s)
    # The copy lock's descriptors stay with this shell: a client left
    # behind by a killed shell would otherwise hold the lock until it exits.
    "$timeout_cmd" --kill-after=30 "$limit" ${without_locks[@]+"${without_locks[@]}"} \
        "${dc[@]}" run --name "$oneoff_name" --rm -T "$@" \
        </dev/null >"$work/oneoff.out" 2>&1 8<&- 9<&- &
    job=$!
    wait "$job" || rc=$?
    job=""
    elapsed=$(( $(date -u +%s) - started ))
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ "$elapsed" -ge "$limit" ]; }; then
        # Before web stops (step 1's backup and off-site copy) and once it
        # serves again, the site stays up.
        if [ "$phase" = online ] || [ "$phase" = prepare ] || [ "$phase" = background ]; then
            echo "TIMEOUT: $what killed after ${elapsed}s (limit ${limit}s). Web keeps serving." >&3
        else
            echo "TIMEOUT: $what killed after ${elapsed}s (limit ${limit}s). The maintenance page" >&3
            echo "    stays up." >&3
        fi
        stop_oneoff "time limit" >&3
    fi
    oneoff_name=""
    if [ "$rc" -eq 0 ]; then
        tail -1 "$work/oneoff.out"
    else
        echo "FAILED: $what exited with status $rc; its full output:" >&2
        withhold_values <"$work/oneoff.out" | sed 's/^/    | /' >&2
    fi
    return "$rc"
}

# BEGIN database network layout (#2111). This block is kept identical in
# tools/stewardship-upgrade-host.sh and tools/stewardship-ops/pk-restore
# (tests/stewardship/test_database_layout.py compares the two copies and
# runs it on real Docker). It reads `project`, `compose`, `dc` and `work`.
layout_limited() {
    # layout_limited SECONDS WHAT COMMAND...: run COMMAND under a time limit
    # and print its standard output. On a failure its last error lines are
    # printed too; an expired limit is logged with what ran, the limit and
    # the elapsed time. Returns the command's status.
    local limit=$1 what=$2 started rc=0
    shift 2
    started=$(date -u +%s)
    "$timeout_cmd" --kill-after=30 "$limit" ${without_locks[@]+"${without_locks[@]}"} "$@" 2>"$work/layout.err" || rc=$?
    if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
        echo "TIMEOUT: $what killed after $(( $(date -u +%s) - started ))s (limit ${limit}s)" >&2
    elif [ "$rc" -ne 0 ]; then
        echo "FAILED: $what (exit $rc):" >&2
        tail -5 "$work/layout.err" | sed 's/^/    | /' >&2
    fi
    return "$rc"
}
layout_changes() {
    # Print one line per difference between the database layout (the
    # networks and PostgreSQL's command) the Compose file renders and what
    # Docker runs; nothing when they agree.
    # Compared: every rendered network that exists (its internal flag and,
    # when its address block is rendered, its subnet and ip_range, and its
    # gateway when one is rendered: Docker reports the subnet and gateway it
    # chose for a network that renders none), and the set of networks the
    # running postgres container is on, and its command (#2625: a rendered
    # setting such as max_locks_per_transaction reaches PostgreSQL only when
    # its container is recreated, which nothing else in an upgrade or a
    # restore does). A missing or stopped postgres differs too, so a run
    # that stopped partway repeats the full stop, and so do several postgres
    # containers. A file without a postgres service compares nothing. The
    # inspections go to files, not jq's arguments, where any local user
    # could read them.
    local ids id
    jq -e '.services.postgres' "$compose" >/dev/null 2>&1 || return 0
    echo '[]' >"$work/layout-networks.json"
    echo '[]' >"$work/layout-postgres.json"
    ids=$(layout_limited 60 "listing the project's networks" docker network ls --quiet \
        --filter "label=com.docker.compose.project=$project") || return 1
    if [ -n "$ids" ]; then
        # shellcheck disable=SC2086 # one network id per word
        layout_limited 60 "inspecting the project's networks" docker network inspect $ids \
            >"$work/layout-networks.json" || return 1
    fi
    id=$(layout_limited 60 "finding postgres" docker ps --all --quiet \
        --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=postgres" \
        --filter "label=com.docker.compose.oneoff=False") || return 1
    if [ -n "$id" ]; then
        # shellcheck disable=SC2086 # one container id per word
        layout_limited 60 "inspecting postgres" docker inspect $id >"$work/layout-postgres.json" ||
            return 1
    fi
    jq -r --slurpfile have "$work/layout-networks.json" --slurpfile postgres "$work/layout-postgres.json" '
        ($have[0]) as $have | ($postgres[0]) as $postgres
        | ($have | map({key: .Labels["com.docker.compose.network"], value: .}) | from_entries) as $by_key
        | ($have | map({key: .Name, value: .Labels["com.docker.compose.network"]}) | from_entries) as $key_of
        | ((.networks // {}) | to_entries[] | select($by_key[.key] != null)
            | .key as $k | ((.value.ipam.config // [])[0] // {}) as $w
            | ($by_key[$k]) as $got | (($got.IPAM.Config // [])[0] // {}) as $g
            | [ (if $w.subnet != null and $w.subnet != ($g.Subnet // "") then "subnet" else empty end),
                (if $w.subnet != null and ($w.ip_range // "") != ($g.IPRange // "") then "ip_range" else empty end),
                (if $w.gateway != null and $w.gateway != ($g.Gateway // "") then "gateway" else empty end),
                (if (.value.internal // false) != ($got.Internal // false) then "internal" else empty end) ]
            | select(length > 0) | "network \($k) differs from the rendered one (\(join(", ")))"),
          (((.services.postgres.networks // {}) | keys | sort) as $wanted
            | if ($postgres | length) > 1 then
                "postgres has \($postgres | length) containers"
              elif ($postgres | length) == 0 or ($postgres[0].State.Running | not) then
                "postgres is not running"
              else
                ((($postgres[0].NetworkSettings.Networks // {}) | keys | map($key_of[.] // .) | sort) as $on
                  | if $on != $wanted then
                      "postgres is on \($on | join(" ")) but rendered on \($wanted | join(" "))"
                    else empty end),
                ((.services.postgres.command // null) as $command
                  | if $command != null and ($postgres[0].Config.Cmd // null) != $command then
                      "postgres runs a command other than the rendered one"
                    else empty end)
              end)
    ' "$compose"
}
layout_full_stop() {
    # The full stop for a database layout change (operations
    # specification, "Rollout" and "Rollback"): a network, or PostgreSQL's
    # command, which only a recreated container picks up. Compose can
    # neither recreate a network a running container is on ("active
    # endpoints") nor attach a stopped container to the recreated one, so
    # every container of the project but caddy is removed (never a volume:
    # every data path is a bind mount), and every network caddy is not on
    # with them. postgres and valkey then start with the rendered networks
    # and command, which must then match.
    # caddy, only on ingress and proxy, keeps serving the maintenance page.
    # A one-off container still running (a cron backup) is never killed
    # mid-copy: the full stop refuses before stopping anything, and again
    # before the networks go if one started meanwhile. Returns non-zero,
    # having said why, on any failure; repeating it is safe (and the
    # upgrade repeats it before its step 1 when postgres is not running).
    local rows busy ids removed=0 caddy caddy_networks net name changes
    layout_containers() {
        # The project's containers: id, state, service, one-off flag.
        layout_limited 60 "listing the project's containers" docker ps --all \
            --filter "label=com.docker.compose.project=$project" \
            --format '{{.ID}} {{.State}} {{.Label "com.docker.compose.service"}} {{.Label "com.docker.compose.oneoff"}}'
    }
    layout_busy() {
        # Refuse while a one-off is not finished (running, paused, restarting).
        busy=$(awk '$4 == "True" && $2 != "exited" && $2 != "created" && $2 != "dead" { print $3 }' <<<"$1" |
            sort -u | tr '\n' ' ')
        [ -z "$busy" ] && return 0
        echo "One-off containers of $project are still running (${busy% }); $2 Repeat once they finish." >&2
        return 1
    }
    rows=$(layout_containers) || return 1
    layout_busy "$rows" "postgres and valkey were not stopped." || return 1
    # Through Compose, for their own stop grace periods (PostgreSQL's
    # shutdown checkpoint); the rest stopped already or stop in a minute.
    layout_limited 600 "stopping postgres and valkey" "${dc[@]}" stop postgres valkey >/dev/null || return 1
    # Never a one-off (#3132): one listed as created, which counts as
    # finished above, may have started since.
    ids=$(awk '$3 != "caddy" && $4 != "True" { print $1 }' <<<"$rows")
    if [ -n "$ids" ]; then
        # The online services stopped already (the upgrade's steps 1 and
        # 2, pk-restore's step 1), so their own longer grace periods do
        # not matter here; this stops only what is left.
        # shellcheck disable=SC2086 # one container id per word
        layout_limited 300 "stopping the other containers" docker stop --time 60 $ids >/dev/null || return 1
    fi
    ids=$(awk '$3 != "caddy" { print $1 }' <<<"$rows")
    if [ -n "$ids" ]; then
        # Docker refuses to remove a one-off that started meanwhile; the
        # look below then says that it runs. An expired limit (124 or 137)
        # ends the full stop here.
        # shellcheck disable=SC2086
        layout_limited 120 "removing the containers" docker rm $ids >/dev/null || removed=$?
        [ "$removed" -lt 124 ] || return 1
    fi
    rows=$(layout_containers) || return 1
    layout_busy "$rows" "postgres and valkey are stopped." || return 1
    [ "$removed" -eq 0 ] || return 1
    # caddy's own networks stay, read from caddy itself so a stopped caddy
    # (pk-restore stops it) keeps them too; Compose recreates the others.
    caddy_networks=" "
    caddy=$(awk '$3 == "caddy" { print $1 }' <<<"$rows")
    for caddy in $caddy; do
        # shellcheck disable=SC2016 # a Go template, not a shell expansion
        caddy_networks+=$(layout_limited 60 "inspecting caddy" docker inspect \
            --format '{{range $name, $n := .NetworkSettings.Networks}}{{$name}} {{end}}' "$caddy") ||
            return 1
    done
    ids=$(layout_limited 60 "listing the project's networks" docker network ls --quiet \
        --filter "label=com.docker.compose.project=$project") || return 1
    for net in $ids; do
        name=$(layout_limited 60 "inspecting network $net" docker network inspect --format '{{.Name}}' "$net") ||
            return 1
        [[ $caddy_networks == *" $name "* ]] && continue
        layout_limited 60 "removing network $name" docker network rm "$net" >/dev/null || return 1
    done
    layout_limited 600 "starting postgres and valkey" "${dc[@]}" up --detach --wait postgres valkey >/dev/null ||
        return 1
    changes=$(layout_changes) || return 1
    if [ -n "$changes" ]; then
        echo "After the full stop the database layout still differs from the rendered one:" >&2
        printf '%s\n' "$changes" | sed 's/^/    /' >&2
        return 1
    fi
}
# END database network layout (#2111).

# BEGIN PostgreSQL source rules check (#2111). This block is kept identical
# in tools/stewardship-upgrade-host.sh and tools/stewardship-ops/pk-restore
# (tests/stewardship/test_database_layout.py compares the two copies and
# runs it on real Docker). It reads `compose`, `dc`, `database`, `isolated`,
# `image`, `root`, `yaml` and `work`, prints what failed on stderr, and
# leaves what to say about the site to its caller. Operations
# specification, "When PostgreSQL reads the rules": PostgreSQL reads its
# hba_file only when it starts or reloads, so after a retarget wrote the
# rendered file the rules are reloaded as the operator over the socket,
# and the hba check (rendered by the target image, run read-only) must
# answer t: the mounted path is in force, the mounted file is the rendered
# one, it parses, and it was loaded after it was written.
hba_rendered() {
    # The hba_file setting the Compose file starts PostgreSQL with, or
    # nothing when it renders none (a release before the source rules).
    jq -r '.services.postgres.command // [] | map(select(startswith("hba_file="))) | .[0] // empty' "$compose"
}
hba_sql() {
    # hba_sql SECONDS WHAT MODE [PSQL ARGS...]: psql as the operator in the
    # running postgres service under a time limit, in a read-only session
    # when MODE is read-only, with this shell's stdin as its input unless
    # the arguments give commands; prints the output. An expired limit is
    # logged on stderr (what, limit, elapsed) and fails.
    local limit=$1 what=$2 started rc=0 out
    local options=()
    [ "$3" != read-only ] || options=(-e PGOPTIONS='-c default_transaction_read_only=on')
    shift 3
    started=$(date -u +%s)
    out=$("$timeout_cmd" --kill-after=10 "$limit" ${without_locks[@]+"${without_locks[@]}"} \
        "${dc[@]}" exec -T ${options[@]+"${options[@]}"} postgres \
        psql -U pk_stewardship_operator -d "$database" -At -v ON_ERROR_STOP=1 "$@" 2>&1) || rc=$?
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $(( $(date -u +%s) - started )) -ge "$limit" ]; }; then
        echo "TIMEOUT: $what killed after $(( $(date -u +%s) - started ))s (limit ${limit}s)" >&2
    fi
    printf '%s\n' "$out"
    return "$rc"
}
hba_render() {
    # Render the hba check's query with the target image into
    # $work/hba-check.sql: offline, read-only, the root mounted read-only.
    # A time limit like every other step; an expiry is logged.
    local started rc=0
    started=$(date -u +%s)
    "$timeout_cmd" --kill-after=10 300 ${without_locks[@]+"${without_locks[@]}"} "${isolated[@]}" \
        --mount "type=bind,source=$root,target=$root,readonly" \
        --mount "type=bind,source=$yaml,target=/run/operator.yaml,readonly" \
        "$image" hba-check --config /run/operator.yaml >"$work/hba-check.sql" || rc=$?
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $(( $(date -u +%s) - started )) -ge 300 ]; }; then
        echo "TIMEOUT: rendering the hba check killed after $(( $(date -u +%s) - started ))s (limit 300s)" >&2
    fi
    return "$rc"
}
hba_answer() {
    # hba_answer SINCE: the check's answer, read-only; SINCE is the
    # PostgreSQL time the load must be later than.
    hba_sql 10 "the hba check" read-only -v since="$1" <"$work/hba-check.sql" || true
}
hba_why() {
    # hba_why ANSWER: the failed condition, in plain words.
    case "$1" in
        hba_file_not_mounted) echo "PostgreSQL does not use the mounted rules (it was not recreated with the new command)" ;;
        hba_file_differs) echo "the mounted pg_hba.conf differs from the rendered one" ;;
        hba_file_invalid) echo "pg_hba.conf has errors, so PostgreSQL keeps its previous rules" ;;
        hba_reload_pending) echo "PostgreSQL has not loaded the rules since they were last written" ;;
        *) echo "the hba check did not answer: $(head -3 <<<"$1")" ;;
    esac
}
hba_reload() {
    # Reload the rendered rules and wait until the check answers t. Sets
    # hba_since, PostgreSQL's time just before the reload, so a later
    # `hba_answer "$hba_since"` proves the same rules are still in force.
    # Prints what failed on stderr and returns 1 otherwise.
    local answer reload started elapsed=0 attempt
    # Before the reload, the file must already be the rendered one and
    # parse (pg_hba_file_rules reads the file on disk): only the load may
    # be pending, which it always is against `infinity`. A reload of a bad
    # file would keep the old rules anyway.
    answer=$(hba_answer infinity)
    if [ "$answer" != hba_reload_pending ]; then
        echo "The hba check failed: $(hba_why "$answer")." >&2
        return 1
    fi
    # The moment the load must follow, read from PostgreSQL's own clock just
    # before the signal (a LOCAL fake clock shifts both alike); the file was
    # written before it, by the retarget.
    reload=$(hba_sql 30 "the PostgreSQL configuration reload" write \
        -c "SELECT clock_timestamp()" -c "SELECT pg_reload_conf()") ||
        { echo "Could not reload PostgreSQL's configuration." >&2; return 1; }
    hba_since=$(head -1 <<<"$reload")
    # pg_reload_conf() only signals the postmaster: wait, bounded, for the
    # load to take effect, polling about once a second for at most 30
    # seconds (and at most 30 polls).
    started=$(date -u +%s)
    for attempt in $(seq 1 30); do
        answer=$(hba_answer "$hba_since")
        elapsed=$(( $(date -u +%s) - started ))
        if [ "$answer" != hba_reload_pending ] || [ "$attempt" -ge 30 ] || [ "$elapsed" -ge 30 ]; then
            break
        fi
        sleep 1
    done
    case "$answer" in
        t) echo "    the rendered source rules are in force (the reload took ${elapsed}s)" ;;
        hba_reload_pending)
            echo "TIMEOUT: the wait for the hba reload stopped after ${elapsed}s (limit 30s)" >&2
            return 1 ;;
        *)
            echo "The hba check failed: $(hba_why "$answer")." >&2
            return 1 ;;
    esac
}
# END PostgreSQL source rules check (#2111).
# BEGIN host crontab collection (#235). This block is kept identical in
# tools/stewardship-upgrade-host.sh and tools/stewardship-ops/pk-restore
# (tests/stewardship/test_database_layout.py compares the two copies).
cron_tagged() {
    # Every uncommented line of the crontabs this host's jobs live in, each
    # after `u ` (root's and SUDO_USER's crontabs: no user field) or `s `
    # (/etc/crontab and the /etc/cron.d files cron reads: a user field);
    # PK_RESTORE_CRONTAB and PK_RESTORE_CRON_DIR for tests. cron skips a
    # cron.d file whose name has anything but letters, digits, `_` and `-`
    # (a dot, as in `stewardship.bak` or `.placeholder`), so this does too.
    # Scripts in /etc/cron.{hourly,...}, anacron, `at` jobs and other
    # users' crontabs are not read. awk ends every file's last line.
    local file
    {
        {
            crontab -l -u root 2>/dev/null || true
            [ -z "${SUDO_USER:-}" ] || crontab -l -u "$SUDO_USER" 2>/dev/null || true
        } | awk '{ print "u " $0 }'
        awk '{ print "s " $0 }' "${PK_RESTORE_CRONTAB:-/etc/crontab}" 2>/dev/null || true
        for file in "${PK_RESTORE_CRON_DIR:-/etc/cron.d}"/*; do
            case ${file##*/} in *[!A-Za-z0-9_-]*) continue ;; esac
            [ ! -f "$file" ] || awk '{ print "s " $0 }' "$file" 2>/dev/null || true
        done
    } | grep -v '^. [[:space:]]*#' || true
}
cron_lines() {
    # cron_tagged's lines as the crontabs hold them.
    cron_tagged | cut -c3-
}
uploader_cron_lines() {
    # The cron lines (of cron_tagged) that run the off-site uploader, as the
    # backup runbook's "The uploader's cron line" gives it: the schedule
    # (five fields or an @keyword), the user field in /etc/crontab and
    # cron.d, then `docker compose` (docker by name or by path), compose's
    # own options, `run`, run's options, the service `backup-uploader`, and
    # nothing after it but its `upload` command and its arguments, up to a
    # redirection or the shell's `;`, `&` or `|`. A `#` starting a word
    # ends the command (the shell's comment), so a name in a trailing
    # comment is not a match; nor is any other command, wrapper or service
    # that merely contains the name, nor `--entrypoint` (another command in
    # the uploader's image). Also never a match, since the uploader would not
    # run (#235): a line with a `%` anywhere (cron ends the command there and
    # feeds the rest as input), compose's `--dry-run`, and a `run` option
    # this does not know, so that an option's value (`--network
    # backup-uploader`) is never taken for the service; a known option that
    # takes a value consumes the next word, so a service must still follow.
    # Lines are printed as the crontabs hold them.
    cron_tagged | awk '
        function docker(word) { return word == "docker" || word ~ /\/docker$/ }
        {
            line = substr($0, 3)
            if (index(line, "%")) next
            command = line
            sub(/^[ \t]+/, "", command)
            sub(/[ \t]#.*/, "", command)
            n = split(command, word, /[ \t]+/)
            at = (word[1] ~ /^@/) ? 2 : 6
            if (substr($0, 1, 1) == "s") at++
            if (!docker(word[at]) || word[at + 1] != "compose") next
            for (i = at + 2; i <= n && word[i] ~ /^-/; i++) {
                if (word[i] ~ /^--dry-run(=|$)/) next
                if (word[i] ~ /^(-f|-p|--file|--project-name|--project-directory|--env-file|--profile|--ansi|--progress|--parallel)$/) i++
            }
            if (word[i] != "run") next
            for (i++; i <= n && word[i] ~ /^-/; i++) {
                if (word[i] ~ /^(--entrypoint|--dry-run)/) next
                if (word[i] ~ /^(-e|--env|--env-from-file|--name|-u|--user|-w|--workdir|-l|--label|-v|--volume|-p|--publish|--cap-add|--cap-drop|--pull)$/) i++
                else if (word[i] !~ /^(--rm|-T|--no-TTY|-d|--detach|-i|--interactive|--no-deps|--build|-P|--service-ports|--use-aliases|--remove-orphans|--quiet|--quiet-build|--quiet-pull|--(env|env-from-file|name|user|workdir|label|volume|publish|cap-add|cap-drop|pull)=.*)$/) next
            }
            if (word[i] != "backup-uploader") next
            i++
            if (i <= n && word[i] != "upload" && word[i] !~ /^([0-9]*[<>]|&>|[;&|])/) next
            print line
        }' || true
}
# END host crontab collection (#235).
# BEGIN off-site copy lock (#235). This block is kept identical in
# tools/stewardship-upgrade-host.sh and tools/stewardship-ops/pk-restore
# (tests/stewardship/test_database_layout.py compares the two copies).
copy_lock_same() {
    # copy_lock_same FD PATH: whether open descriptor FD is PATH itself, by
    # device and inode, PATH's final component not followed (GNU stat).
    local open named
    open=$(stat -L -c %d:%i "/dev/fd/$1" 2>/dev/null) &&
        named=$(stat -c %d:%i -- "$2" 2>/dev/null) &&
        [ -n "$open" ] && [ "$open" = "$named" ]
}
copy_lock_take() {
    # copy_lock_take DIR SECONDS: hold this host's off-site copy lock on the
    # backups directory DIR for the rest of the run (operations
    # specification, "Offline work"), so an upload still running finishes
    # first and a cron uploader exits at the lock. Since the contract
    # release every copier takes the directory lock alone (the expand
    # release's legacy .offsite-copy.lock file is no longer locked, and a
    # leftover one is ignored), so this takes it with `flock -w` on a
    # descriptor (9) this shell keeps open until it exits.
    #
    # The name may still change between the check and the open, so the
    # open descriptor must be the directory at that name, by device and
    # inode: a link or anything else swapped in meanwhile refuses instead
    # of being locked.
    #
    # A wait longer than SECONDS is logged with what, the limit and the
    # elapsed time (flock's exit 75); any other flock failure is logged as a
    # failure with its status. Either returns non-zero, as does every other
    # refusal.
    local dir=$1 limit=$2 started rc
    command -v flock >/dev/null || { echo "flock is not installed; cannot take the off-site copy lock." >&2; return 1; }
    { [ -d "$dir" ] && [ ! -L "$dir" ]; } ||
        { echo "The backups directory $dir is not a directory." >&2; return 1; }
    if ! exec 9<"$dir"; then
        echo "Could not open the copy lock on $dir." >&2
        return 1
    fi
    if ! { [ -d /dev/fd/9 ] && copy_lock_same 9 "$dir"; }; then
        exec 9<&-
        echo "The backups directory $dir is not a directory." >&2
        return 1
    fi
    started=$(date -u +%s)
    rc=0
    flock -E 75 -w "$limit" 9 || rc=$?
    if [ "$rc" -eq 75 ]; then
        echo "TIMEOUT: waiting for the off-site copy lock on $dir gave up after $(($(date -u +%s) - started))s (limit ${limit}s)" >&2
        return 1
    elif [ "$rc" -ne 0 ]; then
        echo "FAILED: flock on the off-site copy lock on $dir exited with status $rc after $(($(date -u +%s) - started))s" >&2
        return 1
    fi
}
# END off-site copy lock (#235).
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

# The images of postgres, valkey and caddy (#3126; operations specification,
# "Production upgrades", *Service images*). Nothing else in an upgrade
# recreates postgres or valkey, so a release that only moves one of their
# pinned images would leave the old container running. Step 1 compares the
# running containers with the images the target release pins, and fetches
# what moves, while the site is up; step 3 recreates what moved; step 6
# checks what runs. Only this script uses these, so they are not in the
# blocks shared with pk-restore.
image_digest() {
    # image_digest REFERENCE: print the sha256 digest REFERENCE pins:
    # NAME@sha256:HEX, or LOCAL's derived fake-clock image, whose tag is its
    # base image's digest (local.clock.faketime_image). Fails for any other
    # reference, an empty one included.
    local pinned='(@sha256:|^parishkit-stewardship-local-faketime-[a-z]+:)([0-9a-f]{64})$'
    [[ $1 =~ $pinned ]] || return 1
    echo "${BASH_REMATCH[2]}"
}
rendered_image() {
    # The image the Compose file renders for service $1. In fake-clock mode
    # this is the base image of the override's derived one, whose tag carries
    # the same digest.
    jq -r --arg service "$1" '.services[$service].image // empty' "$compose"
}
image_change() {
    # image_change SERVICE REFERENCE: compare the image Docker says SERVICE's
    # container was created from with REFERENCE, by digest. Sets
    # image_differs to one line saying what differs, and leaves it empty only
    # when exactly one container runs, is healthy, and both digests were
    # read and agree; sets image_running to that container's own reference.
    # A digest or an inspection that cannot be read says so and fails: it
    # is never "no difference". The inspection stays in
    # $work/service-SERVICE.json for image_can_move.
    local service=$1 reference=$2 ids rows want have
    image_differs=""
    image_running=""
    want=$(image_digest "$reference") ||
        { echo "The release names no image digest for $service ('$reference')." >&2; return 1; }
    ids=$(limited "$query_limit" "finding the $service container" docker ps --all --quiet \
        --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$service" \
        --filter "label=com.docker.compose.oneoff=False") ||
        { echo "Could not ask Docker for the $service container." >&2; return 1; }
    if [ -z "$ids" ]; then
        echo '[]' >"$work/service-$service.json"
        image_differs="$service has no container"
        return 0
    fi
    # shellcheck disable=SC2086 # one container id per word
    limited "$query_limit" "inspecting the $service container" \
        docker inspect $ids >"$work/service-$service.json" ||
        { echo "Could not inspect the $service container." >&2; return 1; }
    # One line per container: its state, then its image reference. A run
    # whose new image did not start leaves a container that Docker calls
    # running AND restarting, or briefly "starting" again: only a healthy
    # one counts (one without a health check does too), so that the repeat
    # does not take it for done.
    rows=$(jq -er '.[] | .State as $state
        | (if $state.Restarting == true then "restarting"
           elif $state.Running != true then "stopped"
           else ($state.Health.Status // "none" | if . == "none" then "healthy" else . end)
           end) + " " + (.Config.Image // "")' "$work/service-$service.json") ||
        { echo "Could not read Docker's answer about the $service container." >&2; return 1; }
    case "$rows" in
        *"$NEWLINE"*) image_differs="$service has several containers"; return 0 ;;
        "healthy "*) ;;
        "stopped "*) image_differs="$service is not running"; return 0 ;;
        *) image_differs="$service is ${rows%% *}"; return 0 ;; # restarting, unhealthy, starting
    esac
    have=$(image_digest "${rows#healthy }") ||
        { echo "Docker names no image digest for the running $service container ('${rows#healthy }')." >&2; return 1; }
    image_running=${rows#healthy }
    [ "$have" = "$want" ] || image_differs="$service runs $image_running, not the release's $reference"
}
image_fetch() {
    # image_fetch REFERENCE: have the image on this host, pulling it only
    # when it is missing (a repeat or a rollback needs no registry for it),
    # and leave its inspection in $work/image.json for image_can_move.
    limited "$query_limit" "looking for $1" docker image inspect "$1" >"$work/image.json" 2>/dev/null && return 0
    [ "$under_update" = 0 ] || { echo "$1 is not on this host; the updater fetches every image first." >&2; return 1; }
    [ "$without_internet" = 0 ] ||
        { echo "$1 is not on this host, and without the internet nothing is fetched." >&2; return 1; }
    limited "$pull_limit" "pulling $1" docker pull --quiet "$1" >/dev/null &&
        limited "$query_limit" "inspecting $1" docker image inspect "$1" >"$work/image.json"
}
image_declares() {
    # image_declares NAME FILE: the environment variable NAME that the
    # container or image inspected in FILE was built with, or nothing.
    jq -r --arg name "$1=" \
        '[.[0].Config.Env[]? | select(startswith($name)) | ltrimstr($name)][0] // empty' "$2"
}
image_can_move() {
    # image_can_move SERVICE REFERENCE: after image_change and image_fetch,
    # whether SERVICE's data can be opened by REFERENCE. The official images
    # name their version in PG_MAJOR and VALKEY_VERSION, which the container
    # carries too. Refuses, saying why:
    # - another PostgreSQL major version, either way: each version's image
    #   keeps its data in a directory of its own (PGDATA names the version),
    #   so it would not fail but start on another, usually EMPTY, database;
    # - another Debian release under the same major version (the pgdgNN in
    #   PG_VERSION): its C library may sort text differently, which breaks
    #   the text indexes without an error;
    # - an older Valkey line (9.2 to 9.1): it may refuse the newer line's
    #   data files and not start;
    # - a version that cannot be told.
    # With no container left there is nothing to compare. For postgres that
    # is a full stop that stopped partway, and the run that began it passed
    # this check; for valkey also the runbook's way past the second refusal.
    local service=$1 reference=$2 name have want debian='pgdg[0-9]+' line='^([0-9]{1,4})\.([0-9]{1,4})(\.|$)' have_line want_line
    case "$service" in
        postgres) name=PG_MAJOR ;;
        valkey) name=VALKEY_VERSION ;;
        *) return 0 ;;
    esac
    [ "$(jq length "$work/service-$service.json")" != 0 ] || return 0
    have=$(image_declares "$name" "$work/service-$service.json")
    want=$(image_declares "$name" "$work/image.json")
    if [ "$service" = postgres ]; then
        if [[ $have =~ ^[0-9]+$ ]] && [ "$have" = "$want" ]; then
            # The same major version: compare the Debian releases instead.
            have=$(image_declares PG_VERSION "$work/service-$service.json")
            want=$(image_declares PG_VERSION "$work/image.json")
            if [[ $have =~ $debian ]]; then
                have=${BASH_REMATCH[0]}
                if [[ $want =~ $debian ]]; then
                    want=${BASH_REMATCH[0]}
                    [ "$have" != "$want" ] || return 0
                    echo "This $mode would move PostgreSQL to an image built on another Debian release" >&2
                    echo "($have to $want), which may sort text differently: its text indexes must be" >&2
                    echo "rebuilt, which this script does not do." >&2
                    echo "Follow the release notes; see $runbook#service-images-3126." >&2
                    return 1
                fi
            fi
        elif [[ $have =~ ^[0-9]+$ ]] && [[ $want =~ ^[0-9]+$ ]]; then
            echo "This $mode would move PostgreSQL from major version $have to $want. That needs a data" >&2
            echo "upgrade of its own, which this script does not do: the new image would not open" >&2
            echo "this database but start on another data directory, usually an empty one." >&2
            echo "Follow the release notes; see $runbook#service-images-3126." >&2
            return 1
        fi
    elif [[ $have =~ $line ]]; then
        have_line=$((10#${BASH_REMATCH[1]} * 10000 + 10#${BASH_REMATCH[2]}))
        if [[ $want =~ $line ]]; then
            want_line=$((10#${BASH_REMATCH[1]} * 10000 + 10#${BASH_REMATCH[2]}))
            [ "$want_line" -lt "$have_line" ] || return 0
            echo "This $mode would move Valkey back from $have to $want, which may refuse the newer" >&2
            echo "version's data files and not start. See $runbook#service-images-3126" >&2
            echo "for how to give it an empty data directory first." >&2
            return 1
        fi
    fi
    echo "Could not tell which $service version the move is from or to (running: ${have:-unknown}," >&2
    echo "$reference: ${want:-unknown}), so it cannot be shown to be safe." >&2
    return 1
}

postgres_down() {
    # Whether the Compose file's postgres is known not to run healthy;
    # image_differs then says how. Not when it only runs another image.
    image_change postgres "$(rendered_image postgres)" || return 1
    [ -n "$image_differs" ] && [[ $image_differs != "postgres runs "* ]]
}
put_back_first() {
    # Once the full stop may have left postgres down: what a rollback needs,
    # which is never a database restore.
    echo "If postgres does not start on its image, that alone is no reason to restore the" >&2
    echo "database: a rollback first needs the previous images put back by hand; see" >&2
    echo "$runbook#service-images-3126." >&2
    roll_back="runbook, Service images, first"
}
# One-off containers and the full stop (#3129; operations specification,
# "Checks, rollout and rollback"). Cron starts two every five minutes (the
# backup request and the off-site uploader), and the full stop refuses while
# one runs, with web already down. They end within seconds, so `full_stop`
# waits for them first, this long at a time.
oneoff_wait=120
# No try of the full stop starts later than this after the first was due:
# the longest that waiting and trying again keep web down beyond one full stop
# (a Docker that hangs at the last question adds that question's limit).
full_stop_window=300
wait_for_oneoffs() {
    # wait_for_oneoffs SECONDS: wait until no one-off container of the project
    # is unfinished, saying once what it waits for. It only ever asks: the
    # container may be a backup or an upload, so nothing stops or removes it.
    # One that is only "created" counts too, unlike in the full stop itself:
    # `docker compose run` is about to start it. Returns 2 once SECONDS have
    # passed (logged, PS-R-014) and 1 when Docker does not answer. The polls
    # are counted as well, so a clock set back cannot prolong the wait.
    local limit=$1 started elapsed names poll=0
    started=$(date -u +%s)
    while true; do
        limited "$query_limit" "looking for one-off containers" docker ps --all \
            --filter "label=com.docker.compose.project=$project" \
            --filter "label=com.docker.compose.oneoff=True" \
            --format '{{.State}} {{.Label "com.docker.compose.service"}}' >"$work/oneoffs" || return 1
        names=$(awk '$1 != "exited" && $1 != "dead" { print $2 }' "$work/oneoffs" | sort -u | tr '\n' ' ')
        [ -n "$names" ] || return 0
        elapsed=$(( $(date -u +%s) - started ))
        if [ "$elapsed" -ge "$limit" ] || [ "$poll" -ge "$limit" ]; then
            echo "TIMEOUT: waiting for one-off containers of $project to end (${names% }) gave up after ${elapsed}s (limit ${limit}s)" >&2
            return 2
        fi
        [ "$poll" -gt 0 ] || echo "    waiting up to ${limit}s for one-off containers to end: ${names% }"
        sleep 2
        poll=$((poll + 2))
    done
}
full_stop() {
    # layout_full_stop once no one-off container runs, tried up to three times
    # in all. Returns non-zero having said why, that the site is down, and
    # what to do next.
    #
    # It is tried again only after a failure that a one-off container causes
    # by running, starting or ending meanwhile, which waiting for it and
    # repeating cures:
    # - `ran`: one ran at either of the full stop's two looks. Not again when
    #   the wait has just expired: that container runs longer than this waits;
    # - `raced`: one removed itself (`run --rm`) or started between a look and
    #   the `docker rm` that names every container, or joined a network before
    #   its `docker network rm`. (The `docker stop` names no one-off, #3132;
    #   its failure is tried again all the same.)
    # Anything else would only fail again with web down: a PostgreSQL that
    # does not start, a layout that still differs, an answer Docker does not
    # give, or an expired limit (a TIMEOUT: line, never matched here).
    local began try left waited retry ran='^One-off containers of '
    local raced='^FAILED: (stopping the other containers|removing the containers|removing network )'
    # The full stop's refusal as it is here: web is down, an earlier try may
    # have stopped the stores, and this function says when to repeat.
    local said=(sed -e 's/postgres and valkey were not stopped\./this try stopped nothing./'
        -e 's/ Repeat once they finish\.$//' "$work/full-stop.err")
    began=$(date -u +%s)
    left=$full_stop_window
    for try in 1 2 3; do
        [ "$left" -lt "$oneoff_wait" ] || left=$oneoff_wait
        waited=0
        wait_for_oneoffs "$left" || waited=$?
        layout_full_stop 2>"$work/full-stop.err" && return 0
        retry=1
        if grep -q "$ran" "$work/full-stop.err"; then
            [ "$waited" -ne 2 ] || retry=0
        else
            grep -qE "$raced" "$work/full-stop.err" || retry=0
        fi
        if [ "$retry" = 0 ] || [ "$try" -eq 3 ]; then break; fi
        left=$((full_stop_window - ($(date -u +%s) - began)))
        if [ "$left" -le 0 ]; then
            echo "TIMEOUT: trying the full stop again gave up after $((full_stop_window - left))s (limit ${full_stop_window}s)" >&2
            break
        fi
        echo "    a one-off container most likely ran, started or ended meanwhile; trying the full stop again ($((try + 1)) of 3):"
        "${said[@]}" | sed 's/^/    | /'
    done
    "${said[@]}" >&2
    echo "The full stop did not finish; caddy serves the maintenance page: the site is down." >&2
    # No image was started in the first two cases, so nothing about them there.
    if grep -q "$ran" "$work/full-stop.err"; then
        echo "Let the one-off container named above end by itself, then repeat the $mode with the" >&2
        echo "same digest. It is most likely a cron backup or upload, which takes minutes, and at" >&2
        echo "most about two and a half hours (a backup) or four (an upload). \`docker ps\` gives its" >&2
        echo "name, and \`docker stats --no-stream NAME\`, run twice, shows whether it still works." >&2
        echo "Only if it really hangs, see $runbook," >&2
        echo "\"A one-off container that does not end\"." >&2
    elif [ "$retry" = 1 ]; then
        echo "Most likely a one-off container (a cron backup or upload) started or ended in the" >&2
        echo "middle of it: repeat the $mode with the same digest. If the same lines come back, see" >&2
        echo "$runbook, Database connection sources." >&2
    else
        echo "Fix the cause and repeat the $mode with the same digest ($runbook," >&2
        echo "Database connection sources)." >&2
        put_back_first
    fi
    return 1
}
limiter_note() {
    echo "    valkey restarted: expect one \"Sign-in rate limiter state was lost\" alert (limiter_state_lost), which clears by itself about five minutes after web starts"
}

# The offline phase holds the off-site copy lock and the upgrade lock (in
# step 1, below) and tests the startup interlock with util-linux flock;
# refuse now, before step 1's backup and copy, as pk-restore does, rather
# than find it missing hours later.
command -v flock >/dev/null || { echo "flock is not installed (util-linux); refusing." >&2; exit 1; }

# On a server with the updater (header). Run by the updater, this script asks
# nothing: the updater holds these locks, and the unfinished change is its own.
beside_again=""  # what a failed run beside the updater adds to "Re-run"
if [ "$under_update" = 0 ] && updater_here; then
    if [ "$mode" = upgrade ]; then
        if [ "${STEWARDSHIP_BESIDE_UPDATER:-0}" != 1 ]; then
            echo "The updater upgrades this server (its state is in $updater_dir); refusing." >&2
            echo "Use it: sudo parishkit-stewardship-update --now. Only if that updater cannot, run" >&2
            echo "this again with STEWARDSHIP_BESIDE_UPDATER=1." >&2
            exit 1
        fi
        echo "    STEWARDSHIP_BESIDE_UPDATER=1: upgrading although the updater upgrades this server"
        beside_again=", with STEWARDSHIP_BESIDE_UPDATER=1 again"
    fi
    updater_hold || exit 1
fi

# The project keeps whichever Compose file it already runs under; an upgrade
# or a rollback changes images and the documents rendered for them (once,
# #2111, the database networks too: the full stop after step 3).
compose=$(limited "$query_limit" "listing the Compose projects" docker compose ls --all --format json |
    jq -r --arg p "$project" '.[] | select(.Name == $p) | .ConfigFiles | split(",")[0]')
if [ -z "$compose" ] || [ ! -f "$compose" ]; then
    echo "Project $project not found; refusing." >&2
    exit 1
fi
dc=(docker compose -f "$compose" -p "$project")
if [ "$clock" = fake ]; then
    # The one deliberate overlay of the local environment: in fake-clock
    # mode every service runs under the faketime override, which the
    # retarget re-renders beside the Compose file with the derived image
    # names (specification, "Fake clock").
    override="$services/compose.faketime.json"
    [ -f "$override" ] || { echo "Clock mode is fake but $override is missing; refusing." >&2; exit 1; }
    dc=(docker compose -f "$compose" -f "$override" -p "$project")
fi
previous=$(jq -r '.services.web.image // empty' "$compose")
case "$checks_only$mode" in
    1upgrade) step "Making the last checks of $image again; nothing is stopped or changed" ;;
    0upgrade) step "Upgrading $project ($(basename "$compose")) from ${previous:-unknown} to $image" ;;
    0rollback) step "Rolling $project ($(basename "$compose")) back from ${previous:-unknown} to $image" ;;
esac
[ "$previous$checks_only" != "${image}0" ] || echo "    (same digest: re-running the $mode)"
[ "$clock" = real ] || echo "    local deployment in $clock clock mode (debug logging $debug)"
# Under the updater the scheduler is the updater's, which stopped it, and is
# never in the lists of services this script stops, starts and checks.
not_ours='postgres|valkey'
[ "$under_update" = 0 ] || not_ours+='|scheduler'
unanswered() {
    # unanswered WHAT: Docker did not answer what the run must know before it
    # stops a service, or before the retarget. A refusal, never "nothing
    # runs": a later failure would then start nothing again, a fallback be
    # undone unseen, or an old service run on through a migration.
    echo "Docker did not say $1; refusing. Repeat the $mode once \`docker ps\` answers." >&2
    exit 1
}
# The current file's online services: what the stopped-phase trap starts
# again. Step 6 re-reads the list from the re-rendered file, since the
# target release may add or remove a service. grep's `|| true` on an empty
# list is caught by the non-empty check that follows.
# shellcheck disable=SC2207 # service names hold no whitespace
wanted=($(limited "$query_limit" "listing the Compose file's services" "${dc[@]}" config --services |
    grep -vxE "$not_ours" || true))
[ "${#wanted[@]}" -gt 0 ] || { echo "$(basename "$compose") lists no online services; refusing." >&2; exit 1; }
# A run that finds web stopped repeats one that ended with the maintenance
# page up, most often a users upgrade stopped in step 4 (#952) with only the
# users swap pending, which every online service refuses. Such a run never
# starts a service before its own step 6: a failure before the retarget
# leaves the maintenance page up rather than starting services into a state
# they refuse (or restarting what was down for another reason).
running=$(limited "$query_limit" "listing the running services" "${dc[@]}" ps --services --status running) ||
    unanswered "which services run"
grep -qxF web <<<"$running" || resumed=1
[ "$resumed" = 0 ] || announce resumed=yes
if [ "$checks_only$resumed" = 11 ]; then
    echo "web does not run, so its last checks cannot be made alone. Refusing." >&2
    exit 1
fi
if [ "$under_update" = 1 ] && grep -qxF scheduler <<<"$running"; then
    echo "The scheduler still runs; the updater stops it before this script. Refusing." >&2
    exit 1
fi
[ "$resumed" = 0 ] ||
    echo "    web is not running: repeating a run that left the maintenance page up; a failure before the retarget starts nothing"
# Docker starts nothing again that an earlier run had stopped when it was killed
# or the server restarted, and web alone looks like a site that works (#4086).
# Said here and by a run that fails before it stops web; not started unasked,
# since a person may have stopped them. The updater sees to its own.
if [ "$under_update$resumed" = 00 ]; then
    for service in "${wanted[@]}"; do
        grep -qxF "$service" <<<"$running" || idle+=("$service")
    done
    [ "${#idle[@]}" -eq 0 ] ||
        echo "    web runs, but not: ${idle[*]}. This run starts them only at its end, if it gets there"
fi
case "${STEWARDSHIP_WITHOUT_INTERNET:-0}" in
    0) ;;
    1)
        # Never for a site that is up: there a bad connection only delays.
        if [ "$under_update" = 1 ] || [ "$profile" != production ]; then
            echo "STEWARDSHIP_WITHOUT_INTERNET=1 is only for a Production run that a person starts; refusing." >&2
            exit 1
        elif [ "$resumed" = 0 ]; then
            echo "Web runs, and STEWARDSHIP_WITHOUT_INTERNET=1 is only for a site that is down; refusing." >&2
            echo "Nothing was changed. Run it without that variable once the internet works." >&2
            exit 1
        fi
        without_internet=1
        echo "    STEWARDSHIP_WITHOUT_INTERNET=1: using only what is on this server"
        # The off-site copy lock, now and for the whole run: cron starts an
        # uploader every five minutes, and on a slow line one holds it for up
        # to four hours. From here on each leaves at once, and the first after
        # this run has ended copies its backup. A person must stop one that
        # runs already, so the wait is short, and nothing is lost by a repeat.
        copy_backups=$(jq -er '.deployment.paths.backups' "$services/web.yaml" 2>/dev/null) ||
            { echo "Could not read the backups directory from $services/web.yaml; refusing." >&2; exit 1; }
        echo "    holding the off-site copy lock (waiting up to ${offline_copy_wait}s for a copy that runs)"
        if ! copy_lock_take "$copy_backups" "$offline_copy_wait"; then
            echo "If an off-site copy still runs (above: TIMEOUT), it may take hours on a bad connection." >&2
            echo "It is safe to stop, and is made again later. Find its container's name with" >&2
            echo "    docker ps --filter label=com.docker.compose.project=$project --filter label=com.docker.compose.service=backup-uploader" >&2
            echo "then stop it with \`docker stop NAME\`, and run this command again at once, before cron" >&2
            echo "starts the next (every five minutes). Leave the uploader's cron line as it is." >&2
            echo "If none runs, an earlier upgrade or rollback may still go on: see $runbook," >&2
            echo "\"If an upgrade was interrupted\"." >&2
            exit 1
        fi ;;
    *) echo "STEWARDSHIP_WITHOUT_INTERNET must be 0 or 1; refusing." >&2; exit 1 ;;
esac
other_run() {
    # Whether another run of this script is past its backup, and so holds the
    # upgrade lock (below) alone; backups only share it, as this does for a
    # moment. A run whose connection broke may still go on, unseen (#4086), and
    # what follows could stop PostgreSQL under its migration. A directory that
    # cannot be read is no answer here: the run refuses it where it needs it.
    # Descriptor 11, for this moment only.
    local dir rc=0
    dir=$(jq -er '.deployment.paths.config' "$services/web.yaml" 2>/dev/null) || return 1
    { [ -d "$dir" ] && [ ! -L "$dir" ]; } || return 1
    { exec 11<"$dir"; } 2>/dev/null || return 1
    flock -n -s -E 75 11 || rc=$?
    exec 11<&-
    [ "$rc" -eq 75 ]
}
if [ "$under_update" = 0 ] && other_run; then
    echo "Another upgrade or rollback still runs on this server; refusing. Wait until it has" >&2
    echo "ended, and read the last lines of the newest $logdir/stewardship-upgrade-*.log or" >&2
    echo "stewardship-rollback-*.log ($runbook, \"If an upgrade was interrupted\")." >&2
    exit 1
fi
# Runtime fallbacks set by a prefixed `up` (per-message transport, one mail
# consumer) would be lost when the services are recreated below; the
# runbook says to repeat them by hand, so refuse and let the operator
# decide rather than silently undo one. The v1.33.0 bulk send quick-stop
# (PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND) is not such a fallback any more:
# since #2520 the bulk Family send is the only path and no release from
# here on can honour the variable, so a set value is only reported. An
# empty value (what a v1.33.0 render with the switch on passes) is ignored.
# A stopped container counts too, since its service is started again below;
# a one-off does not, and a service that never had a container has none.
# Asked before the full stop below, which removes the containers.
for role in mail-dispatch worker scheduler; do
    ids=$(limited "$query_limit" "finding the $role container" docker ps --all --quiet \
        --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=$role" \
        --filter "label=com.docker.compose.oneoff=False") ||
        unanswered "whether $role has a container"
    [ -n "$ids" ] || continue
    # shellcheck disable=SC2086 # one container id per word
    container_env=$(limited "$query_limit" "inspecting the $role container" \
        docker inspect --format '{{join .Config.Env "\n"}}' $ids) ||
        unanswered "how $role's container runs"
    if grep -E '^PARISHKIT_STEWARDSHIP_(FAMILY_MAIL_TRANSPORT|MAIL_CONSUMERS)=.' <<<"$container_env"; then
        echo "$role has a container, running or stopped, with a runtime fallback (above); $mode by hand per the runbook." >&2
        exit 1
    fi
    quickstop=$(grep -m1 '^PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND=.' <<<"$container_env" || true)
    [ -z "$quickstop" ] ||
        echo "    $role ran with $quickstop; this release has no such switch and always sends in bulk"
done
if [ "$resumed" = 1 ]; then
    # A run whose full stop (after step 3, below) failed partway left
    # postgres stopped or removed, or on networks the current file does not
    # render; step 1's check and backup need it. The file already names
    # that run's target, so finishing its full stop first is what that run
    # would have done (phase stopped: web is down, and on a failure
    # nothing is started).
    announce phase=stopped
    phase=stopped
    changes=$(layout_changes) ||
        { echo "Could not compare the database layout with what Docker runs; refusing." >&2; exit 1; }
    why="the database layout changes"
    # layout_changes takes a postgres that keeps crashing (Docker calls it
    # running) for a running one; step 1 would then blame the schema.
    if [ -z "$changes" ] && postgres_down; then
        why="postgres does not run"
        changes=$image_differs
    fi
    if [ -n "$changes" ]; then
        step "Finishing the full stop an earlier run began ($why)"
        printf '%s\n' "$changes" | sed 's/^/    /'
        # The full stop starts the file's postgres image, so it must open
        # this data (the earlier run checked; a file retargeted by hand was
        # not). Nothing has stopped yet.
        reference=$(rendered_image postgres)
        if ! image_change postgres "$reference" ||
            { [ -n "$image_differs" ] && ! { image_fetch "$reference" && image_can_move postgres "$reference"; }; }; then
            echo "Could not show that postgres can start on $reference; refusing the full stop." >&2
            exit 1
        fi
        full_stop || exit 1
        limiter_note
    fi
fi

database=$(jq -er '.deployment.postgres.name' "$services/web.yaml")
origin=$(jq -er '.deployment.public_origin' "$services/web.yaml")

# The updater goes back by itself (#4082) to the release that ran minutes ago
# with the bulk send batch and the export download window of worker.yaml: the
# failed release's retarget carries both over (or renders the deployment YAML's
# where the site had the default), and replaces that file whole or not at all.
# So that release knows them, unlike one that a rollback by hand may go to. One
# that cannot be read, or is outside the limits that every release has had, is
# left out and said: neither may stop this rollback.
going_back=0
[ "$mode$under_update" != rollback1 ] || going_back=1
kept_setting() {
    # kept_setting KEY DEFAULT LEAST MOST WHAT: print worker.yaml's KEY; or say
    # that WHAT is not kept, and print DEFAULT.
    local value
    value=$(jq -r --arg key "$1" --arg default "$2" \
        '.deployment | objects | .[$key] // $default' "$services/worker.yaml" 2>/dev/null) || value=""
    if ! [[ $value =~ ^[1-9][0-9]{0,2}$ ]] || [ "$value" -lt "$3" ] || [ "$value" -gt "$4" ]; then
        echo "    the $5 is not kept: $services/worker.yaml gives no usable value; it is $2 unless the deployment YAML sets $1" >&2
        value=$2
    fi
    echo "$value"
}
[ -r "$services/worker.yaml" ] || [ "$going_back" = 1 ] ||
    { echo "Cannot read $services/worker.yaml; refusing." >&2; exit 1; }
switches=()
# The batch the retarget is given, or empty when it renders its own (the
# operator YAML's bulk_send_batch, else the default 20).
batch=""
window=""
if [ "$going_back" = 1 ]; then
    kept_batch=$(kept_setting bulk_send_batch 20 1 100 "bulk send batch")
    if [ "$kept_batch" != 20 ]; then
        switches=(-e "PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH=$kept_batch")
        echo "    bulk send batch is $kept_batch; keeping it"
    fi
    window=$(kept_setting export_download_window_minutes 60 15 240 "export download window")
elif [ "$mode" = upgrade ]; then
    # Carry the bulk send batch over (runbook step 6 note): a retarget-image
    # without the variable renders the operator YAML's value or the default.
    # A v1.33.0 render with the switch off has no key even when the operator
    # YAML sets one, so only a rendered value other than 20 is passed.
    rendered_batch=$(jq -er '.deployment.bulk_send_batch // 20' "$services/worker.yaml")
    if [ "$rendered_batch" != 20 ]; then
        batch=$rendered_batch
        switches=(-e "PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH=$batch")
        echo "    bulk send batch is $batch; keeping it"
    fi
else
    # Like the settings the previous release may not know, a rollback passes
    # no bulk variable (not even the batch): the previous release renders
    # its own bulk settings from the operator YAML.
    echo "    a rollback renders the previous release's own bulk Family send setting (off unless the deployment YAML sets bulk_family_send: true)"
fi
# Carry the export download window over too (#1398): a retarget-image
# without the variable renders the documents with the 60-minute default.
# An operator changes it with PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES.
window=${window:-${PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES:-$(jq -er '.deployment.export_download_window_minutes // 60' "$services/worker.yaml")}}
# Bounded here, before anything stops, as the SMTP latency is: the loader's
# own refusal would come only at the retarget, with web already down.
if ! [[ $window =~ ^[0-9]{1,3}$ ]] || [ "$((10#$window))" -lt 15 ] || [ "$((10#$window))" -gt 240 ]; then
    echo "The export download window must be 15-240 minutes; refusing." >&2
    exit 1
fi
# Base ten, so 060 is 60 (the default, which renders nothing).
window=$((10#$window))
if [ "$mode$going_back" = rollback0 ] && [ "$window" != 60 ]; then
    # The previous release may not know the setting; its loader refuses an
    # unknown variable, after web had stopped. It renders the
    # deployment YAML's, or the default.
    echo "    the export download window (${window} minutes) is not carried into a rollback; it is 60 minutes unless the deployment YAML sets export_download_window_minutes"
    window=60
fi
# An operator's own 60 is passed too: the deployment YAML may set another.
if [ "$window" != 60 ] ||
    { [ "$mode" = upgrade ] && [ -n "${PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES:-}" ]; }; then
    switches+=(-e "PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES=$window")
    echo "    export download window is $window minutes; keeping it"
else
    # None is passed, and the deployment YAML may set another: step 6 then
    # only checks that the documents agree.
    window=""
fi
if [ "$profile" = local ]; then
    # The rehearsal's modeled Gmail latency (BG-12), which the deployment
    # loader admits only in the local profile; carried over like the switch.
    latency=$(jq -r '.deployment.local_smtp_latency_ms // 0' "$services/worker.yaml")
    case "${PARISHKIT_LOCAL_SMTP_LATENCY_MS:-keep}" in
        keep) ;;
        *[!0-9]*) echo "PARISHKIT_LOCAL_SMTP_LATENCY_MS must be milliseconds or keep; refusing." >&2; exit 1 ;;
        *) latency=$PARISHKIT_LOCAL_SMTP_LATENCY_MS ;;
    esac
    # Checked here, before anything stops: the loader's own refusal would
    # come only at the retarget, with web already down. Base 10 whatever the
    # leading zeros.
    if ! [[ $latency =~ ^[0-9]{1,5}$ ]] || [ "$((10#$latency))" -gt 5000 ]; then
        echo "The SMTP latency must be 0-5000 ms; refusing." >&2
        exit 1
    fi
    latency=$((10#$latency))
    if [ "$mode" = rollback ] && [ "$latency" != 0 ]; then
        echo "    the modeled SMTP latency (${latency} ms) is not carried into a rollback; deploy --smtp-latency-ms sets it again"
        latency=0
    fi
    if [ "$latency" != 0 ]; then
        switches+=(-e "PARISHKIT_STEWARDSHIP_LOCAL_SMTP_LATENCY_MS=$latency")
        echo "    modeled SMTP latency ${latency} ms per message"
    fi
    # Which ParishSoft pk-local reads (#1399): the fake (the default, not
    # rendered) or the real API (parishkit.parishsoft.DEFAULT_API_BASE_URL;
    # a test keeps the two equal). The deployment never writes to either.
    parishsoft_api=https://ps-fs-external-api-prod.azurewebsites.net/api/v2
    parishsoft=$(jq -r '.deployment.parishsoft_base_url // empty' "$services/worker.yaml")
    case "${PARISHKIT_LOCAL_PARISHSOFT:-keep}" in
        keep) ;;
        real) parishsoft=$parishsoft_api ;;
        fake) parishsoft="" ;;
        *) echo "PARISHKIT_LOCAL_PARISHSOFT must be real, fake or keep; refusing." >&2; exit 1 ;;
    esac
    if [ -n "$parishsoft" ] && [ "$parishsoft" != "$parishsoft_api" ]; then
        echo "The rendered ParishSoft base URL is not the real API; refusing." >&2
        exit 1
    fi
    if [ "$mode" = rollback ] && [ -n "$parishsoft" ]; then
        echo "    the real ParishSoft API is not carried into a rollback (it reads the fake); deploy --parishsoft real sets it again"
        parishsoft=""
    fi
    if [ -n "$parishsoft" ]; then
        switches+=(-e "PARISHKIT_STEWARDSHIP_PARISHSOFT_BASE_URL=$parishsoft")
        echo "    reading the real ParishSoft API (never writing)"
        # A faked process checks ParishSoft's certificate against a past
        # date: it may refuse a renewed one and accept a recently expired one.
        [ "$clock" != fake ] ||
            echo "    WARNING: the real ParishSoft API under the fake clock; prefer a normal-clock deployment" >&2
    fi
    # Census publication (#1884): Update ParishSoft writes to the fake only.
    # With the real API it stays off, and the loader would refuse it anyway.
    publication=false
    if [ -z "$parishsoft" ]; then
        if [ "$mode" = rollback ]; then
            echo "    Update ParishSoft is not carried into a rollback (the previous release may refuse it); the next deploy turns it on again"
        else
            publication=true
            switches+=(-e "PARISHKIT_STEWARDSHIP_PARISHSOFT_PUBLICATION=1")
            echo "    Update ParishSoft writes to the fake ParishSoft only"
        fi
    fi
    # The forced mail redirect (#1399): one bare address, the developer's
    # Testing recipient. With it, a real Workspace key may send, but every
    # message goes only to this address. Checked here with a plain pattern,
    # before anything stops; the loader applies the full rule at the
    # retarget.
    redirect=$(jq -r '.deployment.mail_redirect // empty' "$services/worker.yaml")
    case "${PARISHKIT_LOCAL_MAIL_REDIRECT:-keep}" in
        keep) ;;
        off) redirect="" ;;
        *) redirect=$PARISHKIT_LOCAL_MAIL_REDIRECT ;;
    esac
    if [ -n "$redirect" ] && ! [[ $redirect =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]]; then
        echo "The mail redirect must be one plain email address; refusing." >&2
        exit 1
    fi
    if [ "$mode" = rollback ] && [ -n "$redirect" ]; then
        echo "    the mail redirect is not carried into a rollback (a real Workspace key is then refused); deploy --mail-redirect sets it again"
        redirect=""
    fi
    if [ -n "$redirect" ]; then
        switches+=(-e "PARISHKIT_STEWARDSHIP_MAIL_REDIRECT=$redirect")
        echo "    every message goes only to the mail redirect $redirect"
    fi
fi

# The users conversion's inputs (#952; header above), checked before anything
# stops. Production passes them through the laptop half's environment
# prefix, local mode through the VM half's.
users_upgrade=0
if [ -n "${STEWARDSHIP_USERS_OPERATION-}${STEWARDSHIP_USERS_OPERATOR-}${STEWARDSHIP_USERS_REASON-}${STEWARDSHIP_USERS_ADMINISTRATORS-}" ]; then
    [ "$mode" = upgrade ] ||
        { echo "A rollback never converts; unset the STEWARDSHIP_USERS_* variables. Refusing." >&2; exit 1; }
    if [ -z "${STEWARDSHIP_USERS_OPERATION-}" ] || [ -z "${STEWARDSHIP_USERS_OPERATOR-}" ] ||
        [ -z "${STEWARDSHIP_USERS_REASON-}" ] || [ -z "${STEWARDSHIP_USERS_ADMINISTRATORS-}" ]; then
        echo "The users upgrade needs all four STEWARDSHIP_USERS_* variables; refusing." >&2
        exit 1
    fi
    [[ $STEWARDSHIP_USERS_OPERATION =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] ||
        { echo "STEWARDSHIP_USERS_OPERATION must be a lowercase UUID; refusing." >&2; exit 1; }
    [[ $STEWARDSHIP_USERS_ADMINISTRATORS =~ ^[^,[:space:]@]+@[^,[:space:]@]+(,[^,[:space:]@]+@[^,[:space:]@]+)*$ ]] ||
        { echo "STEWARDSHIP_USERS_ADMINISTRATORS must be comma-separated addresses, no spaces; refusing." >&2; exit 1; }
    [ "$schema_change" = 1 ] ||
        { echo "The users upgrade migrates; it needs the schema-change override as well. Refusing." >&2; exit 1; }
    users_upgrade=1
    echo "    users upgrade: operation $STEWARDSHIP_USERS_OPERATION, keeping $(tr ',' '\n' <<<"$STEWARDSHIP_USERS_ADMINISTRATORS" | wc -l | tr -d ' ') confirmed Administrators"
fi

caddyfile_loaded() {
    # Whether caddy runs with the rendered Caddyfile; no answer is no.
    local loaded
    loaded=$(limited "$query_limit" "reading caddy's loaded Caddyfile" \
        "${dc[@]}" exec -T caddy sha256sum /etc/caddy/Caddyfile 2>/dev/null | cut -d' ' -f1 || true)
    [ -n "$loaded" ] && [ "$loaded" = "$(sha256sum "$services/Caddyfile" | cut -d' ' -f1)" ]
}
caddy_as_rendered() {
    # Whether caddy runs, healthy, on the rendered image and Caddyfile (#3664).
    # Its start alone may fail without ending an upgrade, and only an upgrade
    # tries that again.
    caddyfile_loaded && image_change caddy "$(rendered_image caddy)" && [ -z "$image_differs" ]
}
# Everything from here to the start of web is what `check` skips (header); it
# is not indented for it. The matching `fi` names it.
if [ "$checks_only" = 0 ]; then
# Step 1: everything that needs only the target image, while the site is up.
if [ "$profile" = local ]; then
    # The LOCAL image was built inside the VM a moment ago (checked above);
    # there is no registry to pull from and no digest to verify.
    step "1. Using the local image $image (built in the VM; nothing to pull)"
elif [ "$under_update$without_internet" != 00 ]; then
    if [ "$under_update" = 1 ]; then
        step "1. Using the image the updater fetched"
        absent="the updater fetches it first"
    else
        step "1. Using the image this server has"
        absent="without the internet it cannot be fetched"
    fi
    limited "$query_limit" "looking for $image" \
        docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$image" >"$work/digests" || true
    grep -xF "$image" "$work/digests" >/dev/null ||
        { echo "$image is not on this host by its digest; $absent. Refusing." >&2; exit 1; }
else
    if [ "$mode" = upgrade ]; then pulled="the release"; else pulled="the previous release"; fi
    step "1. Pulling $pulled"
    # Under `limited`: waited for in the background, so a signal's trap runs
    # at once rather than after the pull, and stops it (stop_job); a hung
    # pull is killed at its limit and logged. A failed pull still ends the
    # run here (errexit, its status).
    stuck_on_internet=1
    limited "$pull_limit" "pulling $image" docker pull --quiet "$image" >/dev/null
    stuck_on_internet=0
    limited "$query_limit" "inspecting the pulled image" \
        docker inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$image" |
        grep -xF "$image" >/dev/null ||
        { echo "The pulled image does not carry $image; refusing." >&2; exit 1; }
fi

# The images the target release pins for postgres, valkey and caddy (#3126),
# asked of the release itself: the running Compose file names the previous
# release's, or, after an upgrade that moved none of them, an image nothing
# runs. Every release has these three constants, so a rollback can ask too.
# Named like a one-off, so a kill at the limit or a signal's trap removes the
# container. Any failure here, a failed pull included, leaves the site as it
# was. Prints nothing when every service already runs its image.
oneoff_name=$oneoff_prefix-service-images
rc=0
limited "$render_limit" "asking the release for its service images" "${isolated[@]}" --name "$oneoff_name" \
    --entrypoint python "$image" -c 'import json; from parishkit.stewardship import runtime_topology as t; print(json.dumps({"postgres": t.POSTGRES_IMAGE, "valkey": t.VALKEY_IMAGE, "caddy": t.CADDY_IMAGE}))' \
    </dev/null >"$work/service-images.json" || rc=$?
oneoff_name=""
[ "$rc" -eq 0 ] || { echo "Could not ask $image which service images it pins; refusing." >&2; exit 1; }
for service in postgres valkey caddy; do
    reference=$(jq -r --arg service "$service" '.[$service] // empty' "$work/service-images.json") ||
        { echo "Could not read the service images $image pins; refusing." >&2; exit 1; }
    image_change "$service" "$reference" ||
        { echo "Could not compare the image $service runs with the release's; refusing." >&2; exit 1; }
    [ -n "$image_differs" ] || continue
    case "$image_differs" in
        "$service runs "*) step "1. Fetching the image $service moves to" ;;
        *) step "1. Checking the release's image for $service" ;;
    esac
    echo "    $image_differs"
    image_fetch "$reference" || { echo "Could not fetch $reference; refusing." >&2; exit 1; }
    image_can_move "$service" "$reference" || { echo "Refusing the $mode." >&2; exit 1; }
done

# The target release's static tree, collected from its own image, by a rollback
# too (#4086). The tree an upgrade kept under a release's name may be another
# release's: an upgrade that failed after the retarget and was repeated takes
# the new release for the one it replaces, and no check looks at these files.
step "1. Collecting static files into cache/static.next"
rm -rf "$root/cache/static.next"
install -d -o 10001 -g 10001 -m 0700 "$root/cache/static.next"
# Named like a one-off, so a kill at the limit (or a signal's trap,
# through stop_oneoff) removes the container, not only its client. Its
# last output line is printed, as before, also when it fails.
oneoff_name=$oneoff_prefix-collect-static
rc=0
limited "$render_limit" "collecting the static files" "${isolated[@]}" --name "$oneoff_name" \
    --mount "type=bind,source=$root/cache/static.next,target=$root/cache/static.next" \
    "$image" collect-static --destination "$root/cache/static.next" >"$work/collect-static.out" || rc=$?
oneoff_name=""
tail -1 "$work/collect-static.out"
[ "$rc" -eq 0 ] || exit "$rc"
static_src="$root/cache/static.next"

# The updater's status directory, which the Compose file of #3553 and later
# mounts read-only into web and worker (HT-R-031 of the host-tooling
# specification): made here, while the site is up, with the owner, group and
# modes the updater gives it (src/parishkit/stewardship/host/paths.py), so that
# the application's group alone reads it. Most servers have no updater yet, and it then stays empty. A rollback to
# a release that does not mount it leaves it there, unused.
[ -d "$updater_dir" ] || install -d -o 0 -g 0 -m 0700 "$updater_dir"
install -d -o 0 -g 10001 -m 0750 "$updater_dir/status"

# The update policy's directory, which the Compose file of #3214 and later
# mounts writable into web alone (P-9 of the host-tooling specification): made
# or put right here, before Compose reads that file, with the owner and mode of
# src/parishkit/stewardship/host/install_server.py. One made by hand is root's; a policy
# file in it stays as it is, and valid. A rollback to a release that does not
# mount it leaves it there, and the updater goes on reading it.
#
# Its parent is made or put right first, root's and 0700, and is not mounted: so
# web cannot put a link in the directory's place, and no other account of this
# server reaches what web puts in it (a set-user-ID program would hand out web's
# account). The five digits of a mode also take away a set-user-ID or
# set-group-ID bit, which chmod and install keep on a directory otherwise.
#
# Root does nothing by a name in the directory, now or in any later step: web may
# write there, so it could have put a link at any name.
policy_dir=/etc/parishkit-stewardship/policy
real_folder() {
    # Refuse a link or a file at $1, before root changes what it leads to.
    if [ -L "$1" ] || { [ -e "$1" ] && [ ! -d "$1" ]; }; then
        echo "$1 is a link or a file, but Stewardship needs a folder of that name: move it" >&2
        echo "to another place, then run this again. See $runbook#the-update-policy. Refusing." >&2
        exit 1
    fi
}
real_folder "${policy_dir%/*}"
install -d -o 0 -g 0 -m 00700 "${policy_dir%/*}"
real_folder "$policy_dir"
install -d -o 10001 -g 10001 -m 00755 "$policy_dir"

step "1. Rendering the upgrade check"
# Named like a one-off, so a kill at the limit or a signal's trap removes
# the container (stop_oneoff).
oneoff_name=$oneoff_prefix-upgrade-check
rc=0
limited "$render_limit" "rendering the upgrade check" "${isolated[@]}" --name "$oneoff_name" \
    --mount "type=bind,source=$root,target=$root,readonly" \
    --mount "type=bind,source=$yaml,target=/run/operator.yaml,readonly" \
    "$image" upgrade-check --config /run/operator.yaml --confirm-deployment "$uuid" >"$work/upgrade-check.sql" || rc=$?
oneoff_name=""
[ "$rc" -eq 0 ] || { echo "Could not render the upgrade check in $image; refusing." >&2; exit 1; }
check() {
    # Run the rendered upgrade check in a read-only session and set
    # `checked` to its answer: t or f, or whatever it printed instead (its
    # error, or nothing after a kill at the limit). The answer goes through
    # a file, not $(...), where a signal's trap would run only once the
    # check ended.
    limited "$check_limit" "the upgrade check" \
        "${dc[@]}" exec -T -e PGOPTIONS='-c default_transaction_read_only=on' postgres \
        psql -U pk_stewardship_operator -d "$database" -At -v ON_ERROR_STOP=1 \
        <"$work/upgrade-check.sql" >"$work/check.out" 2>&1 || true
    checked=$(cat "$work/check.out")
}
refuse_rollback() {
    # An image-only rollback is possible only when the schema and every
    # runtime grant already match the previous image (runbook, Rollback).
    if postgres_down; then
        echo "$image_differs, so it could not answer the previous image's upgrade check." >&2
        put_back_first
        exit 1
    fi
    echo "The previous image's upgrade check answered: $(head -3 <<<"$1")" >&2
    echo "The schema or a grant differs from what $image expects, so an image-only" >&2
    echo "rollback is not possible; this script never restores a database." >&2
    # Since #2333 a newer release's database-grants may have changed only
    # the logins' connection limits, which a restore does not undo: the
    # old-limits block is then all an image-only rollback needs.
    echo "If a newer release only changed the logins' connection limits (no migration" >&2
    echo "committed), put the old limits back first and repeat this rollback:" >&2
    echo "see $runbook#connection-limits-2333. Otherwise follow the" >&2
    echo "database-restore rollback in $runbook#rollback." >&2
    exit 1
}
check
advisory=$checked
echo "    advisory answer: $(head -3 <<<"$advisory")"
# An inspection login that owns objects answers a sentence naming them and
# their clean-up (#2291) instead of f. database-grants would refuse it in
# step 4, after everything stopped, so refuse now, whatever the override.
case "$advisory" in
    "The inspection login owns objects"*)
        echo "The inspection login owns objects; clean them up before upgrading:" >&2
        echo "see $runbook#clean-up-when-the-inspection-login-owns-objects." >&2
        exit 1
        ;;
    # Connection limits the server cannot honour (#2333) answer
    # database-grants' own refusal, which step 4's --limits-only would raise
    # only after everything stopped, so refuse now, whatever the override.
    *"(connection_budget_exceeded)"* | *"(unlimited_login)"*)
        echo "The database logins' connection limits do not fit this server:" >&2
        echo "$advisory" >&2
        echo "Nothing has stopped. See $runbook#connection-limits-2333." >&2
        exit 1
        ;;
esac
if [ "$advisory" != t ]; then
    if [ "$mode" = rollback ]; then
        refuse_rollback "$advisory"
    elif [ "$schema_change" != 1 ]; then
        # Runbook step 1: for a release whose notes promise no schema or
        # grant change, anything but t is the cue to stop before anything
        # stops.
        echo "The upgrade check expects migration or grants to change something." >&2
        # The check also answers f when the live catalog has drifted from
        # what provisioning set up (#389): a login's attributes, membership,
        # isolation (a member role, an owned object, foreign-data USAGE, a
        # parameter privilege (#845)) or an excess grant (CREATE among
        # them). The services' identity check would refuse that. It also
        # answers f for an operator outside pg_catalog that is not pg_trgm's
        # (#2166), and for a login whose connection limit is not this
        # release's (#2333). An inspection login that owns objects, or
        # limits the server cannot honour, were refused above.
        echo "Or the database has drifted from its provisioned grants or login isolation" >&2
        echo "(a member role, an owned object, foreign-data USAGE, a parameter privilege," >&2
        echo "an excess grant, a login's connection limit), which the services' identity check or database-grants" >&2
        echo "would refuse, or has an operator outside pg_catalog that is not pg_trgm's:" >&2
        echo "find and repair that drift before upgrading; see $runbook#upgrade." >&2
        if [ "$profile" = local ]; then
            echo "If this pull request changes the schema or a grant, re-run as 'deploy --schema-change'." >&2
        else
            echo "Read the release notes; set STEWARDSHIP_SCHEMA_CHANGE=1 only if they announce it." >&2
        fi
        exit 1
    fi
fi

# The digest retirement (#1834, frozen file 0171) needs the report email
# conversion done first: its migration (stewardship_reports.0041, frozen
# file 0161) applied and `upgrade-reports` run, so that no schedule
# definition is still a digest. On a database without it, step 4 would
# commit 0161 through 0170 and then stop at 0171, leaving a restore as the
# only way back, so refuse here instead, before anything stops. The image
# answers whether it has the file (test exits 0 or 1; anything else is a
# failure to ask); the database, in a read-only session, whether it is
# converted. Both questions have a time limit; an expiry is logged (what,
# limit, elapsed) and refuses.
image_has_file() {
    # image_has_file FILE: 0 when the target image has FILE, 1 when it does
    # not, anything else when it could not be asked (124 or 137 at the limit).
    local rc=0 started elapsed
    started=$(date -u +%s)
    "$timeout_cmd" --kill-after=10 60 ${without_locks[@]+"${without_locks[@]}"} \
        "${isolated[@]}" --entrypoint test "$image" -f "$1" </dev/null || rc=$?
    elapsed=$(( $(date -u +%s) - started ))
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ "$elapsed" -ge 60 ]; }; then
        echo "TIMEOUT: looking for ${1##*/} in $image killed after ${elapsed}s (limit 60s)" >&3
    fi
    return "$rc"
}
if [ "$mode" = upgrade ]; then
    retirement=/app/src/parishkit/stewardship/schema/migrations/0171_retire_digests.sql
    rc=0
    image_has_file "$retirement" || rc=$?
    if [ "$rc" -gt 1 ]; then
        echo "Could not ask $image whether it retires the digests (exit $rc); refusing." >&2
        exit 1
    fi
    if [ "$rc" -eq 0 ]; then
        converted=$(hba_sql 60 "the report email conversion check" read-only -c \
            "SELECT EXISTS (SELECT 1 FROM public.django_migrations WHERE app='stewardship_reports' AND name='0041_report_conversion') AND NOT EXISTS (SELECT 1 FROM public.stewardship_schedule_definition WHERE kind IN ('daily_digest','weekly_digest'))" \
            </dev/null || true)
        if [ "$converted" != t ]; then
            echo "This release retires the Daily and Weekly digests (migration 0171), but the" >&2
            echo "database has not finished the report email conversion: the conversion's" >&2
            echo "migration is not applied or a schedule definition is still a digest (answer:" >&2
            echo "$(head -3 <<<"$converted"))." >&2
            echo "Nothing was stopped or changed. Deploy the release that converts the digests" >&2
            echo "first (its run includes pk-stewardship upgrade-reports), then this one; see" >&2
            echo "$runbook (Report email conversion)." >&2
            if [ "$profile" = local ]; then
                # pk-local has no releases, only commits to deploy.
                echo "Locally: deploy a commit that converts the digests but does not retire them" >&2
                echo "(it has frozen file 0161 but not 0171), then this one again." >&2
            fi
            exit 1
        fi
    fi
fi

# The Testing draft's Family links (#205, frozen file 0212) refuse to install
# while a go-live is open or the draft has a link preparation left. Stopping
# the go-live needs the running release's web and worker, and step 4 would
# have committed every migration before 0212, so refuse here instead, before
# anything stops. A database that has 0212 already (its definer exists) is
# never asked for this again. The probes and limits are the retirement check's.
if [ "$mode" = upgrade ]; then
    draft_links=/app/src/parishkit/stewardship/schema/migrations/0212_draft_links.sql
    rc=0
    image_has_file "$draft_links" || rc=$?
    if [ "$rc" -gt 1 ]; then
        echo "Could not ask $image whether it makes the draft's Family links (exit $rc); refusing." >&2
        exit 1
    fi
    if [ "$rc" -eq 0 ]; then
        no_go_live=$(hba_sql 60 "the go-live check" read-only -c \
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_proc WHERE proname='stewardship_draft_links_v1') OR NOT (EXISTS (SELECT 1 FROM public.stewardship_production_request WHERE state NOT IN ('cancelled','activated')) OR EXISTS (SELECT 1 FROM public.stewardship_system_configuration r JOIN public.stewardship_campaign c ON c.id=r.current_campaign_id JOIN public.stewardship_family_token_generation g ON g.campaign_id=c.id WHERE c.state='draft' AND g.state IN ('building','ready')))" \
            </dev/null || true)
        if [ "$no_go_live" != t ]; then
            echo "This release makes the Testing draft's Family links (migration 0212), but it" >&2
            echo "could not be confirmed that no go-live is in progress and that no Family link" >&2
            echo "preparation is left to discard (answer: $(head -3 <<<"$no_go_live"))." >&2
            echo "Nothing was stopped or changed. If a go-live is in progress, Stop go-live in" >&2
            echo "the Admin portal and wait until Check says it stopped; then run this again; see" >&2
            echo "$runbook (Family links in the Testing draft)." >&2
            exit 1
        fi
    fi
fi

# Testing with the real Family credentials (#205, frozen file 0215) refuses
# to install while a go-live is open, or while a Testing email sealed with
# the retired rehearsal credentials is being sent or may have been (those
# two states cannot be cancelled). Only the running release can settle
# either, so refuse here, before anything stops; ask again once the
# background services have stopped, since a send may have begun in between,
# and once more once web has stopped, since a go-live may have started.
# A database that has 0215 already (its tables are gone) is never asked.
testing_mail=0
testing_mail_settled() {
    # testing_mail_settled: 0 when 0215 would not refuse; otherwise says why.
    local settled
    settled=$(hba_sql 60 "the Testing mail check" read-only -c \
        "SELECT to_regclass('public.stewardship_rehearsal_credential') IS NULL OR NOT (EXISTS (SELECT 1 FROM public.stewardship_production_request WHERE state NOT IN ('cancelled','activated')) OR EXISTS (SELECT 1 FROM public.stewardship_outbox_message WHERE credential_namespace='rehearsal' AND state IN ('submitting','delivery_unknown')))" \
        </dev/null || true)
    [ "$settled" != t ] || return 0
    echo "This release makes Testing use the Families' real codes and links (migration" >&2
    echo "0215), but it could not be confirmed that no go-live is in progress and that no" >&2
    echo "Testing email is still being sent or marked \"Not sure it arrived\" (answer:" >&2
    echo "$(head -3 <<<"$settled"))." >&2
    echo "$1 Stop go-live in the Admin portal if one is in" >&2
    echo "progress; otherwise wait for Testing email to finish, or resolve it on Sent mail." >&2
    echo "Then run this again; see" >&2
    echo "$runbook (Real Family codes and links in Testing)." >&2
    return 1
}
if [ "$mode" = upgrade ]; then
    testing_credentials=/app/src/parishkit/stewardship/schema/migrations/0215_testing_credentials.sql
    rc=0
    image_has_file "$testing_credentials" || rc=$?
    if [ "$rc" -gt 1 ]; then
        echo "Could not ask $image whether it retires the rehearsal credentials (exit $rc); refusing." >&2
        exit 1
    fi
    if [ "$rc" -eq 0 ]; then
        testing_mail=1
        testing_mail_settled "Nothing was stopped or changed." || exit 1
    fi
fi

# The command-list probe (#235): one bounded `--help` capture per image, read
# by has_command() as pk-restore reads its own. The new image's list says
# whether it has the off-site uploader (it lists uploader-password-check,
# which no release before the uploader has; `smoke` cannot be the marker, as
# every image lists it). The running image's list is what a later release's
# step 1 keys its uploader run on. An image that does not answer (gone, or
# no list within the limit) refuses before anything stops. That holds for
# the running image too, although in this release its list only drives a
# message: the design (operations specification, "Scripted upgrades", *The
# command probe*) requires the refusal, since a later release's step 1
# runs that image's uploader. A pruned or unpullable running image
# therefore refuses the upgrade; pull it again, or restore it, and repeat.
command_list() {
    # Prints $1's command list; fails when it does not answer with one.
    local out rc=0 started
    started=$(date -u +%s)
    out=$("$timeout_cmd" --kill-after=10 60 ${without_locks[@]+"${without_locks[@]}"} \
        "${isolated[@]}" "$1" --help 2>/dev/null) || rc=$?
    if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
        echo "TIMEOUT: listing the commands of $1 killed after $(( $(date -u +%s) - started ))s (limit 60s)" >&3
    fi
    [ "$rc" -eq 0 ] || return 1
    # Every release lists retarget-image; anything else is not a command list.
    grep -qE '[{,]retarget-image[,}]' <<<"$out" || return 1
    printf '%s\n' "$out"
}
has_command() { grep -qE "[{,]$2[,}]" <<<"$1"; }
new_commands=$(command_list "$image") ||
    { echo "Could not list the commands of $image; refusing." >&2; exit 1; }
running_commands=""
if [ -n "$previous" ] && [ "$previous" != "$image" ]; then
    running_commands=$(command_list "$previous") ||
        { echo "Could not list the commands of the running image $previous; refusing." >&2; exit 1; }
else
    running_commands=$new_commands
fi
if has_command "$running_commands" uploader-password-check; then
    echo "    the running image has the off-site uploader"
fi
# The off-site uploader's cron line (#235) runs the backup-uploader service
# every five minutes. An image without the `upload` command (a rollback past
# the expand release, or an image between its two parts) renders no such
# service or cannot run it, so the line would fail every five minutes and
# the backup profile's own copy is the copier again: it must be commented
# out first. Refused here, before anything stops (backup runbook, "Rolling
# back the expand release").
if ! has_command "$new_commands" upload; then
    uploader_cron=$(uploader_cron_lines)
    if [ -n "$uploader_cron" ]; then
        echo "$image has no off-site uploader, but this host's cron still runs it:" >&2
        while read -r line; do echo "    | $line"; done <<<"$uploader_cron" >&2
        echo "Nothing was stopped or changed. Comment out the uploader's cron line first" >&2
        echo "(docs/guides/stewardship-backup-runbook.md#rolling-back-the-expand-release)," >&2
        echo "then repeat." >&2
        exit 1
    fi
fi

# The backup profile's route out (#235, operations specification, "No route
# out"). From the contract release on (the new image lists egress-probe) the
# backup worker, which reads every tree and all database data, is on its own
# internal network alone and the off-site uploader alone copies. Before
# anything stops, every such upgrade or rollback checks on Production:
# - the running image has the uploader's `upload` (the expand release), so
#   no copier still running holds only the expand release's legacy file
#   lock, which this release no longer takes;
# - this host's cron runs the uploader: the shared crontab block's
#   uploader_cron_lines prints at least one line that runs the
#   `backup-uploader` service through `docker compose ... run` (its strict
#   match: no wrapper, comment, other command or file cron skips counts),
#   or copies would stop with this release. The lines are logged as
#   evidence;
# - Docker Engine has the embedded-DNS fix for internal networks
#   (CVE-2024-29018) and the start_interval the services' health checks
#   use, new in 25 (#3560): 26.0.0 or later, or 25.0.5 or a later 25;
# - Docker Compose sends that start_interval to the Engine: 2.24.0 or later
#   (#3572);
# - the host INPUT drop for runtime_network.offline is in place AHEAD of
#   every rule that could admit that block (iptables -S INPUT), and its
#   systemd unit (the backup runbook's one persistence procedure) is
#   enabled for that block: the gateway of every one-shot network is the
#   host, and Caddy's published 80/443 listen on its wildcard address, as
#   may sshd and any UDP service, whose silence alone proves nothing;
# - the new image's egress-probe, in a container joined only to the
#   existing backup-worker network, reaches nothing: external TCP, DNS
#   through the embedded resolver and straight to a public one, every
#   port the host listens on at a wildcard address or that gateway, and
#   TCP 80 and 443 there always.
# Every failure to ask refuses too. LOCAL (pk-local) has no off-site target
# and no host firewall rule, so there the same checks only report.
engine_fixed() {
    # Whether Docker Engine version $1 has the CVE-2024-29018 fix and the
    # health checks' start_interval: 26.0.0 or later, or 25.0.5 or a later
    # 25. 23.0.11 has the fix too, but not start_interval, so Compose
    # refuses to start the services there (#3560). The updater's check of a
    # host has the same floors (host/needs.py).
    # Only a `+` suffix (build metadata, such as a distribution's `+dfsg1`)
    # may follow the three numbers: a `-` suffix is a pre-release in
    # semantic versioning (-rc1, -RC1, -beta.1, -dev) and `~` is how Debian
    # packages spell one (~rc1, ~beta), so either refuses, whatever its
    # case.
    local major minor patch
    [[ $1 =~ ^([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})(\+[0-9A-Za-z.+]*)?$ ]] || return 1
    major=$((10#${BASH_REMATCH[1]})) minor=$((10#${BASH_REMATCH[2]})) patch=$((10#${BASH_REMATCH[3]}))
    if [ "$major" -ge 26 ]; then return 0; fi
    case "$major" in
        25) [ "$minor" -gt 0 ] || [ "$patch" -ge 5 ] ;;
        *) return 1 ;;
    esac
}
compose_new_enough() {
    # Whether Docker Compose version $1 is 2.24.0 or later, the first that
    # sends start_interval to the Engine (#3560). The floor and the form of
    # a version are those of the updater's check of a host (host/needs.py).
    # Any suffix may follow the three numbers, so a pre-release counts as
    # its release: distributions' own suffixes start with the same signs
    # (+ds1, -0ubuntu1), and no security fix depends on this one.
    [[ $1 =~ ^v?([0-9]+)\.([0-9]+)\.[0-9]+([+~-].*)?$ ]] || return 1
    [ "${BASH_REMATCH[1]}" -gt 2 ] ||
        { [ "${BASH_REMATCH[1]}" -eq 2 ] && [ "${BASH_REMATCH[2]}" -ge 24 ]; }
}
input_drop_unit=stewardship-offline-input-drop.service
input_drop_first() {
    # input_drop_first BLOCK: whether `iptables -S INPUT` on stdin has the
    # one-shot networks' drop, exactly `-A INPUT -s BLOCK -j DROP`, ahead of
    # every rule that could admit traffic from BLOCK. A drop in the filter
    # table's INPUT chain is final for that packet whatever other tables or
    # nftables chains do, so only the rules before it matter. An earlier
    # rule cannot admit BLOCK when it drops or rejects, has no target (it
    # only counts), matches loopback only (-i lo) or a source that does not
    # overlap BLOCK. Anything else before it (an ACCEPT, a jump to ufw's or
    # another chain, a RETURN, a negated match) is printed and fails, since
    # proving what such a rule admits would mean following chains: insert
    # the drop first instead (the runbook's unit does). Quoted strings (rule
    # comments) are blanked first, so a comment cannot look like a match.
    awk -v block="$1" '
        function ip(a,   p) { split(a, p, "."); return ((p[1] * 256 + p[2]) * 256 + p[3]) * 256 + p[4] }
        function overlaps(cidr,   c, len, size) {
            split(cidr, c, "/")
            len = (c[2] == "" ? 32 : c[2] + 0)
            if (len > blen) len = blen
            size = 2 ^ (32 - len)
            return int(ip(c[1]) / size) == int(start / size)
        }
        BEGIN { split(block, b, "/"); blen = b[2] + 0; start = ip(b[1]) }
        $1 != "-A" || $2 != "INPUT" { next }
        $0 == "-A INPUT -s " block " -j DROP" { found = 1; exit }
        {
            rule = $0
            gsub(/"[^"]*"/, "\"\"")
            target = ""
            harmless = 0
            for (i = 3; i <= NF; i++) {
                negated = ($(i - 1) == "!")
                if ($i == "-j" || $i == "-g") target = $(i + 1)
                if ($i == "-i" && $(i + 1) == "lo" && !negated) harmless = 1
                if ($i == "-s" && !negated && !overlaps($(i + 1))) harmless = 1
            }
            if (target == "" || target == "DROP" || target == "REJECT") harmless = 1
            if (!harmless) { print rule; admits = 1 }
        }
        END { exit !(found && !admits) }
    '
}
input_drop_persisted() {
    # Whether the runbook's unit is enabled and its ExecStart inserts the
    # drop for BLOCK ($1, already checked to be digits, dots and a prefix
    # length) first, so the rule comes back ahead of ufw's at every boot.
    local unit
    layout_limited 30 "asking systemd whether $input_drop_unit is enabled" \
        systemctl is-enabled --quiet "$input_drop_unit" || return 1
    unit=$(layout_limited 30 "reading $input_drop_unit" systemctl cat "$input_drop_unit") || return 1
    grep -qE "^ExecStart=[^#]* -I INPUT 1 -s ${1//./\\.} -j DROP\$" <<<"$unit"
}
gateway_listeners() {
    # gateway_listeners GATEWAY: the host's listening TCP and UDP ports at a
    # wildcard address or at GATEWAY, from `ss -Htlnu` on stdin, as one
    # comma-separated tcp:PORT,udp:PORT list. TCP 80 and 443 are always in
    # it: Caddy's ports are published there, and with Docker's userland
    # proxy turned off a published port has no listener for `ss` to show
    # (Docker forwards it by NAT instead, which the INPUT drop does not see).
    awk -v gw="$1" '
        BEGIN { seen["tcp:80"] = 1; seen["tcp:443"] = 1 }
        {
            listening = $5
            n = split(listening, part, ":")
            port = part[n]
            address = substr(listening, 1, length(listening) - length(port) - 1)
            sub(/%.*/, "", address)
            if (port !~ /^[0-9]+$/) next
            if (address == "0.0.0.0" || address == "*" || address == "[::]" || address == gw)
                seen[$1 ":" port] = 1
        }
        END { for (item in seen) print item }
    ' | sort -u | paste -sd, -
}
if has_command "$new_commands" egress-probe; then
    step "1. Checking that the backup profile has no route out"
    contract_problems=()
    if ! has_command "$running_commands" upload; then
        contract_problems+=("The running image ${previous:-unknown} has no off-site uploader: deploy the expand release (the one that adds 'upload') first, prove the uploader and install its cron line (docs/guides/stewardship-backup-runbook.md#the-uploaders-cron-line), then this one.")
    fi
    uploader_cron=$(uploader_cron_lines)
    if [ -z "$uploader_cron" ]; then
        contract_problems+=("This host's cron runs no off-site uploader line, so off-site copies would stop with this release: install it first, in the form the runbook gives (docs/guides/stewardship-backup-runbook.md#the-uploaders-cron-line).")
    else
        echo "    this host's cron runs the off-site uploader:"
        while read -r line; do echo "    | $line"; done <<<"$uploader_cron"
    fi
    # Every question below is bounded and an expired limit logged (what,
    # the limit, the elapsed time) by layout_limited; a failure to answer
    # refuses like a wrong answer.
    engine=$(layout_limited 30 "asking Docker Engine for its version" \
        docker version --format '{{.Server.Version}}') || engine=""
    if engine_fixed "$engine"; then
        echo "    Docker Engine ${engine} has the embedded-DNS fix for internal networks"
    else
        contract_problems+=("Docker Engine '${engine:-unknown}' will not do: 26.0.0 or later is needed (or 25.0.5 or a later 25), not a pre-release. An older one cannot start the site, or lets a container that should have no internet access send data out (CVE-2024-29018). Upgrade it, with the Administrator's approval (docs/guides/stewardship-backup-runbook.md#upgrading-docker-engine).")
    fi
    compose_version=$(layout_limited 30 "asking Docker Compose for its version" \
        docker compose version --short) || compose_version=""
    if compose_new_enough "$compose_version"; then
        echo "    Docker Compose ${compose_version} is new enough for the services' health checks"
    else
        contract_problems+=("Docker Compose '${compose_version:-unknown}' will not do: 2.24.0 or later is needed. With an older one each service takes a minute to count as healthy, so the upgrade's downtime is much longer. Upgrade it, with the Administrator's approval (docs/guides/stewardship-backup-runbook.md#upgrading-docker-engine).")
    fi
    offline=$(jq -r '.deployment.runtime_network.offline // "172.29.242.0/24"' "$services/web.yaml")
    [[ $offline =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/(24|25)$ ]] ||
        { echo "Could not read runtime_network.offline ($offline); refusing." >&2; exit 1; }
    drop_help="install it with the runbook's unit, with the Administrator's approval (docs/guides/stewardship-backup-runbook.md#the-hosts-input-drop)"
    if ! input_chain=$(layout_limited 30 "listing the host's INPUT chain" iptables -w 5 -S INPUT); then
        contract_problems+=("Could not list the host's INPUT chain (iptables -S INPUT) to find the one-shot networks' drop ($offline).")
    elif ! admitting=$(input_drop_first "$offline" <<<"$input_chain"); then
        if [ -n "$admitting" ]; then
            contract_problems+=("The host's INPUT drop for the one-shot networks ($offline) is missing or comes after a rule that could admit them: $(paste -sd';' - <<<"$admitting"). Put it first: sudo systemctl restart $input_drop_unit, or $drop_help.")
        else
            contract_problems+=("The host has no INPUT drop for the one-shot networks ($offline): $drop_help.")
        fi
    elif ! input_drop_persisted "$offline"; then
        contract_problems+=("The host's INPUT drop for the one-shot networks ($offline) is not persisted: $input_drop_unit is not enabled or does not insert that block first; $drop_help.")
    else
        echo "    the host drops traffic from the one-shot networks ($offline) to itself, ahead of any rule that could admit them, and $input_drop_unit keeps it"
    fi
    probe_network="${project}_offline-backup-worker"
    internal=$(layout_limited 30 "inspecting $probe_network" \
        docker network inspect --format '{{.Internal}}' "$probe_network") || internal=""
    gateway=$(layout_limited 30 "reading the gateway of $probe_network" docker network inspect \
        --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}' "$probe_network") || gateway=""
    probe_note=""
    if [ "$without_internet" = 1 ]; then
        # The name is not looked up: the probe gets one of its own fixed
        # addresses, so that it still asks everything on this side (the
        # embedded resolver, the host's ports and IPv6), and says so.
        google=8.8.8.8 probe_note=" (without the internet)"
    else
        google=$(layout_limited 30 "resolving www.googleapis.com" getent ahostsv4 www.googleapis.com |
            awk 'NR == 1 { print $1 }') || google=""
        # Nor does a dead link stop the updater from going back (#4116).
        [ -n "$google" ] || [ "$going_back" = 0 ] ||
            google=8.8.8.8 probe_note=" (without the internet)"
    fi
    if sockets=$(layout_limited 30 "listing the host's listening ports" ss -Htlnu); then
        listeners=$(gateway_listeners "$gateway" <<<"$sockets")
    else
        listeners="unreadable"
    fi
    if [ "$internal" != true ] || ! [[ $gateway =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
        contract_problems+=("Could not read the backup worker's internal network $probe_network (internal: ${internal:-unknown}, gateway: ${gateway:-unknown}); run one backup on the current release, then repeat.")
    elif ! [[ $google =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
        stuck_on_internet=1
        contract_problems+=("The host could not resolve www.googleapis.com for the egress probe.")
    elif [ "$listeners" = unreadable ]; then
        contract_problems+=("Could not list the host's listening ports (ss -Htlnu) for the egress probe.")
    else
        # Named, so a kill at the limit (logged by `limited`) or a signal's
        # trap removes the container; its answer goes through a file, not
        # $(...), where a signal's trap would run only once it ended.
        oneoff_name=$oneoff_prefix-egress-probe
        probe_rc=0
        # shellcheck disable=SC2054 # the tmpfs options are one comma-separated word
        limited 120 "the egress probe" docker run --rm --init ${no_pull[@]+"${no_pull[@]}"} --name "$oneoff_name" \
            --network "$probe_network" --user 10001:10001 --read-only --cap-drop ALL \
            --security-opt no-new-privileges:true \
            --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
            "$image" egress-probe --gateway "$gateway" --google-address "$google" \
            --listen "$listeners" --engine-version "${engine:-0.0.0}" </dev/null \
            >"$work/egress-probe.out" 2>"$work/egress-probe.err" || probe_rc=$?
        probed=$(cat "$work/egress-probe.out")
        oneoff_name=""
        # Its error output (a refused argument, Docker's own complaint) goes
        # into the log: the probe prints nothing secret, only its arguments.
        if [ -s "$work/egress-probe.err" ]; then
            echo "    egress probe's error output:" >&2
            sed 's/^/    | /' "$work/egress-probe.err" >&2
        fi
        echo "    egress probe$probe_note: ${probed:-no result}"
        echo "$(date -u +%FT%TZ) egress probe$probe_note: ${probed:-no result}" >>"$logdir/stewardship-backup.log"
        closed=$(jq -r '.closed' <<<"$probed" 2>/dev/null || true)
        if [ "$probe_rc" -eq 3 ] || [ "$closed" = false ]; then
            contract_problems+=("The egress probe reached $(jq -r '.reached | join(", ")' <<<"$probed" 2>/dev/null || echo 'something') from the backup worker's network: close that route (docs/guides/stewardship-backup-runbook.md#no-route-out-for-the-backup-profile).")
        elif [ "$probe_rc" -ne 0 ] || [ "$closed" != true ]; then
            contract_problems+=("The egress probe did not answer (exit $probe_rc).")
        else
            echo "    the backup worker's network reaches nothing outside$probe_note"
        fi
    fi
    if [ "${#contract_problems[@]}" -gt 0 ]; then
        for problem in "${contract_problems[@]}"; do echo "$problem" >&2; done
        if [ "$profile" = production ]; then
            echo "Nothing was stopped or changed; refusing." >&2
            exit 1
        fi
        echo "    LOCAL: the checks above only report here; continuing" >&2
    fi
fi

uploader_login=pk_stewardship_backup_uploader
uploader_recovery="docs/guides/stewardship-backup-runbook.md#uploader-lost-file-recovery"
if has_command "$new_commands" uploader-password-check; then
    # The off-site uploader's password (#235, operations specification,
    # "Uploader password"): step 4's database-grants refuses a login whose
    # file is missing or does not match the cluster's stored verifier, but
    # only after the full stop. So, read-only and before anything stops: no
    # login yet is nothing to check (step 4 creates it); a login needs its
    # file and the new image's `match`. The query's own failure refuses too
    # and is never read as "no login" (the exit status, and exactly 0 or 1).
    step "1. Checking the off-site uploader's password file"
    read_only=(-e PGOPTIONS='-c default_transaction_read_only=on')
    count=$(limited "$query_limit" "asking whether the off-site uploader's login exists" \
        "${dc[@]}" exec -T "${read_only[@]}" postgres \
        psql -U pk_stewardship_operator -d "$database" -At -v ON_ERROR_STOP=1 -c \
        "SELECT count(*) FROM pg_authid WHERE rolname='$uploader_login'" </dev/null 2>/dev/null) ||
        { echo "Could not ask the database whether the off-site uploader's login exists; refusing." >&2; exit 1; }
    case "$count" in
        0) echo "    no uploader login yet: step 4's database-grants creates it" ;;
        1)
            # The verifier goes from psql to the check through a file in
            # this run's owner-only work directory, never through the log.
            limited "$query_limit" "reading the off-site uploader's stored password" \
                "${dc[@]}" exec -T "${read_only[@]}" postgres \
                psql -U pk_stewardship_operator -d "$database" -At -v ON_ERROR_STOP=1 -c \
                "SELECT coalesce(rolpassword,'') FROM pg_authid WHERE rolname='$uploader_login'" \
                </dev/null >"$work/uploader.verifier" 2>/dev/null ||
                { echo "Could not read the off-site uploader's stored password; refusing." >&2; exit 1; }
            # Named like a one-off, so a kill (or a signal's trap, through
            # stop_oneoff) removes the container itself: killing only the
            # docker run client leaves it running. A kill is logged with
            # what, the limit and the elapsed time (`limited`), and still
            # refuses below (answer: none). The answer goes through a file,
            # not $(...), where a signal's trap would run only once it ended.
            oneoff_name=$oneoff_prefix-uploader-password-check
            check_rc=0
            limited 120 "the off-site uploader's password check" docker run -i --rm --init --network none \
                ${no_pull[@]+"${no_pull[@]}"} --name "$oneoff_name" \
                --user 10001:10001 --read-only --cap-drop ALL \
                --security-opt no-new-privileges:true \
                --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
                --mount "type=bind,source=$root,target=$root,readonly" \
                --mount "type=bind,source=$yaml,target=/run/operator.yaml,readonly" \
                "$image" uploader-password-check --config /run/operator.yaml \
                <"$work/uploader.verifier" >"$work/uploader.answer" 2>/dev/null || check_rc=$?
            rm -f "$work/uploader.verifier"
            answer=$(cat "$work/uploader.answer")
            [ "$check_rc" -ne 124 ] && [ "$check_rc" -ne 137 ] || answer=""
            oneoff_name=""
            if [ "$answer" != match ]; then
                echo "The off-site uploader's password file is missing or does not match the" >&2
                echo "database's login ${uploader_login} (answer: ${answer:-none}). Nothing was" >&2
                echo "stopped or changed. Follow the uploader lost-file recovery in" >&2
                echo "$uploader_recovery, then repeat." >&2
                exit 1
            fi
            echo "    the uploader's password file matches its login" ;;
        *) echo "Unexpected answer about the off-site uploader's login ($(head -1 <<<"$count")); refusing." >&2
           exit 1 ;;
    esac

    # Docker refuses a network whose subnet overlaps another, but only at
    # the full stop's `up`, after PostgreSQL has stopped. So the uploader's
    # one-shot network, new with this release, is compared now with every
    # other Docker network and with the host's routes. Its /28 is slice 5
    # of runtime_network.offline (tests tie the index to OFFLINE_PROFILES).
    # Once Docker runs the project's own network with that subnet there is
    # nothing to create, so later upgrades skip the comparison.
    offline=$(jq -r '.deployment.runtime_network.offline // "172.29.242.0/24"' "$services/web.yaml")
    [[ $offline =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/(24|25)$ ]] ||
        { echo "Could not read runtime_network.offline ($offline); refusing." >&2; exit 1; }
    ip_number() {
        # A dotted IPv4 address as one number.
        local a b c d
        IFS=. read -r a b c d <<<"$1"
        echo $(( (a << 24) | (b << 16) | (c << 8) | d ))
    }
    ip_text() {
        echo "$(( ($1 >> 24) & 255 )).$(( ($1 >> 16) & 255 )).$(( ($1 >> 8) & 255 )).$(( $1 & 255 ))"
    }
    overlaps() {
        # Whether the IPv4 CIDR $1 overlaps the uploader's /28.
        local address=${1%/*} bits=28 mask
        [[ $1 == */* ]] && bits=${1#*/}
        [[ $address =~ ^[0-9]+(\.[0-9]+){3}$ ]] && [[ $bits =~ ^[0-9]+$ ]] || return 1
        [ "$bits" -le 28 ] || bits=28
        mask=$(( (0xFFFFFFFF << (32 - bits)) & 0xFFFFFFFF ))
        [ $(( $(ip_number "$address") & mask )) -eq $(( uploader_base & mask )) ]
    }
    uploader_base=$(( $(ip_number "${offline%/*}") + 5 * 16 ))
    uploader_subnet="$(ip_text "$uploader_base")/28"
    own="${project}_offline-backup-uploader"
    ours=$(limited "$query_limit" "inspecting $own" \
        docker network inspect --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$own" 2>/dev/null || true)
    if [ "${ours% }" = "$uploader_subnet" ]; then
        echo "    the uploader's network $uploader_subnet already exists"
    else
        command -v ip >/dev/null ||
            { echo "Cannot read the host's routes (no ip command) to check $uploader_subnet; refusing." >&2; exit 1; }
        clashes=()
        ids=$(limited "$query_limit" "listing Docker's networks" docker network ls --quiet --no-trunc) ||
            { echo "Could not list Docker's networks to check $uploader_subnet; refusing." >&2; exit 1; }
        if [ -n "$ids" ]; then
            # shellcheck disable=SC2086 # one network id per word
            subnets=$(limited "$query_limit" "reading Docker's network subnets" \
                docker network inspect --format '{{.Name}}{{range .IPAM.Config}} {{.Subnet}}{{end}}' $ids) ||
                { echo "Could not read Docker's network subnets to check $uploader_subnet; refusing." >&2; exit 1; }
            while read -r name ranges; do
                # The project's own offline networks are kept apart by the
                # renderer; the uploader's own is handled above.
                case "$name" in "${project}_offline-"*) continue ;; esac
                for range in $ranges; do
                    if overlaps "$range"; then clashes+=("Docker network $name ($range)"); fi
                done
            done <<<"$subnets"
        fi
        routes=$(ip -4 route show) ||
            { echo "Could not read the host's routes to check $uploader_subnet; refusing." >&2; exit 1; }
        while read -r first second _; do
            case "$first" in
                "" | default) continue ;;
                blackhole | unreachable | prohibit | throw | unicast | local | broadcast | multicast | anycast) destination=$second ;;
                *) destination=$first ;;
            esac
            [ "$destination" != default ] || continue
            if overlaps "$destination"; then clashes+=("host route $destination"); fi
        done <<<"$routes"
        if [ "${#clashes[@]}" -gt 0 ]; then
            echo "The off-site uploader's network $uploader_subnet (slice 5 of runtime_network.offline" >&2
            echo "$offline) overlaps: ${clashes[*]}. Docker would refuse it at the full stop," >&2
            echo "after PostgreSQL stopped. Nothing was stopped or changed. Move or remove the" >&2
            echo "conflicting network or route named above, then repeat. Do not change" >&2
            echo "runtime_network.offline: on an existing deployment retarget-image refuses any" >&2
            echo "change to it (only the image may change)." >&2
            exit 1
        fi
        echo "    the uploader's network $uploader_subnet overlaps no Docker network or host route"
    fi
fi

step "1. Stopping the background services (web keeps serving)"
running=$(limited "$query_limit" "listing the running services" "${dc[@]}" ps --services --status running) ||
    unanswered "which services run"
# Between two tries, Docker calls a service that fails again and again
# "restarting", not running. It is stopped too: a try at the wrong second would
# hold the startup interlock, and the offline step refuse with the site down
# (#4091). Asked second, so that one that starts in between is not missed.
alive=$(limited "$query_limit" "listing the services that run or restart" "${dc[@]}" ps --services --status restarting --status running) ||
    unanswered "which services run"
background=$(grep -vxE "web|caddy|$not_ours" <<<"$running" || true)
looping=$(grep -vxE "web|caddy|$not_ours" <<<"$alive" | grep -vxF "$running" || true)
looping=${looping//$'\n'/ }
# Not among those that a person may have stopped.
mapfile -t idle < <(without_looping ${idle[@]+"${idle[@]}"})
restart_background() {
    # Abandon the run before anything was retargeted: bring the services
    # that were stopped back, unless web was already down when the run
    # began (a repeated run; see `resumed`), when nothing is started.
    [ "$resumed" = 0 ] || return 0
    start_looping
    # shellcheck disable=SC2086
    [ -z "$background" ] || start_again "restarting the background services" $background
}
announce phase=background
phase=background
# shellcheck disable=SC2086 # one service name per word
[ -z "$background$looping" ] ||
    compose_quiet "$stop_limit" "stopping the background services" stop $background $looping
if [ "$testing_mail" = 1 ]; then
    # A failure restarts the background services (the EXIT trap).
    testing_mail_settled "Nothing was changed." || exit 1
fi

# BEGIN upgrade lock (#3622). tests/stewardship/test_database_layout.py runs
# this block, with the off-site copy lock's, against util-linux flock.
# The upgrade lock and the startup interlock (#3622; operations
# specification, "Backup"). A backup holds the interlock shared, and the
# offline step's commands take it exclusively and refuse at once if anything
# holds it; that refusal comes after `phase=offline`, so a backup that cron
# starts after step 1's would fail the run with the site left down, though
# nothing changed. So from just after step 1's backup this run holds the
# upgrade lock, which every backup of a release that has it takes
# shared before the interlock and keeps until it has let the interlock go,
# and does not start while this run holds it; and just before the offline
# step it checks that nothing else holds the interlock.
upgrade_lock_take() {
    # upgrade_lock_take DIR SECONDS: hold the upgrade lock, an exclusive
    # flock on the configuration directory DIR, for the rest of the run on
    # descriptor 8, which `limited` and `oneoff` close for the calls they
    # run (the few direct "$timeout_cmd" calls keep it, as they keep the
    # copy lock's 9: each is a short client under its own limit, so after a
    # killed shell one holds the lock, and backups skip, until that limit
    # at most). It waits at most SECONDS for a backup that began before it,
    # logging an expired wait with what, the limit and the elapsed time,
    # and returning 75 (flock's), and any other flock failure with its
    # status. The open descriptor must be the directory at that name, as
    # copy_lock_take checks. Returns non-zero, having said why, on every
    # refusal: 75 for the expired wait alone.
    local dir=$1 limit=$2 started rc
    { [ -d "$dir" ] && [ ! -L "$dir" ]; } ||
        { echo "The configuration directory $dir is not a directory." >&2; return 1; }
    if ! exec 8<"$dir"; then
        echo "Could not open the upgrade lock on $dir." >&2
        return 1
    fi
    if ! { [ -d /dev/fd/8 ] && copy_lock_same 8 "$dir"; }; then
        exec 8<&-
        echo "The configuration directory $dir is not a directory." >&2
        return 1
    fi
    started=$(date -u +%s)
    rc=0
    flock -E 75 -w "$limit" 8 || rc=$?
    if [ "$rc" -eq 75 ]; then
        echo "TIMEOUT: waiting for the upgrade lock on $dir gave up after $(($(date -u +%s) - started))s (limit ${limit}s)" >&2
        return 75
    elif [ "$rc" -ne 0 ]; then
        echo "FAILED: flock on the upgrade lock on $dir exited with status $rc after $(($(date -u +%s) - started))s" >&2
        return 1
    fi
}
interlock_free() {
    # interlock_free FILE: whether nothing holds the startup interlock FILE,
    # taken exclusively without waiting, as the offline commands take it,
    # and let go at once. Returns non-zero, having said why, otherwise.
    #
    # As copy_lock_take does, it locks a descriptor this shell opened, not
    # the name: `<` never creates a missing file, and the open descriptor
    # must be the plain file at that name, by device and inode, so a link
    # swapped in after the check refuses instead of being followed. The
    # descriptor is 10, since 3 to 9 are taken (3 the log, 4 to 6 the
    # updater's locks, 7 the wait for every command under the updater, 8
    # and 9 the upgrade and copy locks), and it is closed before this
    # returns, so no later call inherits it.
    local lock=$1 rc=0
    { [ -f "$lock" ] && [ ! -L "$lock" ]; } ||
        { echo "The startup interlock $lock is not a plain file; nothing was retargeted." >&2; return 1; }
    if ! exec 10<"$lock"; then
        echo "Could not open the startup interlock $lock; nothing was retargeted." >&2
        return 1
    fi
    if ! { [ -f /dev/fd/10 ] && copy_lock_same 10 "$lock"; }; then
        exec 10<&-
        echo "The startup interlock $lock is not a plain file; nothing was retargeted." >&2
        return 1
    fi
    flock -n -E 75 10 || rc=$?
    exec 10<&-
    if [ "$rc" -eq 75 ]; then
        echo "Something still holds the startup interlock $lock: a backup or another one-off" >&2
        echo "container of a release before the upgrade lock, or a command a person runs. The" >&2
        echo "retarget would refuse; nothing was retargeted. Try again once it has ended." >&2
        echo "Find it with: sudo fuser -v $lock" >&2
        return 1
    elif [ "$rc" -ne 0 ]; then
        echo "FAILED: flock on the startup interlock $lock exited with status $rc; nothing was retargeted." >&2
        return 1
    fi
}
# END upgrade lock (#3622).

step "1. Backup (required) and its off-host copy"
share_copy_window
# A repeated users upgrade (#952) whose earlier run already retargeted to
# this image may find that run's base migration stopped partway, with
# migrations outside the swap pending, which the backup refuses. Asked to
# resume, the backup then reports that run's step-1 backup (recent, the
# restore point of this upgrade) instead of taking one; in any other state
# it backs up as usual. The worker runs the image the documents name, so
# the option is passed only once they name this one.
backup_args=()
if [ "$users_upgrade" = 1 ] && [ "$resumed" = 1 ] && [ "$previous" = "$image" ]; then
    backup_args=(backup --config "$services/backup-worker.yaml" --users-upgrade-resume)
fi
# Through `oneoff`, named, limited (backup_limit) and logged, so a hung
# backup is killed and its container removed by name, as is one a signal
# interrupts; its result line is the last one that is not a debug log line.
oneoff "$backup_limit" "the pre-upgrade backup" backup backup-worker \
    ${backup_args[@]+"${backup_args[@]}"} >/dev/null || true
backup=$(grep -v '"DEBUG"' "$work/oneoff.out" | tail -1 || true)
echo "    $backup"
echo "$(date -u +%FT%TZ) $backup" >>"$logdir/stewardship-backup.log"
# LOCAL refuses every off-host target, so its backup reports the copy as
# not_configured; the backup itself is still required (specification,
# "Operator script"). Production accepts nothing but an uploaded copy.
# `|| true`: a backup line that is not JSON (the worker refused before it
# printed one) must reach the abandon message below, not end the run here.
offsite=$(jq -r '.offsite.state' <<<"$backup" 2>/dev/null || true)
offsite_ok=0
case "$profile:$offsite" in
    production:uploaded | local:uploaded | local:not_configured) offsite_ok=1 ;;
esac
recorded=$(jq -r '.backup_recorded' <<<"$backup" 2>/dev/null || true)
if [ "$recorded" != true ] && [ "${#backup_args[@]}" -gt 0 ] &&
    [ "$(jq -r '.backup_reused' <<<"$backup" 2>/dev/null || true)" = true ]; then
    # Recorded in stewardship-backup.log (above) and said here.
    echo "    REUSED BACKUP: the earlier run's base migration stopped partway; its backup of"
    echo "    $(jq -r '.reused_backup.completed_at' <<<"$backup") (manifest $(jq -r '.reused_backup.manifest_digest' <<<"$backup")) stays this upgrade's restore point"
    recorded=true
fi
# The upgrade lock (#3622, above), from here to the end of the run: taken only
# once this run's own backup has ended, since that backup takes it too, and
# before the off-site copy, so that a backup cron starts meanwhile does not.
# A backup that began before it is waited for, within the copy's limit; an
# expiry abandons the run before web stops (the EXIT trap restarts the
# background services). The directories come from web.yaml, as the copy
# lock's does, read now so that a refusal comes before web stops.
if [ "$recorded" = true ]; then
    config_dir=$(jq -er '.deployment.paths.config' "$services/web.yaml" 2>/dev/null) ||
        { echo "Could not read the configuration directory from $services/web.yaml; abandoning the $mode." >&2; exit 1; }
    run_dir=$(jq -er '.deployment.paths.run' "$services/web.yaml" 2>/dev/null) ||
        { echo "Could not read the run directory from $services/web.yaml; abandoning the $mode." >&2; exit 1; }
    share_copy_window
    step "1. Holding the upgrade lock: no backup starts until this run ends"
    # Only an expired wait (75) means a backup still runs; every other
    # refusal has said what it was.
    rc=0
    upgrade_lock_take "$config_dir" "$copy_wait" || rc=$?
    if [ "$rc" -eq 75 ]; then
        echo "A backup that began during this $mode's own still runs; abandoning the $mode." >&2
        echo "Try again once it has ended." >&2
        exit 1
    elif [ "$rc" -ne 0 ]; then
        echo "Could not take the upgrade lock; abandoning the $mode." >&2
        exit 1
    fi
fi
backup_is_here() {
    # backup_is_here DIGEST: whether a set whose manifest has DIGEST is on this
    # server, with both sealed files as that manifest names them. The uploader
    # proves this before it copies a set; without a copy it is proved here.
    # Only plain files in directories named as a set's are read. A set that is
    # not whole, such as a damaged hand copy, does not hide another that is.
    local backups digest manifest
    [[ $1 =~ ^[0-9a-f]{64}$ ]] || return 1
    backups=$(jq -er '.deployment.paths.backups' "$services/web.yaml" 2>/dev/null) || return 1
    limited "$query_limit" "looking for the backup's manifest" find "$backups" -mindepth 2 -maxdepth 2 \
        -path '*/????????T??????Z/manifest.json' -type f -exec sha256sum {} + >"$work/manifests" || true
    while read -r digest manifest; do
        [ "$digest" = "$1" ] || continue
        jq -er --arg set "${manifest%/*}" \
            '.database, .files | "\(.sealed_sha256)  \($set)/\(.file)"' "$manifest" >"$work/backup.sums" || continue
        limited "$verify_limit" "checking the backup's files" \
            sha256sum --check --strict --quiet "$work/backup.sums" </dev/null && return 0
    done <"$work/manifests"
    return 1
}
go_on_without_copy() {
    # go_on_without_copy [MORE]: prove the backup whole on this server, or end
    # the run; then say that its off-site copy is still to come, and MORE.
    if ! backup_is_here "$(jq -r '.manifest_digest // .reused_backup.manifest_digest // empty' <<<"$backup" 2>/dev/null || true)"; then
        echo "The backup is not whole on this server; abandoning the $mode." >&2
        exit 1
    fi
    echo "    every file of the backup is as its manifest says"
    copy_note="is ONLY on this server. It has no off-site copy yet"
    [ "$(jq -r '.backup_reused' <<<"$backup")" != true ] ||
        copy_note="may be ONLY on this server, unless the earlier run that made it copied it off-site"
    copy_note="==> WARNING: this run's backup $copy_note. ${1-}Once the internet works, the off-site uploader's cron line copies it; check on the System health page that it did."
    offsite_ok=1 copy_missing=1
    echo "$copy_note"
    echo "$(date -u +%FT%TZ) $copy_note" >>"$logdir/stewardship-backup.log"
}
if [ "$recorded" = true ] && [ "$without_internet" = 1 ]; then
    step "1. Checking the backup on this server; its off-site copy comes later"
    go_on_without_copy
# The off-site uploader (#235, operations specification, "Scripted
# upgrades"): when the running image has its `upload` command and the
# running Compose file has its service, it copies the step-1 set, whatever
# the backup's own line said (on an expand topology the backup's copy can
# report busy because the uploader holds the lock). It waits at most 1800 s
# for a copy already running (an expiry is its own lock_timeout entry) and
# reports whether an uploaded row exists for that set's digest and the
# current folder, whichever run wrote it. Keyed on the command as well as
# the service, so an image between the two expand parts keeps the rule on
# the backup line above.
elif [ "$recorded" = true ] && has_command "$running_commands" upload &&
    jq -e '.services["backup-uploader"]' "$compose" >/dev/null 2>&1; then
    digest=$(jq -r '.manifest_digest // .reused_backup.manifest_digest // empty' <<<"$backup" 2>/dev/null || true)
    offsite_ok=0
    if [[ $digest =~ ^[0-9a-f]{64}$ ]]; then
        share_copy_window
        if [ "$going_back" = 1 ] && [ "$uploader_limit" -gt "$back_copy_limit" ]; then
            uploader_limit=$back_copy_limit
            [ "$copy_wait" -le $((uploader_limit - 30)) ] || copy_wait=$((uploader_limit - 30))
        fi
        step "1. Off-site copy by the uploader (waiting up to ${copy_wait}s for a running copy)"
        # Under the updater: a copy that cannot end in time is not begun.
        if [ "$uploader_limit" -lt 60 ]; then
            echo "The ${copy_window}s for the backup and its off-site copy are used up." >&2
            [ "$going_back" = 1 ] || { echo "Abandoning the $mode." >&2; exit 1; }
        fi
        # Not inside $(...): that subshell would hide the one-off's container
        # name and client from a signal's trap, which would also run only once
        # the copy ended. The result is the last line of its output (`oneoff`).
        uploaded=""
        stuck_on_internet=1
        [ "$resumed$under_update$profile" != 10production ] ||
            echo "    on a bad internet connection this can take hours. Ctrl-C on this server itself ends it, and the last lines then say how to go on. From another computer it ends only the view ($runbook, \"If an upgrade was interrupted\")"
        if [ "$uploader_limit" -ge 60 ] && oneoff "$uploader_limit" "the off-site uploader" uploader \
            backup-uploader upload --config "$services/backup-uploader.yaml" \
            --wait-lock "$copy_wait" --require-digest "$digest" >/dev/null; then
            uploaded=$(tail -1 "$work/oneoff.out")
        fi
        echo "    ${uploaded:-the uploader printed no result}"
        echo "$(date -u +%FT%TZ) uploader: ${uploaded:-no result}" >>"$logdir/stewardship-backup.log"
        required=$(jq -r '.required_copy // empty' <<<"$uploaded" 2>/dev/null || true)
        case "$profile:$required" in
            production:uploaded | local:uploaded | local:not_configured) offsite_ok=1 stuck_on_internet=0 ;;
        esac
        # These answers are about the database or the settings, not Drive.
        case "$(jq -r '.state // empty' <<<"$uploaded" 2>/dev/null || true)" in
            schema | unavailable | not_configured) stuck_on_internet=0 ;;
        esac
        if [ "$offsite_ok" -ne 1 ] && [ "$(jq -r '.state // empty' <<<"$uploaded" 2>/dev/null || true)" = busy ]; then
            echo "An off-site copy is still running (or offline work holds the interlock); try" >&2
            echo "again later. A whole catch-up can take up to four hours." >&2
        fi
    else
        echo "The backup line names no manifest digest for the uploader to copy." >&2
    fi
fi
# Where the updater goes back (header; HT-R-047, "Going back without the copy"),
# only the backup itself is required: the site is down, and the backup from the
# start of the same update is off-site.
if [ "$recorded" = true ] && [ "$offsite_ok" -ne 1 ] && [ "$going_back" = 1 ]; then
    step "1. The off-site copy did not succeed: checking the backup on this server"
    go_on_without_copy "The backup from the start of this update is off-site. "
    announce copy=missing
fi
if [ "$recorded" != true ] || [ "$offsite_ok" -ne 1 ]; then
    # The EXIT trap restarts the background services (phase background).
    echo "The backup did not complete with its off-host copy; abandoning the $mode." >&2
    if [ "$resumed" = 1 ] && [ "$users_upgrade" = 0 ]; then
        echo "If an earlier run of the users release stopped in its step 4, repeat it with the" >&2
        echo "STEWARDSHIP_USERS_* variables (runbook, Users upgrade)." >&2
    fi
    exit 1
fi

# The off-site copy lock (#235, "Offline work"), held from here to the end
# of the run on the backups directory, so a cron uploader exits at the lock
# rather than reaching the interlock, and no copy writes outcome rows while
# the database is offline. It waits, bounded and logged, for a copy that
# started since the step-1 copy; an expiry abandons the run like a busy
# backup (the EXIT trap restarts the background services).
step "1. Holding the off-site copy lock for the offline work"
copy_backups=$(jq -er '.deployment.paths.backups' "$services/web.yaml" 2>/dev/null) ||
    { echo "Could not read the backups directory from $services/web.yaml; abandoning the $mode." >&2; exit 1; }
share_copy_window
stop_uploads() {
    # Stop every off-site copy that still runs: cron may have started one of the
    # same backup, which on a bad line holds the lock for up to four hours.
    # Nothing is lost by it, since a later one copies the set again.
    local ids
    ids=$(limited "$query_limit" "finding the off-site copy that runs" docker ps --quiet \
        --filter "label=com.docker.compose.project=$project" \
        --filter "label=com.docker.compose.service=backup-uploader") && [ -n "$ids" ] || return 1
    echo "    stopping the off-site copy that holds the lock; a later one makes it again"
    # shellcheck disable=SC2086 # one container id per word
    limited "$query_limit" "stopping the off-site copy that runs" docker stop -t 20 $ids >/dev/null
}
hold_copy_lock() {
    # Where the updater goes back, the site is down: the run waits for a copy
    # only briefly, then stops it and tries again, twice, since cron may start
    # the next one meanwhile. It tries again also when nothing was stopped: the
    # copy may have ended by itself just then.
    [ "$going_back" = 1 ] || { copy_lock_take "$copy_backups" "$copy_wait"; return; }
    [ "$copy_wait" -le "$offline_copy_wait" ] || copy_wait=$offline_copy_wait
    local _
    for _ in 1 2; do
        ! copy_lock_take "$copy_backups" "$copy_wait" || return 0
        stop_uploads || true
    done
    copy_lock_take "$copy_backups" "$copy_wait"
}
# Without the internet it is held since the start. Never taken twice once held:
# opening descriptor 9 again would let it go.
if [ "$without_internet" = 0 ] && ! hold_copy_lock; then
    echo "An off-site copy is still running and holds the copy lock; abandoning the $mode." >&2
    echo "Try again later (a whole catch-up can take up to four hours)." >&2
    exit 1
fi

# Step 2: the site is down from here; caddy serves its maintenance page.
last_look "    held; web stops next"
step "2. Stopping web"
announce phase=stopped
stopped_at=$(date -u +%s)
phase=stopped
compose_quiet "$stop_limit" "stopping web" stop web
alive=$(limited "$query_limit" "listing the services that run or restart" "${dc[@]}" ps --services --status restarting --status running) ||
    unanswered "which services run"
still=$(grep -vxE 'caddy|postgres|valkey' <<<"$alive" || true)
if [ -n "$still" ]; then
    echo "Online services restarted meanwhile ($still); stopping them too."
    # shellcheck disable=SC2086
    compose_quiet "$stop_limit" "stopping the online services that restarted" stop $still
fi

if [ "$testing_mail" = 1 ]; then
    # The last time 0215's refusal is asked (#205): web served until now, so
    # an Administrator could have started a go-live during the backup. With
    # nothing online it cannot change again before step 4. Nothing was
    # retargeted. A refusal starts the current release again (the EXIT
    # trap, phase stopped), except in a resumed run, where web was already
    # down and the trap starts nothing (the maintenance page stays up).
    if [ "$resumed" = 1 ]; then
        testing_mail_settled "Nothing was changed; nothing is started and the maintenance page stays up." || exit 1
    else
        testing_mail_settled "Nothing was changed; the current release starts again." || exit 1
    fi
fi

if [ "$mode" = rollback ]; then
    # The decisive run of the check, now that nothing online can change the
    # answer, comes before the retarget: a refusal here still has every
    # document pointing at the current release, so the EXIT trap simply
    # starts it again (phase stopped).
    step "2. Confirming the schema and grants match $image (a rollback never migrates)"
    check
    answer=$checked
    [ "$answer" = t ] || refuse_rollback "$answer"
    echo "    answer: t"
fi

# The startup interlock (#3622, above), the last thing before the point of no
# return: nothing of this run holds it now, and no backup takes it under the
# upgrade lock, so the retarget's own lease, which never waits, finds it free
# unless a one-off of an older release or a person's command holds it. Then
# the run ends here with nothing retargeted (phase stopped: everything starts
# again, or, after a run that left web down, the maintenance page stays up),
# not just after, with the site left down.
step "2. Checking that nothing holds the startup interlock"
interlock_free "$run_dir/startup.lock" || exit 1
last_look "    nothing holds it; the retarget is next"

step "3. Retargeting the image"
announce phase=offline
phase=offline
# Named like a one-off, so a kill at the limit or a signal's trap removes the
# container. An interrupted retarget is finished by running it again
# (runtime_retarget.retarget_image), which the repeated run does.
oneoff_name=$oneoff_prefix-retarget
rc=0
limited "$render_limit" "retarget-image" "${isolated[@]}" --name "$oneoff_name" \
    --mount "type=bind,source=$root,target=$root" \
    --mount "type=bind,source=$yaml,target=/run/operator.yaml,readonly" \
    ${switches[@]+"${switches[@]}"} "$image" retarget-image --config /run/operator.yaml --image "$image" || rc=$?
oneoff_name=""
[ "$rc" -eq 0 ] || exit "$rc"

if [ "$clock" = fake ]; then
    # The retarget re-rendered the faketime override with the derived image
    # names of the target image (the naming rule lives in the code, never
    # here); build whichever derived image is missing, as the VM half's `up`
    # does, before anything runs under the override. A rollback finds its
    # derived images already built. Under a time limit that says what ran,
    # the limit and the elapsed time if it expires.
    step "3. Building the missing fake-clock images for the retargeted override"
    dockerfile="$build/deploy/stewardship/Dockerfile.faketime"
    for service in web postgres valkey; do
        base=$(jq -r --arg s "$service" '.services[$s].image' "$compose")
        derived=$(jq -r --arg s "$service" '.services[$s].image' "$override")
        if limited "$query_limit" "inspecting $derived" docker image inspect "$derived" >/dev/null 2>&1; then
            echo "    $derived (already built)"
            continue
        fi
        [ -f "$dockerfile" ] || { echo "No packed Dockerfile.faketime at $dockerfile; the maintenance page stays up." >&2; exit 1; }
        started=$(date -u +%s)
        rc=0
        # TERM at the limit, KILL 30 s later (`limited`, which logs a kill).
        # The daemon may go on building after its client is killed.
        limited 900 "building $derived" docker build --quiet --file "$dockerfile" --build-arg "BASE=$base" \
            --tag "$derived" "$build/deploy/stewardship" >/dev/null || rc=$?
        if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $(( $(date -u +%s) - started )) -ge 900 ]; }; then
            exit 1
        elif [ "$rc" -ne 0 ]; then
            echo "FAILED: building $derived (exit $rc after $(( $(date -u +%s) - started ))s, limit 900s)" >&2
            exit 1
        fi
        echo "    $derived"
    done
fi

# The one-time full stop for PostgreSQL's connection sources (#2111;
# operations specification, "Rollout" and "Rollback"): when the retargeted
# Compose file's database networks or PostgreSQL's command differ from
# what Docker runs (the release that adds the source rules or, #2625, the
# one that renders max_locks_per_transaction, or a rollback past either),
# every container but caddy is removed and postgres and valkey start again
# with the rendered networks and command, before anything else needs them.
# Later upgrades find nothing to change. A failure leaves caddy's maintenance
# page up (phase offline), and the run is safe to repeat.
#
# The same full stop recreates postgres when its image moved (#3126). When
# only valkey's did, valkey is recreated alone and postgres keeps running,
# which takes seconds: the only services that sign in to it are stopped, no
# one-off has a route to it, and its data is a bind mount (pk-restore's step
# 8 recreates it the same way). Step 1 fetched the images and refused a move
# the data would not survive.
changes=$(layout_changes) ||
    { echo "Could not compare the database layout with what Docker runs; the maintenance page stays up." >&2; exit 1; }
compare_stores() {
    # Set postgres_move and valkey_move to what differs, or stop the run.
    image_change postgres "$(rendered_image postgres)" && postgres_move=$image_differs &&
        image_change valkey "$(rendered_image valkey)" && valkey_move=$image_differs && return 0
    echo "Could not compare the images postgres and valkey run with the rendered ones; the maintenance page stays up." >&2
    exit 1
}
compare_stores
if [ -n "$changes$postgres_move" ]; then
    if [ -n "$changes" ]; then
        step "3. Full stop: the database layout changes (networks or PostgreSQL's command)"
        printf '%s\n' "$changes" | sed 's/^/    /'
    else
        step "3. Full stop: PostgreSQL's image changes"
    fi
    for move in "$postgres_move" "$valkey_move"; do
        [ -z "$move" ] || echo "    $move"
    done
    full_stop || exit 1
    echo "    postgres and valkey run with the rendered networks and command"
elif [ -n "$valkey_move" ]; then
    step "3. Recreating valkey on its new image (postgres keeps running)"
    echo "    $valkey_move"
    if ! compose_quiet "$up_limit" "recreating valkey" \
        up --detach --wait --wait-timeout "$wait_timeout" --force-recreate --no-deps valkey; then
        echo "valkey did not start on its new image; caddy serves the maintenance page. Fix the" >&2
        echo "cause and repeat the $mode with the same digest, or roll back; see" >&2
        echo "$runbook#service-images-3126." >&2
        exit 1
    fi
fi
if [ -n "$changes$postgres_move$valkey_move" ]; then
    compare_stores
    if [ -n "$postgres_move$valkey_move" ]; then
        echo "postgres and valkey were recreated but do not run the rendered images; the maintenance page stays up:" >&2
        for move in "$postgres_move" "$valkey_move"; do
            [ -z "$move" ] || echo "    $move" >&2
        done
        exit 1
    fi
    limiter_note
fi

# PostgreSQL's per-login source rules (#2111): with the full stop above
# done, the retargeted rules are reloaded and checked before step 4 (the
# shared block, "PostgreSQL source rules check"). A retarget whose Compose
# file renders no hba_file (a rollback to a release before #2111) has no
# rules to reload.
hba_rules=$(hba_rendered)
if [ -z "$hba_rules" ]; then
    step "3. PostgreSQL source rules: none rendered for $image; nothing to reload"
else
    step "3. Reloading PostgreSQL's source rules"
    hba_render ||
        { echo "Could not render the hba check in $image; the maintenance page stays up." >&2; exit 1; }
    if ! hba_reload; then
        echo "The maintenance page stays up; fix forward or roll back ($runbook#rollback)." >&2
        exit 1
    fi
fi

if [ "$mode" = upgrade ]; then
    step "4. Migration"
    check
    answer=$checked
    if [ "$answer" = t ]; then
        echo "    skipped: the upgrade check answered t (schema and grants already match)"
    else
        echo "    running migration and grants: the check answered: $(head -3 <<<"$answer")"
        announce migrations=started
        # The System logs search's indexes (#765, migration file 0117) need
        # pg_trgm, and creating an extension needs CREATE on the database,
        # which only the operator superuser holds (runbook, Text search
        # extension). IF NOT EXISTS leaves an installed one alone, so this
        # runs before every migration; it takes well under a second. It runs
        # in the running postgres service (not a one-off), so `timeout`
        # alone limits it: an expired limit is logged with what ran, the
        # limit and the elapsed time, and the run stops with the page up.
        step "4. Text search extension (pg_trgm)"
        started=$(date -u +%s)
        rc=0
        extension=$("$timeout_cmd" --kill-after=10 60 ${without_locks[@]+"${without_locks[@]}"} \
            "${dc[@]}" exec -T postgres psql \
            -U pk_stewardship_operator -d "$database" -At -v ON_ERROR_STOP=1 \
            -c "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public" 2>&1) || rc=$?
        if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
            echo "TIMEOUT: installing the pg_trgm extension killed after $(( $(date -u +%s) - started ))s (limit 60s). The maintenance page" >&3
            echo "    stays up." >&3
            exit 1
        elif [ "$rc" -ne 0 ]; then
            echo "Could not install the pg_trgm extension: $(tail -3 <<<"$extension")" >&2
            exit 1
        fi
        echo "    pg_trgm is installed"
        # Every step-4 command runs under a time limit in a named one-off
        # container (`oneoff`): a migration or conversion that hangs is
        # killed, container and all, the kill is logged and the run stops
        # with the maintenance page up (phase offline). The limits are far
        # above any expected run (seconds to minutes).
        grants() {
            # grants STEP: database-grants as the operator-only provisioning profile.
            oneoff 600 "database-grants" "$1" database-provision database-grants \
                --config "$services/database-provision.yaml" --confirm-deployment "$uuid"
        }
        # Connection limits (#2333): the migration login checks its own limit
        # at startup, so a release that changes any login's limit sets them
        # all first. It changes no grant and needs no migrated table; with
        # the limits already right it changes nothing. A server too small
        # for them was refused in step 1, before anything stopped; should
        # it refuse here anyway (connection_budget_exceeded), no migration
        # has committed.
        step "4. Connection limits"
        oneoff 600 "database-grants --limits-only" limits database-provision database-grants \
            --limits-only --config "$services/database-provision.yaml" --confirm-deployment "$uuid"
        if [ "$users_upgrade" = 1 ]; then
            # The users upgrade's fixed order (#952): every migration but the
            # swap, the grants its conversion reads with, the preview, the
            # conversion, and then the rest. The admin-recovery commands run
            # on that base, so Admin-access recovery works at every step.
            recovery=(admin-recovery upgrade-users
                --config "$services/admin-recovery.yaml" --confirm-deployment "$uuid")
            step "4. Migration to the users upgrade's base"
            oneoff 1800 "the migration to the users upgrade's base" base-migration migration migrate \
                --config "$services/migration.yaml" --users-upgrade-base
            grants base-grants
            step "4. Users upgrade preview"
            oneoff 600 "the users upgrade preview" users-preview "${recovery[@]}" --preview
            step "4. Users upgrade (operation $STEWARDSHIP_USERS_OPERATION)"
            if ! oneoff 900 "the users upgrade" users-upgrade "${recovery[@]}" \
                --operation-id "$STEWARDSHIP_USERS_OPERATION" \
                --operator-name "$STEWARDSHIP_USERS_OPERATOR" --reason "$STEWARDSHIP_USERS_REASON" \
                --confirm-administrators "$STEWARDSHIP_USERS_ADMINISTRATORS"; then
                echo "The users upgrade did not complete: the new sign-in functions were not installed" >&2
                echo "and, unless the conversion activated before it stopped, the configuration keeps" >&2
                echo "its sign-in rules. Admin-access recovery works on this schema (runbook, Users" >&2
                echo "upgrade). Repeat the run with the same operation to resume it, or with a new" >&2
                echo "one after a refusal." >&2
                exit 1
            fi
            step "4. Migration after the users upgrade"
        fi
        if ! oneoff 1800 "the migration" migration migration; then
            if [ "$users_upgrade" = 0 ]; then
                # A release whose swap refuses an unconverted configuration
                # stops here; nothing of the swap was committed.
                echo "If the release notes announce the users upgrade, repeat the run with the" >&2
                echo "STEWARDSHIP_USERS_* variables (runbook, Users upgrade)." >&2
            fi
            # Report emails' migration refuses while digest work is open.
            echo "If it refused because a Daily or Weekly digest send is unfinished, see the" >&2
            echo "operations specification, Report email conversion." >&2
            # The digest retirement (#1834) refuses a database not yet
            # converted; step 1 checks for that, so this is the fallback.
            echo "If it refused because schedule definitions are still Daily or Weekly digests," >&2
            echo "the migrations before it (the conversion's 0161 and any later one up to the one" >&2
            echo "that refused) may already have committed: do not run the conversion on this" >&2
            echo "database. Restore the pre-upgrade backup with the previous" >&2
            echo "release first ($runbook#rollback), then upgrade through the release that" >&2
            echo "converts the digests (the same section)." >&2
            # The draft's Family links (#205) refuse an open go-live; step 1
            # checks for that, so this is the fallback.
            echo "If it refused because a go-live is in progress or a Family link preparation" >&2
            echo "is left (migration 0212), the migrations before it may already have" >&2
            echo "committed: restore the pre-upgrade backup with the previous release" >&2
            echo "($runbook#rollback), stop the go-live there, then upgrade again." >&2
            # Testing with the real Family credentials (#205) refuses
            # unsettled Testing mail too; step 1 checks for that twice.
            echo "If it refused because of Testing email still being sent or marked \"Not sure it" >&2
            echo "arrived\" (migration 0215): restore that backup the same way, settle the mail" >&2
            echo "there (Sent mail), then upgrade again." >&2
            exit 1
        fi
        grants grants
        announce migrations=finished
    fi
    # Report emails (#1786): the offline conversion of the Daily and Weekly
    # digests, after the migrations and grants of the release that brings
    # them. It takes no inputs, does nothing once nothing is left to
    # convert, and resumes an interrupted run, so it runs on every upgrade,
    # even one whose check answered t. Until it succeeds the services
    # refuse to start, so a failure stops here with the maintenance page up.
    step "4. Report email conversion"
    if ! oneoff 900 "the report email conversion" reports-upgrade admin-recovery upgrade-reports \
        --config "$services/admin-recovery.yaml" --confirm-deployment "$uuid"; then
        echo "The report email conversion did not complete; the services stay stopped." >&2
        echo "Fix the cause and repeat the run (operations specification, Report email" >&2
        echo "conversion)." >&2
        exit 1
    fi
else
    step "4. Migration: not repeated by a rollback"
fi

step "5. Refreshing the static files in place"
if [ "$profile" = local ]; then
    aside="$root/cache/static.${previous##*:}"
else
    aside="$root/cache/static.${previous:+${previous##*sha256:}}"
fi
[ -n "$previous" ] || aside="$root/cache/static.previous"
# Kept for a person to look at; nothing reads it, since it may be another
# release's (step 1). Copy to a temporary name first, so an interrupted copy
# never leaves half a tree under the digest's name (the tag's part after the
# colon for a LOCAL image).
if ! [ -e "$aside" ]; then
    rm -rf "$aside.tmp"
    cp -a "$root/cache/static" "$aside.tmp"
    mv "$aside.tmp" "$aside"
fi
trap 'echo "Static refresh failed partway: repeat the $mode, which collects the files again." >&2' ERR
find "$root/cache/static" -mindepth 1 -delete
# BSD find only warns when a delete fails; GNU find exits nonzero. Check the
# tree is really empty before copying over whatever is left.
[ -z "$(find "$root/cache/static" -mindepth 1 -print -quit)" ]
cp -a "$static_src/." "$root/cache/static/"
trap - ERR
rm -rf "$root/cache/static.next"
echo "    replaced tree kept at $aside"

step "6. Starting web"
web_ok=0 web_tried=1
compose_quiet "$up_limit" "starting web" up --detach --wait --wait-timeout "$wait_timeout" web && web_ok=1
if ! caddyfile_loaded; then
    echo "    Caddyfile changed: recreating caddy"
    compose_quiet "$up_limit" "recreating caddy" \
        up --detach --wait --wait-timeout "$wait_timeout" --force-recreate caddy || true
else
    compose_quiet "$up_limit" "starting caddy" up --detach --wait --wait-timeout "$wait_timeout" caddy || true
fi
echo "    web was down for $(( $(date -u +%s) - stopped_at ))s (healthy: $web_ok)"
else
    web_ok=0
    hba_rules=$(hba_rendered)
fi # checks_only
check_web() {
    # Ask web for its health, twelve times, 5 s apart (each under
    # query_limit); sets `healthy`.
    healthy=0
    for attempt in $(seq 1 12); do
        if limited "$query_limit" "the web health check" \
            "${dc[@]}" exec -T web pk-stewardship health --config "$services/web.yaml" >/dev/null; then
            healthy=1; break
        fi
        [ "$attempt" -eq 12 ] || sleep 5
    done
}
if [ "$under_update$checks_only" = 10 ]; then
    # The new release's background services write data, after which there is
    # no automatic way back: none is started before web is healthy. A web
    # that is not is stopped by the EXIT trap (stop_unseen_web).
    step "6. Checking web before any background service starts"
    check_web
    [ "$healthy" -eq 1 ] ||
        { echo "web is not healthy; no background service was started." >&2; exit 1; }
    # First the phase: a signal while the line is flushed must not stop a
    # healthy web.
    phase=online
    announce phase=online
fi

ask() {
    # ask WHAT COMMAND...: get Docker's `answer`. An error, an expired limit or an
    # empty one is none (#3494): asks again after 5 s (PS-R-012), then returns 1.
    local what=$1 try; shift
    for try in 1 2; do
        limited "$query_limit" "$what" "$@" >"$work/answer" && answer=$(<"$work/answer") &&
            [ -n "$answer" ] && return 0
        [ "$try" = 2 ] || sleep 5
    done
    answer=""
    return 1
}
look="First look by hand ($runbook, \"A check that could not look\")"
# By hand too: nothing stops a web that started healthy from here on.
[ "$web_ok" = 0 ] || phase=online
[ "$checks_only" = 1 ] || step "6. Starting the other online services"
# Re-read the list from the re-rendered file: the target release may have
# added or removed a service, and `up` would fail wholesale for a name the
# file no longer has. Checked for emptiness like the first list.
ask "listing the Compose file's services" "${dc[@]}" config --services || true
# shellcheck disable=SC2207 # service names hold no whitespace
online=($(grep -vxE "$not_ours" <<<"$answer" || true))
[ "${#online[@]}" -gt 0 ] || { echo "$(basename "$compose") now lists no online services, or Compose could not read it (above)." >&2; exit 1; }
# shellcheck disable=SC2207
rest=($(printf '%s\n' "${online[@]}" | grep -vxE 'web|caddy' || true))
if [ "$checks_only" = 0 ] && [ "${#rest[@]}" -gt 0 ]; then
    announce background=started
    compose_quiet "$up_limit" "starting the other online services" \
        up --detach --wait --wait-timeout "$wait_timeout" "${rest[@]}" || true
fi
# A service that the release before still started, and this one defines only
# under a profile (the idle credential installers, #3901), was stopped above
# and is in no list from here on: its container would keep the old image on
# the host for good. Compose's `rm` leaves out one-off containers and any that
# runs, and touches no volume. Without a name it would take every stopped
# service. A failure harms nothing now, and the next upgrade tries again.
# It comes before `files=`, after which the updater makes only the checks again.
if [ "$checks_only" = 0 ]; then
    # shellcheck disable=SC2207
    profiled=($(jq -r '.services | to_entries[] | select(.value.profiles != null) | .key' "$compose" || true))
    [ "${#profiled[@]}" -eq 0 ] ||
        limited 120 "removing the containers of services that no longer run" \
            "${dc[@]}" rm --force "${profiled[@]}" >"$work/removed" 2>&1 ||
        { echo "    could not remove the stopped containers of services that no longer run; the next upgrade tries again:"
          sed 's/^/    | /' "$work/removed"; }
fi
# Under the updater: all but the last checks is done, and this is what it left,
# one sha256 of the Compose file, the rendered settings and the static files. A
# later `check` writes it anew, so that the updater can tell whether they are
# still the same (HT-R-047). Without it the updater repeats the whole upgrade.
# find fails if a sha256sum does, and pipefail then fails the whole.
# shellcheck disable=SC2016 # the inner bash expands its own arguments
if [ -n "$progress_file" ]; then
    if caddy_as_rendered && limited "$check_limit" "reading the files the upgrade put in place" \
        bash -c 'set -euo pipefail; find "$@" -type f -exec sha256sum {} + | LC_ALL=C sort | sha256sum' \
        files "$compose" "$services" "$root/cache/static" >"$work/files"; then
        read -r files _ <"$work/files"
        announce "files=$files"
    else
        echo "    caddy does not run as rendered, or the files the upgrade put in place could not be read"
        [ "$checks_only" = 0 ] ||
            { echo "The last checks cannot be made alone. Refusing." >&2; exit 1; }
    fi
fi

step "6. Checking"
check_web
problems=() unread=""
[ "$healthy" -eq 1 ] || { problems+=("web health check failing"); web_now="was left up, but its last health check failed"; }
# A web that turned healthy only now stays up too, not the maintenance page
# (decision 7 on #2138: a source-check failure keeps the site up).
[ "$healthy$checks_only" != 10 ] || phase=online
# No answer ends the run: each question after it may then take its whole limit.
# One-offs are left out: one may sort before its service's own container.
ask "listing the services' states" "${dc[@]}" ps --all --format json ||
    { printf '    %s\n' ${problems[@]+"${problems[@]}"} "Could not check the services, nor anything after them: no answer from Docker, asked twice. $look: ${dc[*]} ps --all" >&2; exit 1; }
states=$(jq -rs 'flatten | .[] | select(.Labels | tostring | contains("com.docker.compose.oneoff=True") | not) |
    "\(.Service) \(.State) \(if .Health == "" then "none" else .Health end)"' <<<"$answer")
for service in "${online[@]}"; do
    line=$(awk -v s="$service" '$1 == s' <<<"$states" | head -1)
    case "$line" in
        "$service running healthy" | "$service running none") ;;
        *) problems+=("$service: ${line:-missing}") ;;
    esac
done
# Debug logging off everywhere (launch runbook, Production activation step
# 1); in local mode, the deployment's own setting everywhere.
ask "listing the project's containers" "${dc[@]}" ps --quiet || unread="any container"
for id in $answer; do
    name="container $id"
    if ! { ask "inspecting container $id" docker inspect --format '{{.Name}}' "$id" && name=$answer &&
        ask "inspecting container $id" docker inspect --format '{{join .Config.Env "\n"}}' "$id"; }; then
        unread="$name and those after it"; break; fi
    value=$(grep '^PARISHKIT_DEBUG_LOGGING=' <<<"$answer" || true)
    case "$value" in ""|"PARISHKIT_DEBUG_LOGGING=$debug") ;; *) problems+=("$name: $value") ;; esac
done
[ -z "$unread" ] || problems+=("could not check debug logging in $unread: no answer from Docker, asked twice. $look: docker inspect --format '{{println .Name}}{{range .Config.Env}}{{println .}}{{end}}' \$(docker ps --quiet --filter label=com.docker.compose.project=$project) | grep -E '^(/|PARISHKIT_DEBUG_LOGGING=)'")
[ "$(jq -r '.services.web.image' "$compose")" = "$image" ] || problems+=("web does not name $image")
# What postgres, valkey and caddy really run (#3126), from Docker and not
# from the Compose file, which names the new image whether or not it runs.
running_images=""
for service in postgres valkey caddy; do
    if ! image_change "$service" "$(rendered_image "$service")"; then
        problems+=("$service: could not compare the image it runs with the rendered one (above)")
    elif [ -n "$image_differs" ]; then
        problems+=("$image_differs")
    fi
    # The container's own reference without its digest, then the digest's
    # first 12 digits: "postgres:18.7-trixie (0123456789ab)".
    label=unknown
    if [ -n "$image_running" ]; then
        digest=$(image_digest "$image_running")
        label=${image_running%":$digest"}
        label="${label%@sha256} (${digest:0:12})"
    fi
    running_images+="${running_images:+, }$service $label"
done
echo "    service images: $running_images"
if [ "$mode" = upgrade ]; then
    # The worker drains preparation and the mail consumers send in batches
    # of B; both must render the batch carried over. With none carried, the
    # retarget rendered the operator YAML's (or the default), which this
    # half does not read: the two documents must then agree with each other.
    expected=${batch:-$(jq -r '.deployment.bulk_send_batch // 20' "$services/worker.yaml")}
    for role in worker mail-dispatch; do
        rendered=$(jq -r '.deployment.bulk_send_batch // 20' "$services/$role.yaml")
        [ "$rendered" = "$expected" ] || problems+=("$role: bulk send batch is $rendered, not $expected")
    done
fi
# Every role's document is rendered from the same inputs; web (which
# enforces the window on pages and downloads), the worker and the
# scheduler (which publish and clean up exports) are checked.
expected=${window:-$(jq -r '.deployment.export_download_window_minutes // 60' "$services/worker.yaml")}
[ -n "$window" ] || [ "$expected" = 60 ] || echo "    export download window is $expected minutes, from the deployment YAML"
for role in web worker scheduler; do
    rendered=$(jq -r '.deployment.export_download_window_minutes // 60' "$services/$role.yaml")
    [ "$rendered" = "$expected" ] || problems+=("$role: export download window is $rendered minutes, not $expected")
done
if [ "$profile" = local ]; then
    rendered=$(jq -r '.deployment.local_smtp_latency_ms // 0' "$services/mail-dispatch.yaml")
    [ "$rendered" = "$latency" ] || problems+=("mail-dispatch: SMTP latency is $rendered ms, not $latency")
    rendered=$(jq -r '.deployment.parishsoft_base_url // empty' "$services/worker.yaml")
    [ "$rendered" = "$parishsoft" ] || problems+=("worker: ParishSoft base URL is '${rendered:-the fake}', not '${parishsoft:-the fake}'")
    # Both halves of publication: web gates Check ParishSoft, worker runs it.
    for role in web worker; do
        rendered=$(jq -r '.deployment.parishsoft_publication // false' "$services/$role.yaml")
        [ "$rendered" = "$publication" ] || problems+=("$role: ParishSoft publication is $rendered, not $publication")
    done
    # Every role's document is rendered from the same inputs; the two mail
    # senders are checked.
    for role in worker mail-dispatch; do
        rendered=$(jq -r '.deployment.mail_redirect // empty' "$services/$role.yaml")
        [ "$rendered" = "$redirect" ] || problems+=("$role: mail redirect is '${rendered:-unset}', not '${redirect:-unset}'")
    done
fi
# The source check (operations specification, "Source check"): with the
# rules in force, `database-sources` proves the whole matrix without any
# password, from every application service (each Compose service whose
# command is `<command> --config <document>`): by `exec` in each running
# service (a stopped online one is already a problem above) and by `run` in
# each other one with a profile. One of those that was started by hand is
# asked by `exec` too, since it has the address that `run` would take; its own
# container is looked for in `states`, as the running list may name a one-off,
# which `exec` cannot reach. A difference names the login, the source address
# and the service, and fails the run; the site stays up if web is healthy,
# and the operator chooses a fix-forward release or the rollback.
if [ -n "$hba_rules" ]; then
    step "6. Checking the database sources from every service"
    # No answer, or two checks in a row at their limit: the rest is not asked (48 min).
    hung=0 unasked="" rc=none
    ask "listing the running services" "${dc[@]}" ps --services --status running || hung=2
    while read -r service config oneshot; do
        rc=0 limit=60
        started=$(date -u +%s)
        if [ "$hung" -lt 2 ] && grep -qxF "$service" <<<"$answer" &&
            { [ "$oneshot" = false ] || grep -q "^$service running " <<<"$states"; }; then
            # </dev/null: `compose exec` would otherwise read this loop's list.
            "$timeout_cmd" --kill-after=10 "$limit" ${without_locks[@]+"${without_locks[@]}"} \
                "${dc[@]}" exec -T "$service" \
                pk-stewardship database-sources --config "$config" </dev/null >"$work/sources.out" 2>&1 || rc=$?
            elapsed=$(( $(date -u +%s) - started ))
            if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ "$elapsed" -ge "$limit" ]; }; then
                if [ "$healthy" = 1 ]; then serving="Web keeps serving."; else serving="Web is not healthy."; fi
                echo "TIMEOUT: the source check from $service killed after ${elapsed}s (limit ${limit}s). $serving" >&3
            fi
            if [ "$rc" -eq 0 ]; then
                tail -1 "$work/sources.out"
            else
                sed 's/^/    | /' "$work/sources.out" >&2
            fi
        elif [ "$hung" -lt 2 ] && [ "$oneshot" = true ]; then
            limit=120
            oneoff "$limit" "the source check from $service" "sources-$service" "$service" \
                database-sources --config "$config" || rc=$?
        else
            # The updater checks its own scheduler, not `online`, once started.
            [[ $oneshot = false && " ${online[*]} " != *" $service "* ]] || unasked+=" $service"
            continue
        fi
        # Only exit 1 is a found difference (named above with its login and
        # source); a kill or a refusal to run means nothing was proved.
        elapsed=$(( $(date -u +%s) - started ))
        case "$rc" in
            0) hung=0 ;;
            1) hung=0; problems+=("$service: database sources differ from the rendered rules (see above)") ;;
            *) if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ "$elapsed" -ge "$limit" ]; }; then
                   problems+=("$service: the source check did not finish within ${limit}s") hung=$((hung + 1))
               else
                   problems+=("$service: the source check could not run (status $rc)") hung=0
               fi ;;
        esac
    done < <(jq -r '.services | to_entries[] | select(.value.command[1]? == "--config")
        | "\(.key) \(.value.command[2]) \(.value.profiles != null)"' "$compose")
    [ -z "$unasked" ] || problems+=("could not check the database sources from$unasked: not listed as running, or Docker hangs (above). $look, which also says how for a one-shot service: ${dc[*]} exec -T SERVICE pk-stewardship database-sources --config $services/SERVICE.yaml")
    [ "$rc" != none ] || problems+=("could not check the database sources: $compose names no service to ask, a fault to report")
fi
version=$(limited "$query_limit" "reading the application version" \
    "${dc[@]}" exec -T web pk-stewardship --version 2>/dev/null || echo unknown)
echo "    application version: ${version#pk-stewardship }"
check_page() {
    # check_page WHERE CURL_OPTION...: ask for the Admin sign-in page up to six
    # times, 5 s apart (HT-R-027), and add WHERE and the last failure to
    # `problems`. Only a 200 is an answer. That page gives it in every state of
    # the site, while / answers 503 with the Family portal closed, in a restore
    # review and before setup; so does caddy's maintenance page, so a 503 can
    # never pass (#3660). Not curl's --retry: it obeys that page's Retry-After.
    local where=$1 page="$origin/admin/login" try status code said why
    shift
    for try in 1 2 3 4 5 6; do
        status=0
        limited 30 "asking for $page" curl "$@" -fsS -o /dev/null -w '%{http_code}' \
            --max-time 20 "$page" >"$work/page.code" 2>"$work/page.err" || status=$?
        code=$(<"$work/page.code")
        [ "$status $code" != "0 200" ] || return 0
        # curl's own line; more about certificates may follow it.
        said=$(grep '^curl: (' "$work/page.err" | tail -n 1 || true)
        : "${said:=curl ended with status $status, HTTP status ${code:-none}}"
        echo "    try $try of 6, $page: $said"
        [ "$try" = 6 ] || sleep 5
    done
    case "$status $code" in
        # By the code: over HTTP/2 some curls end with 56 here, not 22.
        *\ 503) why="it answers 503: caddy's maintenance page, or an application that is not ready" ;;
        *\ [45]?? | 0\ *) why="it answers HTTP $code, not 200" ;;
        # curl's statuses for TLS, as in hosttools/download.py.
        35\ * | 5[13489]\ * | 60\ * | 77\ * | 83\ * | 9[01]\ *)
            why="its certificate, or the secure connection, is not accepted" ;;
        *) why="no answer" ;;
    esac
    problems+=("$where does not serve the sign-in page $page: $why ($said)")
}
# Runbook step 6: open the public origin; the in-container probe cannot see
# caddy still answering with its maintenance page. LOCAL's certificate is
# from Caddy's own CA, and before the setup wizard the application answers
# 503 (as caddy's maintenance page does), so there the Server header is
# what shows the application answered through caddy.
if [ "$profile" = local ]; then
    # The headers are read into a variable first: under pipefail, a grep -q
    # that ends early would kill curl with SIGPIPE (shellcheck SC2337).
    headers=$(curl -ksSI --max-time 20 "$origin/" 2>/dev/null) || headers=
    grep -qi '^server: gunicorn' <<<"$headers" ||
        problems+=("public origin $origin does not answer from the application")
elif [ "$under_update$without_internet" != 00 ]; then
    # HT-R-027: the public name and its real certificate, asked of this host's
    # own Caddy, so that neither DNS, a router nor a proxy setting decides.
    address=${origin#https://}
    [[ $address == *:* ]] || address+=:443
    check_page "the local proxy" -q --noproxy '*' --proto =https --resolve "$address:127.0.0.1"
else
    check_page "the public address"
fi
echo "    worker processes: $(limited "$query_limit" "listing the worker's processes" \
    "${dc[@]}" top worker 2>/dev/null | grep -c 'runtime' || true)," \
    "mail-dispatch processes: $(limited "$query_limit" "listing mail-dispatch's processes" \
        "${dc[@]}" top mail-dispatch 2>/dev/null | grep -c 'runtime' || true)"
if [ "$mode" = upgrade ]; then done_word=Upgraded; else done_word="Rolled back"; fi
[ "$checks_only" = 0 ] || done_word="Checked the upgrade"
if [ "${#problems[@]}" -gt 0 ]; then
    echo "==> $done_word to $image, but NOT healthy:" >&2
    printf '    %s\n' "${problems[@]}" >&2
    exit 1
fi
step "$done_word to $image in $(( $(date -u +%s) - began ))s; all ${#online[@]} online services healthy"
[ "$checks_only" = 0 ] || exit 0
# Before the last line, which the laptop half reads.
[ "$copy_missing" = 0 ] || echo "$copy_note"
[ -z "$updater_next" ] || echo "$updater_next"
echo "    Record in the operators' notes. Replaced release: $previous"
