#!/bin/bash
# Installs @PRODUCT@ @RELEASE@ on this server, or repairs it:
#
#   curl -fsSL ADDRESS-OF-THIS-FILE | sudo bash
#   curl -fsSL ADDRESS-OF-THIS-FILE | sudo bash -s -- --check-host
#
# It checks this server, fetches that one release's installer and cosign,
# checks both, and starts the installer, which asks its questions and changes
# nothing before you confirm. Arguments go to the installer.
#
# HT-R-008 of ParishKit's docs/specs/host-tooling/spec.md. bootstrap.py puts in
# the values between at signs. Everything is in one function, called in a group
# on the last line, so that a download cut short anywhere runs nothing. The
# syntax is any POSIX shell's, so that "| sudo sh" gets the refusal below and
# no syntax error. It stops no process: it has no kill path.

bootstrap() {
    if [ -z "${BASH_VERSION:-}" ]; then
        printf '%s\n' "This script needs bash. Run it again with \"sudo bash\" in place of \"sudo sh\". Nothing was changed on this server." >&2
        exit 1
    fi
    set -u
    # The script itself arrived on standard input; no program may read that.
    exec </dev/null
    # Nothing of the caller's environment reaches a program (PS-R-002), and no
    # function of the caller's stands in for one.
    for name in $(compgen -A function); do
        [ "$name" = bootstrap ] || unset -f "$name"
    done
    for name in $(compgen -e); do
        [ "$name" = TERM ] || unset -v "$name" 2>/dev/null
    done
    PATH=/usr/sbin:/usr/bin:/sbin:/bin
    LC_ALL=C.UTF-8
    export PATH LC_ALL
    umask 022 # as a login of root's has: the installer inherits it

    # Stamped in by bootstrap.py.
    product='@PRODUCT@'
    tool='@TOOL@'
    release='@RELEASE@'
    supported='@SUPPORTED@' # ID:VERSION_ID:machine, a space between two
    supported_words='@SUPPORTED_WORDS@'
    installer='@INSTALLER@'
    installer_url='@INSTALLER_URL@'
    installer_sha256='@INSTALLER_SHA256@'
    cosign_version='@COSIGN_VERSION@'
    cosign_url='@COSIGN_URL@'
    cosign_sha256='@COSIGN_SHA256@'
    signed_by='@SIGNED_BY@'
    issuer='@ISSUER@'
    provenance='@PROVENANCE@'
    report='@REPORT@'
    bundle="$installer.sigstore.json"
    folder=''

    # Remove what this run downloaded, however it ends.
    clean() {
        [ -z "$folder" ] || rm -rf -- "$folder"
    }
    trap clean EXIT

    # stop WORDS: end with a refusal.
    stop() {
        printf '%s\n' "$tool: $1" "Nothing was changed on this server." >&2
        exit 1
    }
    # unsupported WORDS: a refusal of the server itself (HT-R-002).
    unsupported() {
        printf '%s\n' "$tool: $1" "Nothing was changed on this server." \
            "Supported: $supported_words." >&2
        exit 1
    }

    if [ "$EUID" -ne 0 ]; then
        stop "This must run as root, since it installs system packages and services, and this is user ID $EUID. Run it with sudo."
    fi

    # The machine and the release, only read, never run. A value with an odd
    # character is not shown.
    machine=$(uname -m 2>/dev/null) || machine=''
    case $machine in '' | *[!A-Za-z0-9._-]*) machine='of an unknown kind' ;; esac
    case " $supported " in
        *":$machine "*) ;;
        *) unsupported "This server's processor is $machine. $product's installer and images are built for other processors only. Use a server with a supported one." ;;
    esac
    id='' version=''
    if [ -r /etc/os-release ]; then
        while IFS= read -r line || [ -n "$line" ]; do
            value=${line#*=}
            case $value in
                \"*\") value=${value#\"} value=${value%\"} ;;
                \'*\') value=${value#\'} value=${value%\'} ;;
            esac
            case $line in
                ID=*) id=$value ;;
                VERSION_ID=*) version=$value ;;
            esac
        done </etc/os-release
    fi
    case $id in '' | *[!A-Za-z0-9._-]*) id='an unknown system' ;; esac
    case $version in '' | *[!A-Za-z0-9._-]*) version='(no version)' ;; esac
    found=''
    for each in $supported; do # split at its spaces on purpose
        [ "$each" != "$id:$version:$machine" ] || found=$each
    done
    if [ -z "$found" ]; then
        unsupported "This server runs $id $version (/etc/os-release). The installer is built and tested for other systems only, and on this one a step can fail half-way. Use a server with a supported system."
    fi

    missing='' packages=''
    for program in curl uname sha256sum mktemp chmod rm; do
        command -v "$program" >/dev/null && continue
        missing="$missing $program"
        case "$program $packages" in
            curl*) packages="$packages curl" ;;
            *coreutils*) ;;
            *) packages="$packages coreutils" ;;
        esac
    done
    if ! [ -x /usr/bin/python3 ]; then
        missing="$missing /usr/bin/python3" packages="$packages python3"
    fi
    if [ -n "$missing" ]; then
        unsupported "This server lacks these programs, which the installation needs:$missing. Install these packages with the system's package manager:$packages. Then run this again."
    fi

    # Never /tmp, where others may write.
    folder=$(mktemp -d "/root/$tool.XXXXXXXXXX") || folder=''
    case $folder in
        "/root/$tool."?*) ;;
        *)
            folder=''
            stop "No folder could be made in /root (any message is above). Look whether the disk is full or cannot be written, then run this again."
            ;;
    esac

    # fetch WHAT URL FILE BYTES: download one file, over HTTPS alone.
    fetch() {
        curl -q --noproxy '*' --proto '=https' --proto-redir '=https' --tlsv1.2 \
            --globoff --location --max-redirs 5 --connect-timeout 10 \
            --max-time 900 --max-filesize "$4" --fail --silent --show-error \
            --output "$folder/$3" "$2" ||
            stop "$1 could not be downloaded from $2 (curl's message is above). Look whether this server reaches the Internet over HTTPS without a proxy, then run this again."
    }
    # hold WHAT FILE SHA256: refuse any other file than the stamped one.
    hold() {
        found=$(sha256sum "$folder/$2") || found='none'
        found=${found%% *}
        [ "$found" = "$3" ] ||
            stop "$1 was downloaded, but it is not the right file (sha256 $found, not $3), and was not run. Something between this server and GitHub may have changed it. Run this again; if it happens again, report it at $report."
    }

    printf '%s\n' "Fetching the installer of $product $release."
    fetch "The installer" "$installer_url" "$installer" 16777216
    hold "The installer" "$installer" "$installer_sha256"
    fetch "The installer's signature" "$installer_url.sigstore.json" "$bundle" 16777216
    printf '%s\n' "Fetching cosign $cosign_version (about 150 MB), which checks who made the installer."
    fetch "cosign $cosign_version" "$cosign_url" cosign 268435456
    hold "cosign $cosign_version" cosign "$cosign_sha256"
    chmod 0700 "$folder/cosign" || stop "cosign could not be made ready to run in $folder."
    HOME=$folder "$folder/cosign" verify-blob-attestation --timeout 5m \
        --bundle "$folder/$bundle" --type "$provenance" \
        --certificate-identity "$signed_by" \
        --certificate-oidc-issuer "$issuer" \
        "$folder/$installer" >/dev/null ||
        stop "cosign did not confirm that ParishKit's release $release made the installer (cosign's message is above), so it was not run. If that message is about the network, run this again; otherwise report it at $report."
    rm -rf -- "${folder:?}/cosign" "${folder:?}/$bundle" "${folder:?}/.sigstore"

    # The checks change nothing, so nothing of them stays (HT-R-036).
    if [ "$*" = --check-host ]; then
        /usr/bin/python3 -IS "$folder/$installer" --check-host
        exit
    fi
    # The installer starts its own file again while it runs, so that stays.
    printf '%s\n' "The installer passed its checks. It is $folder/$installer. You may delete that folder once the installer has ended."
    # sudo gives a command a terminal of its own, and starts one with a pipe on
    # standard input, as here, in the background of it. It brings the command
    # forward once that is stopped for changing the terminal; until then the
    # installer would refuse to ask. So this process sets the terminal to what
    # it is already, and becomes the installer. It must be this very process,
    # not a child such as stty: sudo-rs before 0.2.14 (Ubuntu 26.04) wakes this
    # one alone, and would leave a child stopped for good. Where nobody could
    # wake it, the system gives an error instead, and the installer decides.
    if { : </dev/tty; } 2>/dev/null; then
        exec </dev/tty
        exec /usr/bin/python3 -ISc 'if True:
            import contextlib, os, sys, termios
            with contextlib.suppress(termios.error):
                termios.tcsetattr(0, termios.TCSANOW, termios.tcgetattr(0))
            os.execv("/usr/bin/python3", ["/usr/bin/python3", "-IS", *sys.argv[1:]])
            ' "$folder/$installer" "$@"
    fi
    exec /usr/bin/python3 -IS "$folder/$installer" "$@"
}

{ bootstrap "$@"; }
