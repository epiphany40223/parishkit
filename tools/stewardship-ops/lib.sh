# shellcheck shell=bash
# Shared helpers for the stewardship operator scripts in this directory
# (docs/guides/stewardship-operator-scripts.md). Sourced, never run.
#
# Nothing here names a host, deployment or credential: the repository is
# public, so every such value comes from the operator's environment.
#
# Exit statuses shared by every script: 1 a refusal or failure, 2 a usage
# error (as tools/stewardship-upgrade.sh), 3 a wait or remote call that
# passed its limit, and 128 plus the signal's number when HUP (129), INT
# (130) or TERM (143) stopped it.
#
# Processes and signals follow docs/specs/process-safety/spec.md (PS-R-*):
# every call that can block runs as a job of the script's own shell, in a
# process group of its own, which that shell stops itself (ops_limited,
# ops_job, ops_sleep). A script is refused when it starts with HUP, INT,
# TERM or CHLD ignored (under nohup, or as a background job of another
# script without job control), since it could not then be stopped cleanly.
#
# Configuration (environment variables) read here:
#   STEWARDSHIP_HOST            ssh destination (required by ops_ssh)
#   STEWARDSHIP_PROJECT         Compose project name (default stewardship);
#                               the database container is
#                               ${STEWARDSHIP_PROJECT}-postgres-1
#   STEWARDSHIP_DATABASE        database name (default stewardship)
#   STEWARDSHIP_DOCKER          how Docker is called on the host: docker (the
#                               default) or, where the login may use it only
#                               through sudo, 'sudo -n docker'; nothing else.
#                               -n fails rather than ask for a password
#   STEWARDSHIP_REMOTE_SECONDS  limit for one ssh call (default 360, 1 to
#                               86400)
#   STEWARDSHIP_GH_SECONDS      limit for one gh call (default 120, 1 to 3600)
#   STEWARDSHIP_STATEMENT_TIMEOUT  PostgreSQL statement_timeout for every
#                               query (default 5min, a second to a day)
#   STEWARDSHIP_OPS_LOG         file that timeouts and refused process IDs are
#                               appended to (default
#                               ~/.local/state/parishkit/stewardship-ops.log)

OPS_TIMEOUT_STATUS=3

# STEWARDSHIP_SSH_OPTIONS, stewardship_ssh_setup and stewardship_ssh_failed:
# every ssh call requires a post-quantum key exchange (#2594).
# shellcheck source=ssh-kex.sh disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/ssh-kex.sh"

# Seconds a call that is being stopped gets between TERM and KILL.
OPS_GRACE_SECONDS=5
# The grace of an ops_job call, which stops calls of its own when it gets
# TERM: release_evidence.py (TERM to its command's group, its GRACE_SECONDS,
# KILL, then up to its REAP_SECONDS for the reap: 10 s at most) or another
# script of these (OPS_GRACE_SECONDS). Longer than either, so the inner stop
# ends before this shell's KILL could end the tool and leave its call
# running (PS-R-013); test_ops_pid_checks.py checks both relations. Callers
# give it to an ops_limited call of such a tool as a prefix:
# OPS_GRACE_SECONDS=$OPS_NESTED_GRACE_SECONDS ops_limited ...
OPS_NESTED_GRACE_SECONDS=15
# The call this shell is waiting for (ops_limited, ops_job): its $!, read
# straight into this variable, so the PID of a running job of this shell
# that leads a process group of its own (ops_start). Empty otherwise.
OPS_JOB=""
# What that call is, for the line an interrupt prints.
OPS_WHAT=""
# The file ops_capture is writing, removed if a signal ends the script.
OPS_CAPTURE=""
# Set by ops_lookup for its own length: the file the lookup names its stopped
# calls in, and what the lookup is. Empty otherwise.
OPS_STOPPED="" OPS_LOOKUP=""
# Set to 1 only for one call (OPS_TIMEOUT_RETURNS=1 ops_limited ...), where
# a timeout returns 3 instead of exiting. A value inherited from the
# environment (such as a calling script's prefix assignment, which bash
# exports to the commands a function runs) must not change any call here.
OPS_TIMEOUT_RETURNS=""

