# shellcheck shell=bash
# The ssh key exchange every Stewardship operator tool requires (#2594).
# Sourced, never run: by lib.sh, and by tools/stewardship-upgrade.sh,
# tools/stewardship-dev-deploy.sh and tools/stewardship-local.sh, which do
# not source lib.sh. The operations specification's "Operator ssh key
# exchange" section is the rule; the deployment runbook's "Before you start"
# says what to do when a connection is refused.
#
# A tool calls stewardship_ssh_setup before its first ssh call, and every ssh
# call passes "${STEWARDSHIP_SSH_OPTIONS[@]}" right after the word ssh (scp,
# sftp and rsync over ssh would too; none is used).
# tests/stewardship/test_ops_ssh_kex.py fails on a call that does not.
#
# Only hybrid post-quantum key exchanges are offered, so a connection whose
# other end supports none of them fails, with ssh's "no matching key
# exchange method found", instead of falling back to a classical exchange
# whose recorded traffic a future quantum computer could decrypt:
#   mlkem768x25519-sha256               ML-KEM hybrid, OpenSSH 9.9 and newer
#   sntrup761x25519-sha512              9.9's standard name for the next one
#   sntrup761x25519-sha512@openssh.com  Streamlined NTRU Prime hybrid, which
#                                       OpenSSH offers by default since 8.9
# Host and user keys stay classical: OpenSSH has no post-quantum signature
# keys yet.
STEWARDSHIP_SSH_KEX=(
    mlkem768x25519-sha256
    sntrup761x25519-sha512
    sntrup761x25519-sha512@openssh.com
)
# Until stewardship_ssh_setup has run, every name: an ssh that does not know
# one of them refuses the whole list, so a forgotten setup fails closed.
# ControlPath=none keeps ssh from reusing an open shared connection
# (ControlMaster), whose key exchange may have been a classical one.
STEWARDSHIP_SSH_OPTIONS=(
    -o "KexAlgorithms=$(IFS=,; printf '%s' "${STEWARDSHIP_SSH_KEX[*]}")"
    -o ControlPath=none
)

# Offer only the names this machine's ssh knows (`ssh -Q kex`, which connects
# nowhere), because ssh refuses a whole list over one name it does not know.
# If it knows none, or cannot be asked, say so on stderr and return 1, which
# stops a caller under set -e before any connection; the list is then left
# complete, never empty.
stewardship_ssh_setup() {
    local known name kex=""
    known=$(ssh -Q kex </dev/null) || known=""
    for name in "${STEWARDSHIP_SSH_KEX[@]}"; do
        case $'\n'$known$'\n' in
            *$'\n'"$name"$'\n'*) kex+=${kex:+,}$name ;;
        esac
    done
    if [ -z "$kex" ]; then
        {
            echo "This machine's ssh knows no post-quantum key exchange, which these tools require (#2594); refusing."
            echo "  'ssh -Q kex' must list one of: ${STEWARDSHIP_SSH_KEX[*]}. Upgrade OpenSSH on this machine to 8.9 or newer; there is no classical fallback (deployment runbook, \"Before you start\")."
        } >&2
        return 1
    fi
    # shellcheck disable=SC2034 # used by the scripts that source this file
    STEWARDSHIP_SSH_OPTIONS=(-o "KexAlgorithms=$kex" -o ControlPath=none)
}

# Explain, on stderr, an ssh call's exit status $1 when it is 255, ssh's own
# status for a connection that failed (a refused key exchange among the other
# causes). ssh's error line is above it; this one line, short because a poll
# may repeat it, names the error this requirement adds and where the fix is.
# Returns $1, so a caller under set -e that writes
# `ssh ... || stewardship_ssh_failed "$?"` still stops with ssh's status.
stewardship_ssh_failed() {
    if [ "$1" -eq 255 ]; then
        echo "ssh exited 255 (its error is above). If that is 'no matching key exchange method found', the host offers no post-quantum key exchange, which these tools require (#2594): see the deployment runbook, \"Before you start\"." >&2
    fi
    return "$1"
}