# The words that call Docker on the host, set from STEWARDSHIP_DOCKER by
# ops_require_host. A script passes them, never the setting itself, to
# ops_ssh: ops_ssh "${OPS_DOCKER[@]}" ps
OPS_DOCKER=(docker)
# Set once ops_docker_failed has printed its advice in this run.
OPS_DOCKER_HINTED=""

# Print a UTC-timestamped progress line on stderr, so stdout stays the
# script's own output (query results, a digest) and can be redirected.
# Written from a subshell, as every line in this file: a closed or broken
# standard error then ends only that subshell, never the script or its
# cleanup (PS-R-005).
ops_log() {
    (printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2) || true
}

# Print a refusal on stderr and stop with status 1.
ops_refuse() {
    (printf '%s; refusing.\n' "$*" >&2) || true
    ops_exit 1
}

# End the script (or the $(...) it runs in) with status $1, first recording
# what an ops_lookup in progress had stopped, and removing the file an
# ops_capture in progress was writing.
ops_exit() {
    ops_keep_stopped "$1"
    if [ -n "$OPS_CAPTURE" ]; then
        rm -f "$OPS_CAPTURE"
    fi
    exit "$1"
}

# Refuse unless $2 is a whole number from $3 to $4, with no sign or leading
# zero; $1 names the setting. Every limit, pause and count read from a
# setting is checked here before it is used (PS-R-012): a 0, or a value
# past its upper bound, is a typo, never a request to wait for good or to
# poll without a pause. The length check comes first, so a long value never
# reaches the numeric comparison.
ops_require_bounded() {
    if ! [[ $2 =~ ^(0|[1-9][0-9]*)$ ]] || [ "${#2}" -gt 9 ] ||
        [ "$2" -lt "$3" ] || [ "$2" -gt "$4" ]; then
        ops_refuse "$1 must be a whole number from $3 to $4, not '$2'"
    fi
}

# Refuse unless git remote $2 of the checkout $1 is GitHub's repository $3
# (OWNER/NAME), the one gh acts on. The configured URL is read, not the
# rewritten one, so a url.insteadOf mirror cannot hide another repository.
ops_require_github_remote() {
    local url named=""
    url=$(git -C "$1" config --get "remote.$2.url" || true)
    if [[ $url =~ ^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)(.+)$ ]]; then
        named=${BASH_REMATCH[2]%/}
        named=${named%.git}
    fi
    if [ "$named" != "$3" ]; then
        ops_refuse "Git remote $2 is '${url:-unset}', not GitHub's $3 (set STEWARDSHIP_GIT_REMOTE or STEWARDSHIP_GH_REPO)"
    fi
}

# Refuse unless STEWARDSHIP_HOST is set, and refuse a project, database,
# Docker command or limit that is not plainly what it claims to be, or an
# ssh without a post-quantum key exchange, before anything reaches the
# host. Values are %q-quoted for the host anyway; this keeps a typo from
# turning into a confusing remote error. Sets OPS_DOCKER.
ops_require_host() {
    if [ -z "${STEWARDSHIP_HOST:-}" ]; then
        ops_refuse "Set STEWARDSHIP_HOST to the ssh destination"
    fi
    if [[ $STEWARDSHIP_HOST == -* ]]; then
        ops_refuse "STEWARDSHIP_HOST must not start with '-'"
    fi
    if ! [[ ${STEWARDSHIP_PROJECT:-stewardship} =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
        ops_refuse "STEWARDSHIP_PROJECT must be a Compose project name"
    fi
    if ! [[ ${STEWARDSHIP_DATABASE:-stewardship} =~ ^[a-z_][a-z0-9_]*$ ]]; then
        ops_refuse "STEWARDSHIP_DATABASE must be a plain database name"
    fi
    case ${STEWARDSHIP_DOCKER:-docker} in
        docker) OPS_DOCKER=(docker) ;;
        'sudo -n docker') OPS_DOCKER=(sudo -n docker) ;;
        *) ops_refuse "STEWARDSHIP_DOCKER must be 'docker' or 'sudo -n docker'" ;;
    esac
    # From a second to a day, in PostgreSQL's ms, s or min (PS-R-012).
    local timeout=${STEWARDSHIP_STATEMENT_TIMEOUT:-5min} most
    if [[ $timeout =~ ^([1-9][0-9]{0,8})(ms|s|min)$ ]]; then
        case ${BASH_REMATCH[2]} in
            ms) most=86400000 ;;
            s) most=86400 ;;
            min) most=1440 ;;
        esac
    fi
    if [ -z "${most-}" ] || [ "${BASH_REMATCH[1]}" -gt "$most" ] ||
        { [ "${BASH_REMATCH[2]}" = ms ] && [ "${BASH_REMATCH[1]}" -lt 1000 ]; }; then
        ops_refuse "STEWARDSHIP_STATEMENT_TIMEOUT must be from a second to a day, like 300s or 5min"
    fi
    stewardship_ssh_setup || exit 1
    ops_require_bounded STEWARDSHIP_REMOTE_SECONDS "${STEWARDSHIP_REMOTE_SECONDS:-360}" 1 86400
}

# Refuse a time zone that is not an IANA-style name, such as UTC or
# America/New_York; prints the zone to use.
ops_timezone() {
    local tz=${STEWARDSHIP_TIMEZONE:-UTC}
    if ! [[ $tz =~ ^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$ ]]; then
        ops_refuse "STEWARDSHIP_TIMEZONE must be a time zone name such as UTC or Area/City"
    fi
    printf '%s\n' "$tz"
}

# Record a timeout, per the project rule that every timeout says what timed
# out, its limit and the time elapsed, and keeps that record (PS-R-014): on
# stderr and appended to STEWARDSHIP_OPS_LOG. A log that cannot be written
# changes neither the outcome nor the status; it is written only where it is
# absent or a regular file (a link to one included), since opening a FIFO
# could wait forever.
#   $1  what was being waited for
#   $2  the limit, with its unit
#   $3  the $SECONDS value when the wait began
ops_record_timeout() {
    local line log
    line="$(date -u +%Y-%m-%dT%H:%M:%SZ) $(basename "$0"): timed out waiting for $1: limit $2, elapsed $((SECONDS - $3)) s"
    (printf '%s\n' "$line" >&2) || true
    log=${STEWARDSHIP_OPS_LOG:-${HOME:-/tmp}/.local/state/parishkit/stewardship-ops.log}
    if (
        { [ ! -e "$log" ] || [ -f "$log" ]; } && mkdir -p "$(dirname "$log")" &&
            printf '%s\n' "$line" >>"$log"
    ) 2>/dev/null; then
        (printf 'Recorded in %s\n' "$log" >&2) || true
    else
        (printf 'Could not append this to %s\n' "$log" >&2) || true
    fi
}

# Record a timeout (ops_record_timeout, same arguments) and stop with status
# 3. Inside $(...) it ends only that subshell, whose status 3 the caller then
# sees.
ops_timeout() {
    ops_record_timeout "$@"
    ops_exit "$OPS_TIMEOUT_STATUS"
}

# The trap of HUP, INT and TERM (ops_traps): stop the call being waited for,
# then end the script with 128 plus the signal's number, so 129, 130 or 143
# (PS-R-016); a script's own EXIT trap still runs. A trap runs at once while
# the shell waits for a job (ops_limited, ops_job), but only once a
# foreground command ends, which is why every call that can block is a
# job. A SIGINT sent to the script alone that lands while bash waits for a
# $(...) to exit is lost, never run (#2853): the waits these helpers repeat
# use none, and the brief $(...) steps between calls are an accepted risk. Later signals are caught and do nothing, never ignored, so
# the cleanup goes to its end and whatever it starts gets every signal at
# its default (PS-R-003).
#   $1  the signal's name, $2 its number
ops_interrupted() {
    trap : HUP INT TERM
    ops_log "SIG$1 received${OPS_WHAT:+; stopping $OPS_WHAT}"
    ops_stop_job
    ops_exit $(($2 + 128))
}

# Set the traps of HUP, INT and TERM. lib.sh sets them for the script, and
# each job start sets them again: a subshell, such as a $(...), starts
# without the script's traps.
ops_traps() {
    trap 'ops_interrupted HUP 1' HUP
    trap 'ops_interrupted INT 2' INT
    trap 'ops_interrupted TERM 15' TERM
}

# Whether $1, a $! of this shell, is still one of its running jobs, so not
# yet reaped and still the process it started: one whole line of
# `jobs -rp` (PS-R-009 as the process-safety spec's shell scripts section
# defines "unreaped" for a shell). That list is only compared with $1,
# never used as a process ID (PS-R-006). A job may still end, and be reaped,
# between this check and a signal: the spec's shell reaping window, an
# allowed risk.
#
# The list goes through a pipeline (bash lets the jobs builtin's output be
# piped), never a $(...) (#2853): ops_limited checks it every 50 to 250 ms
# for as long as a call runs, and bash loses a SIGINT sent to the script
# alone (PS-R-016) that lands while it waits for a $(...) to exit. It
# runs a SIGINT trap after a wait only for a foreground job, which a
# pipeline is and a $(...) is not. HUP and TERM were never affected.
# The pipeline's processes start with INT at their default (a subshell
# drops the script's traps), so a Ctrl-C to the terminal's group can end
# them and cut the list short. `jobs -rp` itself never fails, so the
# answer counts only when both ran to their end: listed (0 0) or not
# (0 1). Anything else is read again rather than taken as "not running",
# which would end a wait early or skip a stop.
ops_job_running() {
    local statuses
    case ${1-} in
        '' | *[!0123456789]*) return 1 ;;
    esac
    while :; do
        # Both branches read the statuses: a bare pipeline would end the
        # script under set -e when it fails.
        # Joined by hand: ${PIPESTATUS[*]} would join them with IFS.
        if jobs -rp | ops_line_is "$1"; then
            statuses="${PIPESTATUS[0]} ${PIPESTATUS[1]}"
        else
            statuses="${PIPESTATUS[0]} ${PIPESTATUS[1]}"
        fi
        case $statuses in
            "0 0") return 0 ;;
            "0 1") return 1 ;;
        esac
    done
}

# Whether one whole line of standard input is $1. Every line is read, so
# the command writing them never meets a closed pipe.
ops_line_is() {
    local line found=1
    while IFS= read -r line; do
        if [ "$line" = "$1" ]; then found=0; fi
    done
    return "$found"
}

# Send signal $1 to the process group of OPS_JOB, the call being waited for,
# only while it still runs (PS-R-008, PS-R-009). ops_start gave the job a
# group of its own whose ID is its PID, never this shell's group. Should
# that group not exist (job control could not be turned on), no other group
# can have that ID while the job is unreaped, so the group signal fails and
# the job alone is signalled instead. is_pid is a second guard: a running
# job of this shell is never 0, 1 or the shell itself.
ops_signal_job() {
    if is_pid "$OPS_JOB" && ops_job_running "$OPS_JOB"; then
        kill -s "$1" -- "-$OPS_JOB" 2>/dev/null || kill -s "$1" "$OPS_JOB" 2>/dev/null || true
    fi
}

# Stop the call being waited for (OPS_JOB), if it still runs, then wait for
# it (PS-R-013, PS-R-015): TERM to its group, and CONT (a call stopped for
# reading the terminal from the background then sees the TERM), up to
# OPS_GRACE_SECONDS for it to end, then KILL to its group if it still runs
# (recorded on stderr and in the log with the time since TERM, PS-R-014).
# A job that has ended was reaped as it ended. A member of its group that
# outlives it is left running: ssh, gh, git, psql and sleep start no
# lasting children of their own, as the spec's shell scripts section
# allows, and a call that does (release_evidence.py, ci-watch.sh) stops
# them itself within OPS_NESTED_GRACE_SECONDS, its grace here. A value
# is_pid refuses is reported and never signalled or waited for (PS-R-007).
ops_stop_job() {
    local tries=0 began=$SECONDS
    if [ -n "$OPS_JOB" ] && ! is_pid "$OPS_JOB"; then
        ops_refused_pid "$OPS_JOB" "the call being stopped (OPS_JOB)"
        OPS_JOB=""
        return 0
    fi
    if ! ops_job_running "$OPS_JOB"; then
        OPS_JOB=""
        return 0
    fi
    ops_signal_job TERM
    ops_signal_job CONT
    while [ "$tries" -lt $((OPS_GRACE_SECONDS * 10)) ] && ops_job_running "$OPS_JOB"; do
        sleep 0.1
        tries=$((tries + 1))
    done
    if ops_job_running "$OPS_JOB"; then
        ops_keep_line "$(date -u +%Y-%m-%dT%H:%M:%SZ) $(basename "$0"): ${OPS_WHAT:-the call} did not end within ${OPS_GRACE_SECONDS}s of TERM; sent KILL, elapsed $((SECONDS - began)) s"
        ops_signal_job KILL
    fi
    wait "$OPS_JOB" 2>/dev/null || true
    OPS_JOB=""
}

# Start a command as a background job of this shell, its $! in OPS_JOB,
# with job control on for the start only: the job then leads a process
# group of its own, whose ID is its PID (PS-R-004), and starts with INT and
# QUIT at their defaults rather than ignored (PS-R-003). Job control goes
# off again at once, so nothing else in the script changes (a foreground
# command would otherwise get a group, and the terminal, of its own). The
# job keeps this function's stdin (a background job would otherwise read
# /dev/null). A job never gets the terminal: one that tries to read it is
# stopped by the system until its limit, or a signal's trap, stops it. So
# gh and git get no pager (a pager with a terminal on stdout would stop
# for the terminal, as the operator's PAGER=less does) and do not prompt:
# such a call writes its output, or fails at once, instead of waiting out
# its limit as a false timeout.
ops_start() {
    ops_traps
    case $- in
        *m*) GH_PAGER=cat GIT_PAGER=cat GH_PROMPT_DISABLED=1 GIT_TERMINAL_PROMPT=0 "$@" <&0 & ;;
        *)
            set -m
            GH_PAGER=cat GIT_PAGER=cat GH_PROMPT_DISABLED=1 GIT_TERMINAL_PROMPT=0 "$@" <&0 &
            set +m
            ;;
    esac
    OPS_JOB=$!
}

# Run a command with a time limit, recording a timeout if it passes.
#   $1  the limit in seconds
#   $2  what the command is, for the timeout record
#   $@  the command; it keeps this function's stdin
# The shell that started the call waits for it itself (the process-safety
# spec's shell scripts section): bash 3.2, a Mac's, has no `wait -n`, so it
# polls `jobs -rp` against $SECONDS, often at first so a quick call returns
# quickly. Past the limit (never before it: $SECONDS counts whole seconds)
# it records the timeout, stops the call (ops_stop_job) and exits 3, or,
# with OPS_TIMEOUT_RETURNS=1 set for the call, returns 3. A signal's trap
# stops the call at once (ops_interrupted).
ops_limited() {
    local limit=$1 what=$2 start=$SECONDS polls=0 status=0
    shift 2
    OPS_WHAT=$what
    ops_start "$@"
    while ops_job_running "$OPS_JOB"; do
        if [ $((SECONDS - start)) -gt "$limit" ]; then
            ops_record_timeout "$what" "$limit s" "$start"
            ops_stop_job
            OPS_WHAT=""
            if [ "${OPS_TIMEOUT_RETURNS:-0}" = 1 ]; then
                return "$OPS_TIMEOUT_STATUS"
            fi
            ops_exit "$OPS_TIMEOUT_STATUS"
        fi
        if [ "$polls" -lt 40 ]; then
            sleep 0.05
        else
            sleep 0.25
        fi
        polls=$((polls + 1))
    done
    wait "$OPS_JOB" || status=$?
    OPS_JOB="" OPS_WHAT=""
    # Explained here, not by ops_ssh testing this call's status, which would
    # turn set -e off in all of the above.
    if [ "$1" = ssh ]; then stewardship_ssh_failed "$status" || true; ops_docker_failed "$status"; fi
    return "$status"
}

# Run a command, $1 saying what it is, as a job the shell waits for, so a
# signal's trap runs at once and stops it. For a call with no limit of its
# own here: one that limits each of its own calls and records their
# timeouts (ci-watch.sh, and release_evidence.py, for which ops_lookup does
# the recording), or a pause (ops_sleep). Such a call stops its own calls on
# TERM, so it gets the longer grace; the local is what ops_stop_job sees when
# a signal's trap runs during the wait.
ops_job() {
    local status=0 OPS_GRACE_SECONDS=$OPS_NESTED_GRACE_SECONDS
    OPS_WHAT=$1
    shift
    ops_start "$@"
    wait "$OPS_JOB" || status=$?
    OPS_JOB="" OPS_WHAT=""
    return "$status"
}

# Run a release_evidence.py command as ops_job does, same arguments, then
# record each call it stopped at a limit, also one it recovered from
# (PS-R-014, #3478). It names them in the file RELEASE_EVIDENCE_STOPPED, one
# line each: a reader of its standard error could delay it or break its pipe.
# Without the file (mktemp failed) they are on standard error only. The
# locals are what ops_exit sees when a signal's trap runs meanwhile.
ops_lookup() {
    local status=0 OPS_STOPPED="" OPS_LOOKUP=$1
    OPS_STOPPED=$(mktemp) || OPS_STOPPED=""
    RELEASE_EVIDENCE_STOPPED=$OPS_STOPPED ops_job "$@" || status=$?
    ops_keep_stopped "$status"
    return "$status"
}

# Record each call the lookup in progress (ops_lookup) stopped, with whether
# it went on, and remove the file that names them; nothing without one. $1
# is the lookup's status, or the script's when a signal ends it. The lookup
# went on after every stop but perhaps the last, and gave up at that one if
# it exits with a timeout's status. Like ops_keep_line, it never fails its
# caller. A signal during the writing may record a call again, perhaps with
# another ending, but never loses it.
ops_keep_stopped() {
    local line left outcome="which went on"
    if [ -z "$OPS_STOPPED" ]; then return 0; fi
    if [ -s "$OPS_STOPPED" ]; then
        left=$(wc -l <"$OPS_STOPPED") || left=0
        while IFS= read -r line; do
            left=$((left - 1))
            if [ "$left" -eq 0 ] && [ "$1" -eq "$OPS_TIMEOUT_STATUS" ]; then
                outcome="which gave up"
            elif [ "$left" -eq 0 ] && [ "$1" -gt 128 ]; then
                outcome="which was itself stopped (status $1)"
            fi
            ops_keep_line "$(date -u +%Y-%m-%dT%H:%M:%SZ) $(basename "$0"): timed out in $OPS_LOOKUP, $outcome: $line"
        done <"$OPS_STOPPED" || true
    fi
    rm -f "$OPS_STOPPED" || true
}

# Pause for $1 seconds; a signal's trap ends the pause at once.
ops_sleep() {
    ops_job "a pause of $1 s" sleep "$1"
}

# ops_capture [--stderr] VAR COMMAND...: run COMMAND (a program, or a
# function such as ops_gh) in this shell, with its standard output (and,
# with --stderr, its standard error) going to a file, then set VAR to that
# output less its trailing newlines, as VAR=$(COMMAND) would. Returns
# COMMAND's status. Unlike $(...), whose subshell a signal's trap waits
# for (or, for a SIGINT sent to the script alone, loses: ops_interrupted),
# COMMAND's limited call is a job of this shell, which a trap stops at
# once (PS-R-016). Its own brief $(...) steps, before and after the call,
# are the accepted risk ops_interrupted names. Not nested: one capture at
# a time.
ops_capture() {
    local _ops_stderr=0 _ops_name _ops_status=0
    if [ "$1" = --stderr ]; then
        _ops_stderr=1
        shift
    fi
    _ops_name=$1
    shift
    OPS_CAPTURE=$(mktemp) || return 1
    if [ "$_ops_stderr" = 1 ]; then
        "$@" >"$OPS_CAPTURE" 2>&1 || _ops_status=$?
    else
        "$@" >"$OPS_CAPTURE" || _ops_status=$?
    fi
    printf -v "$_ops_name" '%s' "$(cat "$OPS_CAPTURE")"
    rm -f "$OPS_CAPTURE"
    OPS_CAPTURE=""
    return "$_ops_status"
}

# Whether $1 is a process ID that may be stopped (#2562): a decimal number
# above 1 with no sign or leading zero, at most 9 digits (so no kill can wrap
# it into another number, such as -1, every process), and not this script.
# Every value that reaches kill is checked here unless it is a variable set
# straight from $!. pk-admin and pk-restore are self-contained host scripts,
# copied without this file, so they carry the same lines;
# tests/stewardship/test_ops_pid_checks.py keeps the copies identical.
is_pid() {
    case ${1-} in
        "" | 0* | 1 | *[!0123456789]* | ??????????* | "$$") return 1 ;;
    esac
    return 0
}

# Print the one line that reports a value is_pid refused: $1 the value, $2
# where it came from. Only its digits are shown, every other byte is masked,
# and at most 32 bytes of it: a garbled file may hold a secret.
refused_line() {
    (
        export LC_ALL=C
        printf "not a process ID: %s (length %s), from %s; not stopped: a process may have been left running\n" \
            "$(printf "%.32s" "$1" | tr -c 0123456789 "?")" "${#1}" "$2"
    )
}

# Report a refused value ($1, from $2; see refused_line) on stderr and in
# STEWARDSHIP_OPS_LOG (ops_keep_line), never failing its caller. A caller
# that captures stderr (release.sh asking gh for its help) captures this
# line too; only the log then has it.
ops_refused_pid() {
    ops_keep_line "$(date -u +%Y-%m-%dT%H:%M:%SZ) $(basename "$0"): $(refused_line "$1" "$2")"
}

# Print the line $1 on stderr and append it to STEWARDSHIP_OPS_LOG, so it is
# kept (PS-R-014). It never fails its caller: the cleanup goes on when
# stderr or the log cannot be written. Each is written from a subshell, which
# takes the signal of a pipe nobody reads or a file size limit, and the log
# only where it is absent or a regular file (a link to one included), since
# opening a FIFO could wait forever.
ops_keep_line() {
    local log
    (printf '%s\n' "$1" >&2) || true
    log=${STEWARDSHIP_OPS_LOG:-${HOME:-/tmp}/.local/state/parishkit/stewardship-ops.log}
    (
        { [ ! -e "$log" ] || [ -f "$log" ]; } && mkdir -p "$(dirname "$log")" &&
            printf '%s\n' "$1" >>"$log"
    ) 2>/dev/null || true
    return 0
}

# Explain, on stderr, a host call's exit status $1 when it is 1, which
# docker and sudo return when they may not run (a failed statement of
# psql's is 3). Every host call runs Docker. The error itself is above it,
# and only its reader knows which one it is, so this line is conditional,
# as stewardship_ssh_failed's is. Printed once per run, since a watch may
# fail at every poll; the errors themselves repeat. The flag lasts because
# ops_limited runs in the script's own shell, under ops_capture too. Never
# fails its caller.
ops_docker_failed() {
    local hint
    if [ "$1" -ne 1 ] || [ -n "$OPS_DOCKER_HINTED" ]; then return 0; fi
    OPS_DOCKER_HINTED=1
    if [ "${OPS_DOCKER[0]}" = sudo ]; then
        hint="If sudo refused it or wanted a password, the host must let this login run docker through sudo without one, which STEWARDSHIP_DOCKER='sudo -n docker' needs"
    else
        hint="If that is 'permission denied while trying to connect', this login may use Docker only through sudo: set STEWARDSHIP_DOCKER='sudo -n docker'"
    fi
    (echo "The host's Docker call exited 1 (its error is above). $hint. If it is 'No such container', check STEWARDSHIP_PROJECT. See docs/guides/stewardship-operator-scripts.md; this is said once." >&2) || true
}

# Run a command on the host, within STEWARDSHIP_REMOTE_SECONDS. ssh joins
# its arguments into one string for the remote shell, so each argument is
# %q-quoted to arrive unchanged. The ssh options require a post-quantum key
# exchange (ssh-kex.sh) and make a dead network fail within about a minute
# instead of hanging. ssh stays ops_limited's own child, so a timeout stops
# ssh itself, and ops_limited explains a failed connection's status 255. A
# timeout's record names the command after `sudo -n`, not sudo (PS-R-014).
ops_ssh() {
    local remote what="$1 ${2-}"
    if [ "$1" = sudo ]; then what="$1 $2 $3 ${4-}"; fi
    remote=$(printf '%q ' "$@")
    # shellcheck disable=SC2029 # $remote is meant to expand here, %q-quoted
    ops_limited "${STEWARDSHIP_REMOTE_SECONDS:-360}" "ssh to the host ($what)" \
        ssh "${STEWARDSHIP_SSH_OPTIONS[@]}" \
        -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
        -- "$STEWARDSHIP_HOST" "$remote"
}

# ops_psql LOGIN [PSQL OPTIONS...]: run psql as LOGIN in the deployment's
# database container, feeding it this function's stdin as the script (-f -).
# The options (such as -v name=value or -At) go to psql. A script that only
# reads names pk_stewardship_inspect, the SELECT-only inspection login, so
# PostgreSQL itself refuses a mistaken write (#3805). Only one that needs
# more names pk_stewardship_operator, the operator (superuser) login, which
# is kept from writing by nothing but its script's own transaction. -X skips
# any psqlrc on the host, ON_ERROR_STOP makes the first failing statement
# fail the run, and statement_timeout bounds every query.
ops_psql() {
    local login=$1 project=${STEWARDSHIP_PROJECT:-stewardship}
    shift
    ops_ssh "${OPS_DOCKER[@]}" exec -i "${project}-postgres-1" psql -X \
        -U "$login" -d "${STEWARDSHIP_DATABASE:-stewardship}" \
        -v ON_ERROR_STOP=1 "$@" \
        -c "SET statement_timeout = '${STEWARDSHIP_STATEMENT_TIMEOUT:-5min}'" -f -
}

# Run gh within STEWARDSHIP_GH_SECONDS (default 120) per call, so a hung
# request cannot outlast a watch limit unnoticed; a call that passes it is
# recorded like any timeout.
ops_gh() {
    ops_require_gh_seconds
    ops_limited "${STEWARDSHIP_GH_SECONDS:-120}" "gh $1 $2" gh "$@"
}

# Refuse a STEWARDSHIP_GH_SECONDS outside 1 to 3600. Every script that calls
# gh runs this at startup with its other settings: ops_gh checks again, but
# its first call may be inside an ops_capture --stderr, whose file (and so
# the refusal) is removed as the script exits.
ops_require_gh_seconds() {
    ops_require_bounded STEWARDSHIP_GH_SECONDS "${STEWARDSHIP_GH_SECONDS:-120}" 1 3600
}

# Refuse unless $2 is a PostgreSQL timestamp in a plain form: a date,
# optionally a time with seconds and fraction, optionally Z, UTC or an
# offset (such as 2026-10-03, 2026-10-03 12:00Z, 2026-10-03T12:00:00-04:00),
# or the word now. $1 names the option.
ops_require_timestamp() {
    local re='^[0-9]{4}-[0-9]{2}-[0-9]{2}([ T][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?)? ?(Z|UTC|[+-][0-9]{2}(:?[0-9]{2})?)?$'
    if [ "$2" != now ] && ! [[ $2 =~ $re ]]; then
        ops_refuse "$1 must be a timestamp such as '2026-10-03 12:00Z' or now, not '$2'"
    fi
}

# Run by every script as it sources this file, before anything else: trap
# HUP, INT and TERM (ops_interrupted), then refuse when one of them, or
# CHLD, was ignored when the script started (the process-safety spec's shell
# scripts section). bash cannot trap or reset a signal ignored at its start,
# so the script could not be stopped cleanly; an ignored CHLD would be
# inherited by every call (PS-R-003). bash then lists, for that signal, no
# trap (3.2) or an empty one (5), never the trap just set. CHLD gets a
# do-nothing trap for the check, then its default.
ops_traps
trap : CHLD
for ops_signal in HUP INT TERM CHLD; do
    case $(trap -p "$ops_signal") in
        "trap -- 'ops_interrupted $ops_signal "* | "trap -- ':' "*) ;;
        *)
            trap - CHLD
            ops_refuse "SIG$ops_signal was ignored when $(basename "$0") started (under nohup, or as a background job of a script without job control), so it could not be stopped cleanly; start it with SIG$ops_signal at its default"
            ;;
    esac
done
trap - CHLD
unset ops_signal
