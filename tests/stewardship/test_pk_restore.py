"""The same-host restore command, tools/stewardship-ops/pk-restore (#608).

The host has Docker but not the ParishKit package, so the command is a bash
script. These tests run it with stand-ins on PATH: a `docker` that answers
as a set-up deployment would and records every call, `crontab`,
`systemctl` and `df`, and a `timeout` that skips its options (and answers
124, as an expired limit does, for a call containing FAKE_TIMEOUT). What is
pinned: usage errors and `plan` run no Docker command; every guard (the
database marker, the typed UUID, cron jobs and timers, the files' and the
manifest's digests, the database state each --from implies, the archive's
members, the image's digest and commands, the deployment YAML in the
image, restore-check, free space, a failed container listing) refuses
before anything stops; a run collects static files and validates the YAML
before the stop, moves every tree aside rather than deleting it, restores
the set's files, converts the dump on disk and loads it in one named
transaction, deletes the plaintext copies, retargets, moves the collected
static tree in, ends automation sessions, begins the restore review and
starts only web and caddy; a failed or expired load ends its session,
deletes the copies and says, from the schema comment the load's own
transaction writes, whether it committed and where to resume; a signal
during the load stops it at once (with a real `timeout`: the host's own,
then GNU's); and --from resumes from the state it checks. No container
runs, so the image's own commands are out of scope.
"""

# PS-R-018: this file may run only in a test container; outside one,
# tests/conftest.py leaves it out before import and this refuses the import.
# ruff: noqa: E402
import os
import sys

if sys.platform != "linux" or os.environ.get("PARISHKIT_CONTAINER_TESTS") != "1":
    raise RuntimeError(
        f"{__name__} runs only on Linux with PARISHKIT_CONTAINER_TESTS=1 "
        "(a test container or CI; PS-R-018, tests/conftest.py)"
    )

import hashlib
import io
import json
import re
import shutil
import signal
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

from .host_stubs import install_gnu_tools, install_gnutimeout

# This module runs pk-restore for real, kill paths included, so all of
# it, its static checks and any test added later too, runs only isolated
# (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "stewardship-ops" / "pk-restore"
UUID = "00000000-0000-4000-8000-000000000000"
IMAGE = "ghcr.io/example/stewardship@sha256:" + "b" * 64
SET = "20261010T020000Z"
# How flock is asked for the run's own lock, on the runtime root (#3983).
ROOT_LOCK = "-E 75 -n 8"
# Step 8's recreate of valkey, so it reads the restored ACL file (#2631).
RECREATE_VALKEY = " up --detach --wait --force-recreate --no-deps valkey"
HELP = (
    "usage: pk-stewardship [{health,validate-deployment,collect-static,"
    "retarget-image,restore-check,revoke-automation-sessions,restore-begin}]"
)

# Records each call in FAKE_LOG. FAKE_MARKER is the database marker
# (FAKE_NO_ANSWER: the question for it fails),
# FAKE_RECORDED the recorded manifest digest (gone once a load committed),
# FAKE_COMMENT the public schema's comment (default: what the last
# committed load set), FAKE_LATER_ROWS whether backup rows started at or
# after the set (default: until a load committed), FAKE_DBSIZE the
# database's size in bytes,
# FAKE_DIGESTS what a RepoDigests inspect answers (FAKE_DIGEST_PAD adds a
# long tail after it), FAKE_HELP the image's help text, FAKE_CHECK
# restore-check's exit status, FAKE_VALIDATE validate-deployment's,
# FAKE_BACKUP a running backup-worker's id, FAKE_PS_FAIL a failed listing,
# FAKE_RUNNING the project's running services,
# FAKE_SIGIGN whether each call writes the signals it started with ignored
# (SigIgn, from /proc) to sigign,
# FAKE_LOAD_STATUS the load's exit status after it committed,
# FAKE_HEALTH_FAILS how many health tries fail first, FAKE_HANG a
# pattern whose call records its pid and sleeps (FAKE_HANG_SECONDS, 30 by
# default), FAKE_FAIL a pattern whose call exits 1, FAKE_ANSWERS the lines of
# the list of lost answers and FAKE_ANSWERS_STOPPED those once the services are
# stopped (none once a load committed), FAKE_ANSWERS_ERROR what psql says
# instead (FAKE_ANSWERS_WHEN: up, stopped or always, the default),
# FAKE_ANSWERS_CUT an answer that breaks off. An `exec` into the
# postgres container runs its command here (psql is emulated, pg_restore is a
# stand-in), with paths inside the container mapped to FAKE_STORE.
# retarget-image rewrites the record; collect-static writes a file into its
# destination.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >>"$FAKE_LOG"
# FAKE_SIGIGN: record the ignored signals each call started with (Linux).
if [ -n "${FAKE_SIGIGN:-}" ]; then
    call=$*
    echo "$(sed -n 's/^SigIgn:[[:space:]]*//p' /proc/self/status) ${call//$'\n'/ }" \
        >>"$FAKE_STATE/sigign"
fi
if [ -n "${FAKE_FAIL:-}" ] && [[ "$*" == *"$FAKE_FAIL"* ]]; then exit 1; fi
if [ -n "${FAKE_HANG:-}" ] && [[ "$*" == *"$FAKE_HANG"* ]]; then
    echo $$ >"$FAKE_STATE/hang.pid"
    exec /bin/sleep "${FAKE_HANG_SECONDS:-30}"
fi
last=${*: -1}
host() { echo "${1//\/var\/lib\/postgresql/$FAKE_STORE}"; }
if [[ " $* " == *" exec -T "* ]]; then
    args=("$@")
    i=0
    while [ "${args[$i]}" != exec ]; do i=$((i + 1)); done
    i=$((i + 2))
    while [ "${args[$i]}" = -e ]; do i=$((i + 2)); done
    i=$((i + 1))
    cmd=()
    for a in "${args[@]:$i}"; do cmd+=("$(host "$a")"); done
    [ "${cmd[0]}" != timeout ] || cmd=("${cmd[@]:2}")
    case ${cmd[0]} in
        psql)
            case "$*" in
                *"SELECT pg_reload_conf()"*)
                    printf "%s\n" "2026-10-25 04:00:00.000001+00" t ;;
                *" -v backup_began="*)
                    # The list of lost answers (#4246); its query on stdin.
                    cat >"$FAKE_STATE/answers.sql"
                    now=up
                    rows=${FAKE_ANSWERS:-}
                    if grep -q " stop web " "$FAKE_LOG"; then
                        now=stopped
                        rows=${FAKE_ANSWERS_STOPPED-$rows}
                    fi
                    case ${FAKE_ANSWERS_WHEN:-always} in
                        always | "$now")
                            if [ -n "${FAKE_ANSWERS_ERROR:-}" ]; then
                                echo "$FAKE_ANSWERS_ERROR" >&2; exit 3
                            fi ;;
                    esac
                    [ ! -e "$FAKE_STATE/comment" ] || rows=""
                    [ -z "$rows" ] || printf '%b\n' "$rows"
                    [ -n "${FAKE_ANSWERS_CUT:-}" ] || echo end ;;
                *" -v since=infinity"*)
                    # The hba check of the file alone, before the reload:
                    # FAKE_HBA_FILE, or what every good file answers.
                    cat >/dev/null
                    echo "${FAKE_HBA_FILE:-hba_reload_pending}" ;;
                *" -v since="*)
                    # FAKE_HBA: the hba check's answers after the reload,
                    # one per call, the last repeated (the query on stdin).
                    cat >/dev/null
                    read -r -a answers <<<"${FAKE_HBA:-t}"
                    echo x >>"$FAKE_STATE/hba"
                    n=$(wc -l <"$FAKE_STATE/hba")
                    [ "$n" -le "${#answers[@]}" ] || n=${#answers[@]}
                    echo "${answers[$((n - 1))]}" ;;
                *"shobj_description"*)
                    if [ -n "${FAKE_NO_ANSWER-}" ]; then
                        echo "Container is restarting" >&2; exit 1
                    fi
                    echo "${FAKE_MARKER-parishkit-stewardship:$FAKE_UUID}" ;;
                *"obj_description"*)
                    if [ -n "${FAKE_COMMENT+x}" ]; then echo "$FAKE_COMMENT"
                    else cat "$FAKE_STATE/comment" 2>/dev/null; fi ;;
                *"started_at >= "*)
                    later=${FAKE_LATER_ROWS:-}
                    if [ -z "$later" ]; then
                        if [ -e "$FAKE_STATE/comment" ]; then later=0; else later=1; fi
                    fi
                    if [ "$later" = 0 ]; then echo f; else echo t; fi ;;
                *"relnamespace"*)
                    if [ -n "${FAKE_RELATIONS:-}" ]; then echo "$FAKE_RELATIONS"
                    elif [ -e "$FAKE_STATE/comment" ]; then echo 5; else echo 0; fi ;;
                *"manifest_digest"*)
                    [ -e "$FAKE_STATE/comment" ] || echo "${FAKE_RECORDED-}" ;;
                *"pg_database_size"*) echo "${FAKE_DBSIZE:-1024}" ;;
                *"SHOW max_locks_per_transaction"*) echo "${FAKE_LOCKS:-512}" ;;
                *"pg_stat_activity"*) echo 0 ;;
                *"--single-transaction"*)
                    cp "$FAKE_STORE"/pk-restore-*/restore.sql "$FAKE_STATE/copied"
                    sed -n "s/^COMMENT ON SCHEMA public IS '\(.*\)';$/\1/p" \
                        "$FAKE_STORE"/pk-restore-*/suffix.sql >"$FAKE_STATE/comment"
                    exit "${FAKE_LOAD_STATUS:-0}" ;;
            esac ;;
        pk-stewardship)
            # FAKE_HEALTH_FAILS: how many health tries fail first, each
            # with the probe's cold-start ERROR on standard error.
            if [ "${cmd[1]}" = health ] && [ -n "${FAKE_HEALTH_FAILS:-}" ]; then
                echo x >>"$FAKE_STATE/health"
                if [ "$(wc -l <"$FAKE_STATE/health")" -le "$FAKE_HEALTH_FAILS" ]; then
                    echo "ERROR: dependency observation incomplete;" \
                        "retry diagnostics" >&2
                    exit 3
                fi
            fi ;;
        *) exec "${cmd[@]}" ;;
    esac
    exit 0
fi
# The database network layout (#2111), as in test_upgrade_script: when
# FAKE_LAYOUT_RUNNING names the layout Docker runs (OLD or NEW),
# FAKE_NETWORKS_<layout> is what `network inspect` answers and
# FAKE_POSTGRES_<layout> the networks postgres is on; retarget-image renders
# FAKE_COMPOSE_<FAKE_RENDER_LAYOUT>, and starting postgres and valkey after it
# moves Docker to it.
layout=$(cat "$FAKE_STATE/layout" 2>/dev/null || echo "${FAKE_LAYOUT_RUNNING:-}")
networks_var=FAKE_NETWORKS_$layout
postgres_var=FAKE_POSTGRES_$layout
# FAKE_ONEOFF adds a one-off backup-worker container for the full stop:
# "exited", or else part of a call, just before which one that the first look
# lists as created starts, and then keeps running (#3132).
oneoff=$FAKE_STATE/oneoff
if [ -n "${FAKE_ONEOFF:-}" ]; then
    if [ ! -e "$oneoff" ]; then
        if [[ "$*" == "ps --all --filter "*"{{.ID}} {{.State}}"* ]]; then
            [ "$FAKE_ONEOFF" != exited ] || echo exited >"$oneoff"
            [ "$FAKE_ONEOFF" = exited ] || echo created >"$oneoff"
        fi
    elif [ "$(cat "$oneoff")" = created ] && [[ "$*" == *"$FAKE_ONEOFF"* ]]; then
        echo running >"$oneoff"
    fi
fi
case "$*" in
    "network ls --quiet --filter "*)
        [ -z "$layout" ] || jq -r '.[].Id' <<<"${!networks_var}" ;;
    "network inspect --format {{.Name}}"*)
        jq -r --arg id "$last" '.[] | select(.Id == $id) | .Name' \
            <<<"${!networks_var}" ;;
    "network inspect net-"*) echo "${!networks_var}" ;;
    "network rm "*) echo "$last" >>"$FAKE_STATE/networks_removed" ;;
    "inspect --format "*"NetworkSettings.Networks"*" id-caddy")
        echo "stewardship_proxy " ;;
    "ps --all --quiet --filter "*"service=postgres"*) echo id-postgres ;;
    "inspect id-postgres")
        # Without a layout, postgres runs on the networks the file renders.
        on=${!postgres_var:-$(jq -c '.services.postgres.networks // {}
            | with_entries(.key |= "stewardship_" + .)' "$FAKE_COMPOSE")}
        # FAKE_POSTGRES_CMD: the command postgres runs until starting
        # postgres and valkey recreates it; then the rendered one (#2625).
        cmd=$(jq -c '.services.postgres.command // null' "$FAKE_COMPOSE")
        [ -z "${FAKE_POSTGRES_CMD:-}" ] || [ -e "$FAKE_STATE/postgres_recreated" ] ||
            cmd=$FAKE_POSTGRES_CMD
        echo '[{"State": {"Running": true}, "Config": {"Cmd": '"$cmd"'},' \
            '"NetworkSettings": {"Networks": '"$on"'}}]' ;;
    "ps --all --filter "*"{{.ID}} {{.State}}"*)
        printf '%s\n' "id-postgres running postgres False" \
            "id-valkey running valkey False"
        # FAKE_LAYOUT_CADDY: a same-host restore's caddy, stopped in step 1.
        [ -z "${FAKE_LAYOUT_CADDY:-}" ] || echo "id-caddy exited caddy False"
        [ ! -s "$oneoff" ] || echo "id-backup $(cat "$oneoff") backup-worker True" ;;
    "rm id-"*)
        # As Docker does: it removes the others, and refuses one that runs.
        if [[ "$*" == *" id-backup"* ]]; then
            [ "$(cat "$oneoff")" != running ] || {
                echo "Error response from daemon: cannot remove container" \
                    '"id-backup": container is running: stop the container' \
                    "before removing or force remove" >&2
                exit 1
            }
            : >"$oneoff"
        fi ;;
    *" up --detach --wait postgres valkey")
        touch "$FAKE_STATE/postgres_recreated"
        # Before the retarget (step 5) the set's own rendering starts.
        [ ! -e "$FAKE_STATE/rendered" ] ||
            cp "$FAKE_STATE/rendered" "$FAKE_STATE/layout" ;;
    *" --entrypoint pg_restore "*)
        # The set's runtime row, as pg_restore --data-only prints it.
        printf 'COPY public.stewardship_system_configuration %s FROM stdin;\n' \
            '(created_at, id, mode)'
        printf '2026-10-10\t%s\ttesting\n\\.\n' "${FAKE_SET_ID:-$FAKE_UUID}" ;;
    "ps --all --format "*) printf '%b' "${FAKE_ALL:-}" ;;
    "ps --all --filter "*) printf '%s\n' ${FAKE_CREATED:-postgres valkey web} ;;
    *" ps --all --quiet web") echo webid ;;
    *"NetworkSettings.Networks"*)
        networks=${FAKE_NETWORKS-stewardship_backend stewardship_application-egress}
        for n in $networks; do
            grep -qxF "$n" "$FAKE_STATE/disconnected" 2>/dev/null || echo "$n"
        done ;;
    "network inspect "*)
        case $last in *backend | *proxy) echo true ;; *) echo false ;; esac ;;
    "network disconnect "*)
        [ -n "${FAKE_STUCK:-}" ] || echo "$3" >>"$FAKE_STATE/disconnected" ;;
    *"PortBindings"*) echo "${FAKE_PORTS:-0} ${FAKE_PUBLISH_ALL:-false}" ;;
    "compose ls"*)
        if [ -n "${FAKE_LS_FAIL:-}" ]; then
            echo "Cannot connect to the Docker daemon" >&2
            exit 1
        fi
        name=${FAKE_PROJECT:-stewardship}
        echo '[{"Name":"'"$name"'","ConfigFiles":"'"$FAKE_COMPOSE"'"}]' ;;
    *" ps --services --status running")
        printf '%s\n' ${FAKE_RUNNING:-postgres valkey web caddy} ;;
    *" config --services") printf '%s\n' postgres valkey web worker scheduler caddy ;;
    "ps --quiet "*)
        [ -z "${FAKE_PS_FAIL:-}" ] || exit 1
        echo "${FAKE_BACKUP:-}" ;;
    *"RepoDigests"*)
        echo "${FAKE_DIGESTS:-$last}"
        [ -z "${FAKE_DIGEST_PAD:-}" ] || yes junk | head -n 200000 ;;
    *" --help") echo "$FAKE_HELP" ;;
    *" validate-deployment "*) exit "${FAKE_VALIDATE:-0}" ;;
    *" restore-check "*)
        echo '{"result": "match"}'
        exit "${FAKE_CHECK:-0}" ;;
    *" retarget-image "*)
        echo '{"image": "'"$last"'"}' >"$FAKE_RECORD"
        if [ -n "${FAKE_RENDER_LAYOUT:-}" ]; then
            rendered_var=FAKE_COMPOSE_$FAKE_RENDER_LAYOUT
            echo "${!rendered_var}" >"$FAKE_COMPOSE"
            echo "$FAKE_RENDER_LAYOUT" >"$FAKE_STATE/rendered"
        fi ;;
    *" collect-static --destination "*) echo collected >"$last/app.js" ;;
    *" hba-check --config "*) echo "SELECT 'hba';" ;;
esac
exit 0
"""


def stub(bin_dir, name, body):
    """Write one executable stand-in."""
    path = bin_dir / name
    path.write_text(body)
    path.chmod(0o755)


def sha256(path):
    """The hex SHA-256 of a file."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_tar(path, members):
    """Write a files.tar with the given {name: bytes or None for a directory}.

    A ``Path`` value is a symbolic link to that path.
    """
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as archive:
        for name, data in members.items():
            entry = tarfile.TarInfo(name)
            if isinstance(data, Path):
                entry.type, entry.linkname = tarfile.SYMTYPE, str(data)
                archive.addfile(entry)
            elif data is None:
                entry.type, entry.mode = tarfile.DIRTYPE, 0o700
                archive.addfile(entry)
            else:
                entry.size, entry.mode = len(data), 0o600
                archive.addfile(entry, io.BytesIO(data))


SET_FILES = {
    ".stewardship-provisioned.json": b'{"image": "set"}\n',
    "config": None,
    "config/services": None,
    "config/services/web.yaml": b"set web\n",
    "config/services/compose.json": b"{}\n",
    "credentials": None,
    "credentials/key": b"set key\n",
    "media": None,
    "media/logo.png": b"set logo\n",
}


def not_installed(program):
    """Fail in CI, whose runner must have ``program``, so that its tests
    cannot stop running unseen (#3562); skip anywhere else."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail(f"the CI runner lacks {program}")
    pytest.skip(f"{program} is not installed")


@pytest.fixture
def host(tmp_path):
    """A deployment root, a sealed set's decrypted files and the stand-ins."""
    if shutil.which("jq") is None:
        not_installed("jq")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub(bin_dir, "docker", FAKE_DOCKER)
    try:
        subprocess.run([str(bin_dir / "docker")], env={"FAKE_LOG": os.devnull})
    except PermissionError:
        pytest.skip("the temporary directory cannot run the stand-ins")
    stub(bin_dir, "crontab", '#!/usr/bin/env bash\necho "${FAKE_CRONTAB:-}"\n')
    stub(bin_dir, "systemctl", '#!/usr/bin/env bash\necho "${FAKE_TIMERS:-}"\n')
    stub(
        bin_dir,
        "df",
        "#!/usr/bin/env bash\n"
        'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
        "path=${*: -1}\n"
        'if [ -n "${FAKE_OTHER:-}" ] && [[ $path == *"$FAKE_OTHER"* ]]; then\n'
        '    echo "/dev/y 9 1 99999999 1% /other"; exit 0; fi\n'
        "free=${FAKE_FREE:-99999999}\n"
        'if [ -n "${FAKE_FREE_AFTER:-}" ] && '
        'ls "$FAKE_STORE"/pk-restore-*/restore.sql >/dev/null 2>&1; then\n'
        "    free=$FAKE_FREE_AFTER; fi\n"
        'echo "/dev/x 99999999 1 $free 1% /"\n',
    )
    stub(bin_dir, "sleep", "#!/usr/bin/env bash\nexit 0\n")
    # Step 4's flush: records its arguments and how many trees beside the
    # flushed directory were moved aside already.
    stub(
        bin_dir,
        "sync",
        "#!/usr/bin/env bash\n"
        'echo "$* $(ls -A "${*: -1}/.." | grep -c pre-restore)" '
        '>>"$FAKE_STATE/sync"\n',
    )
    # The off-site copy lock (#235): util-linux flock is not on every test
    # host, so the stand-in records each call (its options and descriptor)
    # and exits with FAKE_FLOCK_FAIL when set (75 is `flock -E 75 -w`'s
    # expired wait), or FAKE_ROOT_LOCK for the run's own lock on the runtime
    # root (#3983). The lock needs GNU stat and ln.
    stub(
        bin_dir,
        "flock",
        '#!/usr/bin/env bash\necho "$*" >>"$FAKE_STATE/flock"\n'
        f'[ "$*" != "{ROOT_LOCK}" ] || exit "${{FAKE_ROOT_LOCK:-0}}"\n'
        '[ -z "${FAKE_FLOCK_FAIL:-}" ] || exit "$FAKE_FLOCK_FAIL"\n',
    )
    install_gnu_tools(bin_dir)
    # This host's name and addresses, and what the public origin resolves to.
    stub(
        bin_dir,
        "hostname",
        "#!/usr/bin/env bash\n"
        'if [ "${1:-}" = -I ]; then echo "${FAKE_ADDRESSES-10.0.0.5}"; '
        'else echo "${FAKE_HOSTNAME:-drillbox}"; fi\n',
    )
    stub(
        bin_dir,
        "getent",
        '#!/usr/bin/env bash\n[ -n "${FAKE_RESOLVES-203.0.113.9}" ] || exit 2\n'
        'echo "${FAKE_RESOLVES-203.0.113.9} STREAM $2"\n',
    )
    # pg_restore --file=SQL DUMP, as the container's would convert it. With
    # FAKE_CONVERT_HANG it leaves a process outside its own tree and, with
    # setsid, its group, which `timeout` signals whole, as a conversion
    # inside the container is outside the docker client's; it keeps the
    # environment (the run's mark). Records its number for the test alone,
    # then hangs itself.
    stub(
        bin_dir,
        "pg_restore",
        "#!/usr/bin/env bash\n"
        'if [ -n "${FAKE_CONVERT_HANG:-}" ]; then\n'
        "    (setsid /bin/sleep 30 </dev/null >/dev/null 2>&1 &\n"
        '        echo "$!" >"$FAKE_STATE/left.pid")\n'
        '    echo "$$" >"$FAKE_STATE/hang.pid"\n'
        "    exec /bin/sleep 30\n"
        "fi\n"
        'cp "${@: -1}" "${1#--file=}"\n',
    )
    # A one-off `docker compose run` that inherited the copy lock's
    # descriptors 8 or 9 is recorded in held-fds (#235).
    stub(
        bin_dir,
        "timeout",
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == *" run --name "* ]] && '
        "{ [ -e /dev/fd/8 ] || [ -e /dev/fd/9 ]; }; "
        'then echo "$*" >>"$FAKE_STATE/held-fds"; fi\n'
        'if [ -n "${FAKE_TIMEOUT:-}" ] && [[ "$*" == *"$FAKE_TIMEOUT"* ]]; then '
        "exit 124; fi\n"
        'while [[ $1 == -* ]]; do shift; done; shift; exec "$@"\n',
    )
    root = tmp_path / "root"
    services = root / "config" / "services"
    services.mkdir(parents=True)
    store = root / "run" / "persistent" / "postgresql"
    store.mkdir(parents=True)
    paths = {
        "root": str(root),
        "config": str(root / "config"),
        "credentials": str(root / "credentials"),
        "media": str(root / "run" / "persistent" / "media"),
        "postgresql": str(store),
        "cache": str(root / "cache"),
        "backups": str(root / "backups"),
        "logs": str(root / "logs"),
        "reports": str(root / "reports"),
        "run": str(root / "run"),
        "persistent_root": str(root / "run" / "persistent"),
        "caddy": str(root / "run" / "persistent" / "caddy"),
        "valkey": str(root / "run" / "persistent" / "valkey"),
    }
    document = {
        "deployment": {
            "paths": paths,
            "postgres": {"name": "stw"},
            "public_origin": "https://stewardship.example.org",
        }
    }
    (services / "web.yaml").write_text(json.dumps(document))
    # The set's own rendering, marked so a test can tell it was restored.
    set_web = json.dumps({**document, "set": True}).encode()
    compose = services / "compose.json"
    compose.write_text("{}\n")
    (root / "credentials").mkdir()
    (root / "credentials" / "key").write_text("current key\n")
    (root / "run" / "persistent" / "media").mkdir(parents=True)
    (root / "cache" / "static").mkdir(parents=True)
    (root / "cache" / "static" / "old.js").write_text("old\n")
    (root / "logs").mkdir()
    (root / "backups").mkdir(mode=0o700)
    record = root / ".stewardship-provisioned.json"
    record.write_text('{"image": "current"}\n')
    decrypted = tmp_path / "decrypted"
    decrypted.mkdir()
    dump = decrypted / "database.pgdump"
    dump.write_bytes(b"PGDMP fake dump\n")
    files = decrypted / "files.tar"
    write_tar(files, {**SET_FILES, "config/services/web.yaml": set_web})
    set_dir = tmp_path / "backups" / SET
    set_dir.mkdir(parents=True)
    manifest = set_dir / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "image": IMAGE,
                "migrations": [["stewardship", "0001_initial"]],
                "database": {"plaintext_sha256": sha256(dump)},
                "files": {"plaintext_sha256": sha256(files)},
            }
        )
    )
    yaml = tmp_path / "deployment.yaml"
    yaml.write_text("deployment: {}\n")
    yaml.chmod(0o644)  # a world-readable file, as Production keeps it
    (tmp_path / "state").mkdir()
    (tmp_path / "work").mkdir()
    (tmp_path / "lists").mkdir()
    (tmp_path / "cron.d").mkdir()
    (tmp_path / "crontab").write_text("# m h dom mon dow user command\n")
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_LOG": str(tmp_path / "docker.log"),
        "FAKE_STATE": str(tmp_path / "state"),
        "FAKE_COMPOSE": str(compose),
        "FAKE_RECORD": str(record),
        "FAKE_STORE": str(store),
        "FAKE_UUID": UUID,
        "FAKE_HELP": HELP,
        "FAKE_RECORDED": sha256(manifest),
        "PK_RESTORE_OWNER": f"{os.getuid()}:{os.getgid()}",
        "PK_RESTORE_CRON_DIR": str(tmp_path / "cron.d"),
        "PK_RESTORE_CRONTAB": str(tmp_path / "crontab"),
        "PK_RESTORE_LIST_DIR": str(tmp_path / "lists"),
        # mktemp's own default differs by platform (/tmp on Linux, the
        # per-user folder on macOS); pin it so every host path is the test's.
        "TMPDIR": str(tmp_path / "work"),
    }
    return {
        "tmp": tmp_path,
        "root": root,
        "store": store,
        "env": env,
        "dump": dump,
        "files": files,
        "set": set_dir,
        "manifest": manifest,
        "yaml": yaml,
        "record": record,
    }


def arguments(host, *extra):
    """The full option list for a run against the fixture's deployment."""
    return [
        "--confirm-deployment",
        UUID,
        "--set",
        str(host["set"]),
        "--database-dump",
        str(host["dump"]),
        "--files-tar",
        str(host["files"]),
        "--deployment-yaml",
        str(host["yaml"]),
        "--runtime-root",
        str(host["root"]),
        *extra,
    ]


def restore(host, *extra, mode="run", typed=UUID, **fake):
    """Run pk-restore; return (result, the Docker calls of this run)."""
    log = host["tmp"] / "docker.log"
    before = len(log.read_text().splitlines()) if log.exists() else 0
    result = subprocess.run(
        ["bash", str(SCRIPT), mode, *arguments(host, *extra)],
        input=f"{typed}\n",
        env={**host["env"], **fake},
        capture_output=True,
        text=True,
        timeout=60,
    )
    calls = log.read_text().splitlines()[before:] if log.exists() else []
    return result, calls


def output(result):
    """Everything the run printed."""
    return result.stdout + result.stderr


def stopped(calls):
    """Whether any call stopped a service or changed the database."""
    return any(" stop " in c or "--single-transaction" in c for c in calls)


def test_the_script_is_executable_bash():
    """An executable bash script that parses."""
    assert SCRIPT.read_text().startswith("#!/usr/bin/env bash\n")
    assert os.access(SCRIPT, os.X_OK)
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_shellcheck_is_clean():
    """The script passes shellcheck as bash."""
    if shutil.which("shellcheck") is None:
        not_installed("shellcheck")
    result = subprocess.run(
        ["shellcheck", "-s", "bash", str(SCRIPT)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "change",
    [
        ("--confirm-deployment", "0000000-0000-4000-8000-000000000000"),
        ("--set", "/tmp/not-a-set"),
        ("--image", "ghcr.io/example/stewardship:v1"),
        ("--from", "1"),
        ("--from", "5"),
        ("--from", "8"),
        ("--project", "Bad Name"),
        ("--runtime-root", "/srv/a,b"),
        ("--bogus", "x"),
    ],
)
def test_usage_errors_run_nothing(host, change):
    """A malformed option is a usage error before any Docker call."""
    result, calls = restore(host, *change)
    assert result.returncode == 2, result.stderr
    assert calls == []


def test_plan_runs_nothing_and_writes_nothing(host):
    """`plan` prints every step and touches neither Docker nor the root."""
    before = sorted(p.relative_to(host["root"]) for p in host["root"].rglob("*"))
    result, calls = restore(host, mode="plan")
    assert result.returncode == 0, result.stderr
    # Only the read-only project lookup `run` also makes (#2632).
    assert len(calls) == 1 and calls[0].startswith("compose ls ")
    for text in (SET, IMAGE, "\n1. ", "\n4. ", "\n6. ", "\n7. ", "\n8. "):
        assert text in result.stdout
    after = sorted(p.relative_to(host["root"]) for p in host["root"].rglob("*"))
    assert after == before


def test_a_run_prefers_gnus_timeout(host):
    """With a `gnutimeout` on the host (Ubuntu 26.04), its calls run under it
    (#3563)."""
    bin_dir = host["tmp"] / "bin"
    install_gnutimeout(bin_dir)
    result, _ = restore(host)
    assert result.returncode == 0, output(result)
    asked = (bin_dir / "gnutimeout.calls").read_text()
    assert asked.startswith("--kill-after=30 ") and "--single-transaction" in asked


def loaded_marker(host):
    """The schema comment step 6's transaction writes for the fixture's set."""
    return f"pk-restore:{SET}:{sha256(host['manifest'])}"


def test_a_run_restores_and_stops_for_the_review(host):
    """The steps in the runbook's order, keeping every replaced tree."""
    root = host["root"]
    # A plaintext copy an earlier run left behind is deleted by the checks.
    stale = host["store"] / "pk-restore-20261001T000000Z"
    stale.mkdir()
    (stale / "restore.pgdump").write_text("old\n")
    result, calls = restore(host)
    assert result.returncode == 0, output(result)
    joined = "\n".join(calls)

    def first(text):
        return next(i for i, c in enumerate(calls) if text in c)

    # The guards and the offline work come before the stop; then the steps.
    order = [
        "shobj_description",
        "obj_description('public'",
        "manifest_digest",
        "pull --quiet " + IMAGE,
        " validate-deployment --config /run/operator.yaml",
        'rm -rf -- "$1"/pk-restore-* sh /var/lib/postgresql',
        " restore-check --manifest /set/manifest.json",
        "pg_database_size",
        " collect-static --destination ",
        " stop web worker scheduler caddy",
        'cat >"$1/restore.pgdump" sh /var/lib/postgresql/pk-restore-',
        "sha256sum /var/lib/postgresql/pk-restore-",
        'pg_restore --file="$1/restore.sql"',
        "rm -f /var/lib/postgresql/pk-restore-",
        "-e PGAPPNAME=pk-restore postgres",
        " retarget-image --config /run/operator.yaml --image " + IMAGE,
        " pull --quiet",
        "DELETE FROM public.stewardship_source_drop_example",
        "admin-recovery revoke-automation-sessions",
        f"admin-recovery restore-begin --config {root}/config/services/"
        f"admin-recovery.yaml --backup-at {SET}",
        RECREATE_VALKEY,
        " up --detach --wait web caddy",
        "pk-stewardship health",
    ]
    positions = [first(text) for text in order]
    assert positions == sorted(positions)
    # The load is one named transaction: the reset first, the marker last.
    load = calls[first("--single-transaction")]
    assert load.index("prefix.sql") < load.index("restore.sql")
    assert load.index("restore.sql") < load.index("suffix.sql")
    assert (host["tmp"] / "state" / "comment").read_text().strip() == (
        loaded_marker(host)
    )
    # A set with migrations in its manifest is checked without its dump.
    assert "--dump" not in joined
    # Nothing is written to a container's memory-backed /tmp. The host's
    # own paths sit under the test's temporary directory, which may itself
    # be under /tmp, so they are left out of the check.
    assert "/tmp/" not in joined.replace(str(host["tmp"]), "<test>")
    # Only web and caddy start; the background services stay stopped.
    assert not any(" up " in c and ("worker" in c or "scheduler" in c) for c in calls)
    # The dump went through pg_restore on disk; every copy is gone, the
    # stale one included.
    copied = (host["tmp"] / "state" / "copied").read_bytes()
    assert copied == host["dump"].read_bytes()
    assert list(host["store"].iterdir()) == []
    # Every replaced tree is kept beside the restored one.
    stamp = next(p.name for p in root.glob("config.pre-restore-*"))[len("config") :]
    assert json.loads((root / "config" / "services" / "web.yaml").read_text())["set"]
    assert (root / f"credentials{stamp}" / "key").read_text() == "current key\n"
    assert (root / "credentials" / "key").read_text() == "set key\n"
    assert (root / "run" / "persistent" / "media" / "logo.png").read_text() == (
        "set logo\n"
    )
    assert (root / "run" / "persistent" / f"media{stamp}").is_dir()
    assert (root / f".stewardship-provisioned.json{stamp}").read_text() == (
        '{"image": "current"}\n'
    )
    assert json.loads(host["record"].read_text()) == {"image": IMAGE}
    assert (root / "credentials" / "key").stat().st_mode & 0o777 == 0o600
    assert (root / "cache" / f"static{stamp}" / "old.js").exists()
    assert [p.name for p in (root / "cache" / "static").iterdir()] == ["app.js"]
    assert not (root / "cache" / "static.next").exists()
    assert not list(root.glob(".restore-staging.*"))
    # The extracted files were flushed once, before the first move.
    flushed = (host["tmp"] / "state" / "sync").read_text()
    assert re.fullmatch(r"-f \S+/\.restore-staging\.\w+ 0\n", flushed), flushed
    # Each step is logged with a timestamp, to the terminal and the log.
    logs = list((root / "logs").glob("restore-*.log"))
    assert len(logs) == 1
    text = logs[0].read_text()
    assert "==> " in text and "8. Starting web and caddy" in text
    assert "Restore review" in result.stdout


@pytest.mark.parametrize(
    ("fake", "typed", "message"),
    [
        ({"FAKE_MARKER": "parishkit-stewardship:other"}, UUID, "provisioning marker"),
        ({}, "00000000-0000-4000-8000-000000000001", "typed UUID"),
        ({"FAKE_CRONTAB": "0 2 * * * docker compose run backup-worker"}, UUID, "cron"),
        ({"FAKE_TIMERS": "Mon 02:00 stewardship-backup.timer"}, UUID, "timers"),
        ({"FAKE_FAIL": "manifest_digest"}, UUID, "cannot read stewardship_backup_"),
        ({"FAKE_RECORDED": ""}, UUID, "older restore, or a set this deployment"),
        ({"FAKE_RECORDED": "0" * 64}, UUID, "not the manifest"),
        ({"FAKE_DIGESTS": "ghcr.io/example/other@sha256:" + "b" * 64}, UUID, "carry"),
        ({"FAKE_HELP": "usage: [{health,restore-check}]"}, UUID, "no validate-"),
        ({"FAKE_VALIDATE": "2"}, UUID, "does not load"),
        ({"FAKE_CHECK": "3"}, UUID, "does not match its own image"),
        ({"FAKE_CHECK": "4"}, UUID, "users swap"),
        ({"FAKE_CHECK": "2"}, UUID, "refused"),
        ({"FAKE_FREE": "1000"}, UUID, "KiB free"),
        ({"FAKE_DBSIZE": str(10**12)}, UUID, "the restore needs"),
        ({"FAKE_OTHER": "persistent"}, UUID, "on another filesystem"),
        ({"FAKE_OTHER": "persistent/media"}, UUID, "on another filesystem"),
        ({"FAKE_PS_FAIL": "1"}, UUID, "cannot list running backup-worker"),
    ],
)
def test_every_guard_refuses_before_anything_stops(host, fake, typed, message):
    """A failed check exits 1, says why and has stopped nothing."""
    result, calls = restore(host, typed=typed, **fake)
    assert result.returncode == 1, output(result)
    assert message in output(result)
    assert "nothing changed" in output(result)
    assert not stopped(calls)
    assert not list(host["root"].glob("*.pre-restore-*"))


@pytest.mark.parametrize("status", ["3", "4"])
def test_a_set_checked_with_another_image_names_its_own(host, status):
    """Exit 3 or 4 from an --image that did not take the set names the one
    that did: an older image answers 4 for any earlier set too (#3728)."""
    other = "ghcr.io/example/stewardship@sha256:" + "c" * 64
    result, calls = restore(host, "--image", other, FAKE_CHECK=status)
    assert result.returncode == 1, output(result)
    assert f"taken under {IMAGE}: run again without --image" in output(result)
    assert "users swap" not in output(result)
    assert not stopped(calls)


def test_a_mismatched_set_that_names_no_image_points_to_the_notes(host):
    """A set from before the manifest recorded its image cannot name it."""
    manifest = json.loads(host["manifest"].read_text())
    del manifest["image"]
    host["manifest"].write_text(json.dumps(manifest))
    result, calls = restore(
        host,
        "--image",
        IMAGE,
        FAKE_CHECK="3",
        FAKE_RECORDED=sha256(host["manifest"]),
    )
    assert result.returncode == 1, output(result)
    assert "the image the operators' notes name" in output(result)
    assert not stopped(calls)


def test_an_unreadable_yaml_is_named_not_called_an_unknown_field(host):
    """A YAML the container user cannot read gets the plain refusal."""
    host["yaml"].chmod(0o200)  # the test user is the container user
    result, calls = restore(host)
    assert result.returncode == 1, output(result)
    text = output(result)
    assert "not readable by the container's user" in text
    assert str(host["yaml"]) in text
    assert "0644" in text
    assert "does not load" not in text
    assert not stopped(calls)


def _as_root_for_other_owner(host):
    """Make the script think it runs as root so a foreign owner is allowed.

    Without it the run refuses earlier ("run as root") for any owner but the
    test user, so the group and other columns could not be reached.
    """
    fake_id = Path(host["env"]["PATH"].split(":")[0]) / "id"
    fake_id.write_text('#!/bin/sh\n[ "$1" = -u ] && echo 0 || exec /usr/bin/id "$@"\n')
    fake_id.chmod(0o755)


def test_a_group_readable_yaml_is_accepted_for_the_runtime_group(host):
    """Mode 0640 passes when the container user shares the file's group."""
    host["yaml"].chmod(0o640)
    # Another uid in the file's own group: the group column decides.
    _as_root_for_other_owner(host)
    host["env"]["PK_RESTORE_OWNER"] = f"{os.getuid() + 1}:{host['yaml'].stat().st_gid}"
    result, _ = restore(host)
    assert "not readable by the container's user" not in output(result)


def test_an_other_only_yaml_is_refused_for_a_stranger(host):
    """Mode 0640 refuses when the container user is neither owner nor group."""
    host["yaml"].chmod(0o640)
    _as_root_for_other_owner(host)
    host["env"]["PK_RESTORE_OWNER"] = (
        f"{os.getuid() + 1}:{host['yaml'].stat().st_gid + 1}"
    )
    result, calls = restore(host)
    assert result.returncode == 1, output(result)
    assert "not readable by the container's user" in output(result)
    assert not stopped(calls)


def test_a_readable_but_invalid_yaml_keeps_the_unknown_field_message(host):
    """A world-readable YAML that fails validation keeps the old advice."""
    host["yaml"].chmod(0o644)
    result, calls = restore(host, FAKE_VALIDATE="2")
    assert result.returncode == 1, output(result)
    assert "does not load" in output(result)
    assert "not readable" not in output(result)
    assert not stopped(calls)


def test_the_system_crontab_is_checked(host):
    """A backup line in /etc/crontab refuses too."""
    (host["tmp"] / "crontab").write_text("0 2 * * * root rclone copy x y\n")
    result, calls = restore(host)
    assert result.returncode == 1
    assert "rclone copy" in output(result)
    assert not stopped(calls)


DPKG_TIMER = (
    "Tue 2026-10-13 00:00:00 EDT 14h Mon 2026-10-12 00:00:47 EDT 9h ago "
    "dpkg-db-backup.timer dpkg-db-backup.service"
)


def test_the_os_dpkg_backup_timer_is_ignored(host):
    """Debian and Ubuntu's own dpkg-db-backup timer is not a backup job."""
    result, _ = restore(host, FAKE_TIMERS=DPKG_TIMER)
    assert result.returncode == 0, output(result)


def test_the_dpkg_timer_does_not_hide_a_backup_timer(host):
    """Only the dpkg row is ignored; a backup timer beside it refuses."""
    timers = DPKG_TIMER + "\nMon 02:00 stewardship-backup.timer x.service"
    result, calls = restore(host, FAKE_TIMERS=timers)
    assert result.returncode == 1, output(result)
    assert "timers" in output(result)
    assert "stewardship-backup.timer" in output(result)
    assert not stopped(calls)


def test_the_dpkg_exception_is_for_timers_only(host):
    """A cron line naming the dpkg units is still a backup job."""
    line = "0 2 * * * /usr/local/bin/backup dpkg-db-backup.timer dpkg-db-backup.service"
    result, calls = restore(host, FAKE_CRONTAB=line)
    assert result.returncode == 1, output(result)
    assert "cron" in output(result)
    assert not stopped(calls)


LOCAL_IMAGE = "parishkit-stewardship-local:" + "c" * 40 + "-1791805639"


def local_environment(
    host, clock="normal", image=LOCAL_IMAGE, marker=True, profile="local"
):
    """Make the fixture the local laptop environment's deployment.

    marker and profile are the two signals local mode needs together; a
    clock of None leaves the clock-mode file missing.
    """
    root = host["root"]
    if marker:
        (root / ".parishkit-local").write_text("local\n")
    if clock is not None:
        (root / "run" / "local" / "clock").mkdir(parents=True)
        (root / "run" / "local" / "clock" / "mode").write_text(f"{clock}\n")
    host["yaml"].write_text(f"deployment:\n  profile: {profile}\n")
    manifest = json.loads(host["manifest"].read_text())
    host["manifest"].write_text(json.dumps({**manifest, "image": image}))
    host["env"]["FAKE_RECORDED"] = sha256(host["manifest"])
    # The local environment's project (the script's local default).
    host["env"]["FAKE_PROJECT"] = "parishkit-local"


def test_the_local_environment_restores_with_its_local_tag(host):
    """A local build tag is used as built: never pulled, digest unchecked."""
    local_environment(host)
    result, calls = restore(host)
    assert result.returncode == 0, output(result)
    assert not any(c.startswith("pull ") or " pull " in c for c in calls)
    assert "image inspect " + LOCAL_IMAGE in calls
    assert any(" retarget-image " in c and c.endswith(LOCAL_IMAGE) for c in calls)
    assert any(" up --detach --wait web caddy" in c for c in calls)


@pytest.mark.parametrize(
    ("clock", "fake", "message"),
    [
        ("fake", {}, "clock mode is fake"),
        ("normal", {"FAKE_FAIL": "image inspect"}, "is not in the VM"),
    ],
)
def test_the_local_environment_refuses_before_anything_stops(
    host, clock, fake, message
):
    """A fake-clock deployment or a missing local image refuses."""
    local_environment(host, clock=clock)
    result, calls = restore(host, **fake)
    assert result.returncode == 1, output(result)
    assert message in output(result)
    assert not stopped(calls)


@pytest.mark.parametrize(
    ("marker", "profile"), [(True, "production"), (False, "local")]
)
def test_one_local_signal_alone_is_not_local_mode(host, marker, profile):
    """Without both the marker and the profile, a local tag is a usage error."""
    local_environment(host, marker=marker, profile=profile)
    result, calls = restore(host)
    assert result.returncode == 2, output(result)
    assert "complete reference" in output(result)
    assert calls == []


def test_the_local_environment_needs_its_clock_mode(host):
    """Both signals with no clock-mode file refuse before anything stops."""
    local_environment(host, clock=None)
    result, calls = restore(host)
    assert result.returncode == 1, output(result)
    assert "clock mode is missing" in output(result)
    assert not stopped(calls)


def test_the_local_plan_says_nothing_is_pulled(host):
    """The plan's checks describe the local image, not a pull."""
    local_environment(host)
    result, calls = restore(host, mode="plan")
    assert result.returncode == 0, output(result)
    assert "nothing is pulled" in result.stdout
    assert "is pulled and carries" not in result.stdout
    assert len(calls) == 1 and calls[0].startswith("compose ls ")


def test_the_plan_refuses_a_project_that_does_not_exist(host):
    """`plan` checks the project the way `run` does (#2632)."""
    result, calls = restore(host, mode="plan", FAKE_PROJECT="other")
    assert result.returncode == 1, output(result)
    assert "project stewardship has no Compose file" in output(result)


def test_the_plan_refuses_a_missing_compose_file(host):
    """`plan` checks the Compose file exists, as `run` does (#2632)."""
    result, _ = restore(
        host, mode="plan", FAKE_COMPOSE=str(host["root"] / "config" / "gone.yml")
    )
    assert result.returncode == 1, output(result)
    assert "project stewardship has no Compose file" in output(result)


def test_the_plan_refuses_clearly_when_docker_is_unreachable(host):
    """`plan` needs Docker for its one read-only query; without it the
    refusal says so (and names --compose), not a bare failure (#2632)."""
    result, _ = restore(host, mode="plan", FAKE_LS_FAIL="1")
    assert result.returncode == 1, output(result)
    text = output(result)
    assert "plan needs Docker running" in text and "--compose" in text


def test_the_local_plan_refuses_a_named_project_that_does_not_exist(host):
    """In local mode an explicit --project that does not exist is refused
    too, not silently replaced by the local default (#2632)."""
    local_environment(host)
    result, _ = restore(
        host, "--project", "nope", mode="plan", FAKE_PROJECT="parishkit-local"
    )
    assert result.returncode == 1, output(result)
    assert "project nope has no Compose file" in output(result)


def test_the_local_environment_defaults_to_its_own_project(host):
    """On pk-local the project defaults to parishkit-local (#2632)."""
    local_environment(host)
    result, _ = restore(host, mode="plan")
    assert result.returncode == 0, output(result)
    assert "onto project parishkit-local" in result.stdout
    # An explicit --project still wins.
    result, _ = restore(
        host, "--project", "stewardship", mode="plan", FAKE_PROJECT="stewardship"
    )
    assert "onto project stewardship" in result.stdout


def test_the_local_closing_list_names_the_local_start(host):
    """Only the local environment's list points at stewardship-local.sh."""
    local_environment(host)
    result, _ = restore(host)
    assert result.returncode == 0, output(result)
    assert "tools/stewardship-local.sh start" in result.stdout


def test_the_local_environment_takes_only_a_local_tag(host):
    """A registry digest there is a usage error, and nothing runs."""
    local_environment(host, image=IMAGE)
    result, calls = restore(host)
    assert result.returncode == 2, output(result)
    assert "LOCAL tag" in output(result)
    assert calls == []


def test_a_compose_file_outside_the_root_is_refused(host, tmp_path):
    """The project must be this runtime root's."""
    other = tmp_path / "elsewhere.json"
    other.write_text("{}\n")
    result, calls = restore(host, "--compose", str(other))
    assert result.returncode == 1
    assert "is not inside" in output(result)
    assert calls == []


def test_a_long_digest_list_is_read_whole(host):
    """grep -q on a pipe under pipefail would fail on a long answer."""
    result, _ = restore(host, FAKE_DIGEST_PAD="1")
    assert result.returncode == 0, output(result)


def test_a_file_that_does_not_match_the_manifest_is_refused(host):
    """The decrypted copies must be the set's own."""
    host["dump"].write_bytes(b"another dump\n")
    result, calls = restore(host)
    assert result.returncode == 1
    assert "database digest" in output(result)
    assert not stopped(calls)


@pytest.mark.parametrize("member", [{"etc/passwd": b"x\n"}, {"./": None}])
def test_an_archive_with_other_members_is_refused(host, member):
    """A member a backup never writes refuses before anything moves.

    The archive's own top folder would set the staging folder's owner and
    mode (#3799)."""
    write_tar(host["files"], {**SET_FILES, **member})
    manifest = json.loads(host["manifest"].read_text())
    manifest["files"]["plaintext_sha256"] = sha256(host["files"])
    host["manifest"].write_text(json.dumps(manifest))
    result, calls = restore(host, FAKE_RECORDED=sha256(host["manifest"]))
    assert result.returncode == 1
    assert "never writes" in output(result)
    assert not stopped(calls)


def test_an_old_set_needs_an_image_and_is_checked_with_its_dump(host):
    """A set from before #608 names no image or migrations."""
    manifest = json.loads(host["manifest"].read_text())
    del manifest["image"], manifest["migrations"]
    host["manifest"].write_text(json.dumps(manifest))
    result, calls = restore(host, mode="plan")
    assert result.returncode == 2 and "--image" in result.stderr
    fake = {"FAKE_RECORDED": sha256(host["manifest"])}
    result, calls = restore(host, "--image", IMAGE, **fake)
    assert result.returncode == 0, output(result)
    assert any("--dump /set/database.pgdump" in c for c in calls)


def test_a_running_backup_is_waited_for_with_a_logged_limit(host):
    """A backup that never ends gives up with what, limit and elapsed."""
    result, calls = restore(host, FAKE_BACKUP="abc123", PK_RESTORE_BACKUP_WAIT="1")
    assert result.returncode == 1
    assert "TIMEOUT: waiting for the running backup-worker" in output(result)
    assert "(limit 1s)" in output(result)
    assert not stopped(calls)


@pytest.mark.parametrize(
    "wait", ["0", "86401", "100000", "0900", "+5", "-1", "1.5", "x"]
)
def test_a_backup_wait_out_of_bounds_is_a_usage_error(host, wait):
    """PK_RESTORE_BACKUP_WAIT is whole seconds from 1 to 86400, with no
    sign or leading zero; anything else runs nothing (PS-R-012, proposed,
    #2670)."""
    result, calls = restore(host, PK_RESTORE_BACKUP_WAIT=wait)
    assert result.returncode == 2
    assert (
        "pk-restore: PK_RESTORE_BACKUP_WAIT must be whole seconds from 1 to 86400"
        in result.stderr
    )
    assert calls == []


@pytest.mark.parametrize("wait", ["1", "86400"])
def test_a_backup_wait_within_bounds_is_taken(host, wait):
    """The bounds themselves are accepted."""
    result, _ = restore(host, mode="plan", PK_RESTORE_BACKUP_WAIT=wait)
    assert result.returncode == 0, output(result)


def test_an_expired_load_ends_its_session_and_did_not_commit(host):
    """A killed load is logged, ended in PostgreSQL and its copies deleted."""
    result, calls = restore(host, FAKE_TIMEOUT="--single-transaction")
    assert result.returncode == 1
    text = output(result)
    assert "TIMEOUT: the database load killed after " in text
    assert "(limit 3600s)" in text
    assert "The load did not commit" in text
    assert "run again with --from 6" in text
    assert any("pg_terminate_backend" in c for c in calls)
    assert list(host["store"].iterdir()) == []
    log = next((host["root"] / "logs").glob("restore-*.log")).read_text()
    assert "TIMEOUT: the database load" in log


def test_an_already_loaded_set_resumes_at_seven(host):
    """A full run over the loaded set says to resume at step 7."""
    result, calls = restore(host, FAKE_COMMENT=loaded_marker(host), FAKE_LATER_ROWS="0")
    assert result.returncode == 1
    assert "already loaded set" in output(result)
    assert "run again with --from 7" in output(result)
    assert not stopped(calls)


def test_a_load_that_committed_before_failing_says_resume_at_seven(host):
    """The schema comment, not the exit status, says whether it committed."""
    result, _ = restore(host, FAKE_LOAD_STATUS="1")
    assert result.returncode == 1
    assert "The load committed" in output(result)
    assert "run again with --from 7" in output(result)
    assert list(host["store"].iterdir()) == []
    # The resume it names then finishes.
    result, calls = restore(host, "--from", "7")
    assert result.returncode == 0, output(result)
    assert not any("--single-transaction" in c for c in calls)


def test_a_failed_conversion_never_loads_and_resumes_at_six(host):
    """A dump pg_restore cannot convert never reaches psql; --from 6 works."""
    result, calls = restore(host, FAKE_FAIL="pg_restore --file")
    assert result.returncode == 1
    assert not any("--single-transaction" in c for c in calls)
    assert "The load did not commit" in output(result)
    assert "run again with --from 6" in output(result)
    assert list(host["store"].iterdir()) == []
    result, calls = restore(host, "--from", "6")
    assert result.returncode == 0, output(result)
    assert any("--single-transaction" in c for c in calls)


def test_the_room_is_checked_again_with_the_real_sql(host):
    """A converted SQL larger than estimated stops before the load."""
    result, calls = restore(host, FAKE_FREE_AFTER="1000")
    assert result.returncode == 1
    assert "beside the converted SQL; the load needs" in output(result)
    assert not any("--single-transaction" in c for c in calls)
    assert "The load did not commit" in output(result)
    assert list(host["store"].iterdir()) == []


def test_from_six_needs_the_files_restored(host):
    """Without step 4's files in place, --from 6 refuses."""
    result, calls = restore(host, "--from", "6")
    assert result.returncode == 1
    assert "step 4 did not finish; run again with --from 4" in output(result)
    assert not stopped(calls)


def test_a_failed_clean_up_is_reported_and_does_not_stop_the_restore(host):
    """The two clean-ups are housekeeping, which the site does later too, so
    the restore goes on without them (#3728)."""
    result, calls = restore(host, FAKE_FAIL="stewardship_source_drop_example")
    assert result.returncode == 0, output(result)
    assert "could not expire the set's unfinished backup requests" in output(result)
    assert any("restore-begin" in c for c in calls)


MOVED = ".pre-restore-20261009T000000Z"
EARLIER = ".pre-restore-20260901T000000Z"


def between_the_moves(host):
    """Leave what a run that died between step 4's two moves of config leaves:
    config moved aside, and everything else still in place. Return the
    moved-aside tree."""
    config = host["root"] / "config"
    (config / "kept").write_text("live\n")
    return config.rename(host["root"] / f"config{MOVED}")


@pytest.mark.parametrize("beside", [True, False])
def test_from_four_puts_a_config_left_between_its_two_moves_back(host, beside):
    """A run that died there left no config, which every check reads (#3728).

    --from 4 moves it back under the copy lock and restores as usual. An
    older moved-aside config is left alone, whether or not the credentials
    moved aside with it are still there.
    """
    root = host["root"]
    moved = between_the_moves(host)
    (root / f"config{EARLIER}").mkdir()
    if beside:
        (root / f"credentials{EARLIER}").mkdir()
    result, _ = restore(host, "--from", "4")
    assert result.returncode == 0, output(result)
    assert f"moved {moved} back to {root}/config" in output(result)
    # It is again moved aside, now under this run's stamp, and kept.
    assert not moved.exists()
    kept = set(root.glob("config.pre-restore-*")) - {root / f"config{EARLIER}"}
    assert [(tree / "kept").read_text() for tree in kept] == ["live\n"]
    assert json.loads((root / "config/services/web.yaml").read_text())["set"]
    assert (root / f"config{EARLIER}").is_dir()
    # The lock was asked for before the move, then again in step 1.
    assert flock_calls(host) == ["-E 75 -w 60 9"] * 2


def test_a_refusal_after_config_is_back_says_so_and_can_be_repeated(host):
    """A later check that refuses leaves config in place, so the next run
    needs no repair."""
    moved = between_the_moves(host)
    result, calls = restore(host, "--from", "4", FAKE_FREE="1000")
    assert result.returncode == 1
    assert "nothing changed but" in output(result)
    assert "back in place. Fix the cause, then run again with --from 4" in (
        output(result)
    )
    assert not stopped(calls)
    assert not moved.exists() and (host["root"] / "config" / "kept").exists()
    result, _ = restore(host, "--from", "4")
    assert result.returncode == 0, output(result)
    assert "with config moved aside" not in output(result)


@pytest.mark.parametrize("extra", [(), ("--from", "6"), ("--from", "7")])
def test_any_other_start_without_config_names_from_four(host, extra):
    """Only --from 4 moves config back; the others say to use it."""
    moved = between_the_moves(host)
    result, calls = restore(host, *extra)
    assert result.returncode == 1
    assert "run with --from 4" in output(result)
    assert moved.is_dir() and not (host["root"] / "config").exists()
    assert not stopped(calls)


def test_the_plan_without_config_names_from_four_and_moves_nothing(host):
    """`plan` changes nothing, so it only says what `run --from 4` does."""
    moved = between_the_moves(host)
    result, _ = restore(host, "--from", "4", mode="plan")
    assert result.returncode == 1
    assert "run with --from 4" in output(result)
    assert moved.is_dir() and not (host["root"] / "config").exists()


@pytest.mark.parametrize("wrong", ["another root", "no access"])
def test_the_plan_never_blames_a_restore_for_a_config_it_cannot_see(host, wrong):
    """Without sudo, or with another --runtime-root, config is only out of
    sight; the site is healthy, and `run --from 4` is no way on (#3728)."""
    root = host["root"]
    extra = ()
    if wrong == "another root":
        other = host["tmp"] / "other"
        other.mkdir()
        extra = ("--runtime-root", str(other))
    else:
        if os.getuid() == 0:
            pytest.skip("root can look into every directory")
        root.chmod(0o600)
    try:
        result, _ = restore(host, *extra, mode="plan")
    finally:
        root.chmod(0o700)
    assert "an earlier run may have stopped" not in output(result)


@pytest.mark.parametrize(
    ("state", "why", "command"),
    [
        ("no tree", "there is no config tree at", False),
        ("a link", "there is no config tree at", False),
        ("no web.yaml", "there is no config tree at", False),
        ("another root", "is not this deployment's", False),
        ("credentials moved too", f"credentials{MOVED} was moved aside after", True),
        ("a name of a person's", "by-hand was moved aside by hand", True),
    ],
)
def test_a_missing_config_that_is_not_that_state_moves_nothing(
    host, state, why, command
):
    """Any other state is left to a person, who is told what is in the way
    and, when the tree could be the right one, the command (#3728)."""
    root = host["root"]
    moved = between_the_moves(host)
    web = moved / "services" / "web.yaml"
    if state == "no tree":
        moved.rename(root / "elsewhere")
    elif state == "a link":
        moved.symlink_to(moved.rename(root / "elsewhere"))
    elif state == "another root":
        web.write_text(web.read_text().replace(str(root), "/srv/other"))
    elif state == "no web.yaml":
        web.unlink()
    elif state == "credentials moved too":
        (root / "credentials").rename(root / f"credentials{MOVED}")
    else:
        shutil.copytree(moved, root / "config.pre-restore-by-hand")
    before = sorted(p for p in root.rglob("*") if "logs" not in p.parts)
    result, calls = restore(host, "--from", "4")
    assert result.returncode == 1
    assert "Nothing was moved" in output(result) and why in output(result)
    assert (": mv " in output(result)) is command
    assert not stopped(calls)
    assert sorted(p for p in root.rglob("*") if "logs" not in p.parts) == before


def test_config_is_not_put_back_while_another_run_holds_the_lock(host):
    """The run that is between its two moves right now still holds the copy
    lock, so its tree is never moved from under it."""
    moved = between_the_moves(host)
    result, calls = restore(host, "--from", "4", FAKE_FLOCK_FAIL="75")
    assert result.returncode == 1
    assert "holds the copy lock" in output(result)
    assert moved.is_dir() and not (host["root"] / "config").exists()
    assert not stopped(calls)


def test_a_config_that_came_back_during_the_wait_is_left_alone(host):
    """The run that held the lock may have finished its moves meanwhile, so
    the state is looked at again under the lock."""
    moved = between_the_moves(host)
    config = host["root"] / "config"
    stub(
        host["tmp"] / "bin",
        "flock",
        f'#!/usr/bin/env bash\n[ "$*" = "{ROOT_LOCK}" ] || mkdir "{config}"\n',
    )
    result, calls = restore(host, "--from", "4")
    assert result.returncode == 1
    assert "changed meanwhile" in output(result)
    assert (moved / "kept").exists() and list(config.iterdir()) == []
    assert not stopped(calls)


START = " up --detach --wait postgres valkey"
GONE = "runbook, The database is gone, the server is not"


def with_database_files(host):
    """Give the store what every used one has: PostgreSQL's files."""
    data = host["store"] / "18" / "docker"
    data.mkdir(parents=True, exist_ok=True)
    (data / "PG_VERSION").write_text("18\n")


def test_a_stopped_postgres_is_named_with_its_whole_command(host):
    """After a power cut nothing runs: --from 4 puts config back and then
    says, once, how to start postgres and to run again (#3728)."""
    between_the_moves(host)
    with_database_files(host)
    result, calls = restore(host, "--from", "4", FAKE_RUNNING="valkey")
    assert result.returncode == 1
    compose = host["root"] / "config" / "services" / "compose.json"
    assert f"docker compose -f {compose} -p stewardship{START}" in output(result)
    assert "run again with the same options" in output(result)
    assert "back in place" in output(result)
    # And where to go on when PostgreSQL's files are damaged (#3850).
    assert f"If that start fails too: {GONE}" in output(result)
    assert not stopped(calls)
    result, _ = restore(host, "--from", "4")
    assert result.returncode == 0, output(result)


def test_a_postgres_without_its_credentials_names_the_tree_to_move_back(host):
    """Step 4 moves credentials aside as it does config, and postgres mounts
    a file of it: a server that restarted between those two moves cannot
    start postgres, so the refusal names the newest tree (#3728)."""
    root = host["root"]
    with_database_files(host)
    (root / f"credentials{EARLIER}").mkdir()
    aside = (root / "credentials").rename(root / f"credentials{MOVED}")
    result, calls = restore(host, "--from", "4", FAKE_RUNNING="valkey")
    assert result.returncode == 1
    text = output(result)
    assert f"mv {aside} {root}/credentials" in text
    assert text.index("  mv ") < text.index(START)
    assert not stopped(calls)
    # Done as told, the same command goes on.
    aside.rename(root / "credentials")
    result, _ = restore(host, "--from", "4")
    assert result.returncode == 0, output(result)


@pytest.mark.parametrize("store", ["missing", "empty", "empty data folder"])
@pytest.mark.parametrize("moved", [False, True])
def test_a_lost_database_is_never_started(host, store, moved):
    """A start on a store without a file makes a new, empty database, so the
    refusal gives no command that starts one, also where step 4 moved the
    credentials aside, and names the runbook's part (#3850)."""
    if store == "missing":
        host["store"].rmdir()
    elif store == "empty data folder":
        (host["store"] / "18" / "docker").mkdir(parents=True)
    if moved:
        root = host["root"]
        (root / "credentials").rename(root / f"credentials{MOVED}")
    result, calls = restore(host, FAKE_RUNNING="valkey")
    assert result.returncode == 1
    text = output(result)
    assert "postgres is not running" in text and "holds no file" in text
    assert "Do not start it" in text and GONE in text
    assert START not in text
    assert not stopped(calls) and not any(" up " in c for c in calls)


def test_another_database_names_the_runbooks_part(host):
    """A new, empty database carries no marker (#3850)."""
    result, calls = restore(host, FAKE_MARKER="")
    assert result.returncode == 1
    assert "its provisioning marker differs" in output(result)
    assert GONE in output(result)
    assert not stopped(calls)


def test_a_database_that_does_not_answer_names_the_runbooks_part(host):
    """Damaged files keep postgres restarting; in between it counts as
    running, so the first question to it fails (#3850)."""
    with_database_files(host)
    result, calls = restore(host, FAKE_NO_ANSWER="1")
    assert result.returncode == 1
    assert "cannot read the database" in output(result)
    assert GONE in output(result)
    assert not stopped(calls)


def test_from_seven_needs_the_load_committed(host):
    """While the set's own row is there and unmarked, step 6 has not run."""
    result, calls = restore(host, "--from", "7")
    assert result.returncode == 1
    assert "has not loaded set" in output(result)
    assert "run again with --from 6" in output(result)
    assert not stopped(calls)


def test_from_seven_without_row_or_marker_is_restored_by_hand(host):
    """A database with neither proof is never taken as restored."""
    result, calls = restore(host, "--from", "7", FAKE_RECORDED="")
    assert result.returncode == 1
    assert "restore it by hand" in output(result)
    assert "--from" not in output(result).split("pk-restore:")[-1]
    assert not stopped(calls)


def test_from_seven_skips_the_files_and_the_database(host):
    """A resume after the load does not repeat it or read the old row."""
    result, calls = restore(
        host,
        "--from",
        "7",
        FAKE_COMMENT=loaded_marker(host),
        FAKE_RECORDED="",
        FAKE_LATER_ROWS="0",
    )
    assert result.returncode == 0, output(result)
    joined = "\n".join(calls)
    assert "pg_restore" not in joined and "--single-transaction" not in joined
    assert "restore-begin" in joined
    assert not list(host["root"].glob("config.pre-restore-*"))


@pytest.mark.parametrize(
    "comment",
    [
        f"pk-restore:20261009T020000Z:{'a' * 64}",
        f"pk-restore:{SET}:{'a' * 64}",
    ],
)
def test_from_seven_refuses_another_sets_marker(host, comment):
    """A marker for another set or digest is no proof this set loaded."""
    result, calls = restore(
        host, "--from", "7", FAKE_COMMENT=comment, FAKE_LATER_ROWS="0"
    )
    assert result.returncode == 1
    assert "has not loaded set" in output(result)
    assert not stopped(calls)


@pytest.mark.parametrize(("name", "number"), [("INT", 2), ("TERM", 15), ("HUP", 1)])
def test_a_signal_at_the_typed_uuid_prompt_ends_the_run_at_once(host, name, number):
    """A signal while no step runs, here at the typed-UUID prompt: no $! is
    taken for a step (the run log's tee, a process substitution, would be
    $!, and a wait for it never returned; #2689's review), so the run ends
    at once with 128 plus the signal's number, finish runs, and the work
    directory is gone."""
    work = Path(host["env"]["TMPDIR"])
    read_end, write_end = os.pipe()
    try:
        process = subprocess.Popen(
            ["bash", str(SCRIPT), "run", *arguments(host)],
            stdin=read_end,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=host["env"],
            text=True,
        )
    finally:
        os.close(read_end)
    try:
        log_dir = host["root"] / "logs"
        deadline = time.monotonic() + 30
        while True:
            logs = sorted(log_dir.glob("restore-*.log")) if log_dir.exists() else []
            if logs and "Type the deployment UUID" in logs[0].read_text():
                break
            assert time.monotonic() < deadline, "the run never reached the prompt"
            time.sleep(0.05)
        assert list(work.iterdir()), "the run's work directory is there"
        started = time.monotonic()
        process.send_signal(getattr(signal, "SIG" + name))
        try:
            text, _ = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            # Only the test's own, still unreaped, child is stopped.
            process.kill()
            process.communicate()
            pytest.fail(f"pk-restore (process {process.pid}) hung after SIG{name}")
    finally:
        os.close(write_end)
    assert time.monotonic() - started < 5, "the signal waited"
    assert process.returncode == 128 + number, text[-800:]
    assert f"INTERRUPTED: SIG{name}" in text
    # finish ran: its account of the refusal, and the work directory removed.
    assert "==> Refused before anything stopped" in text
    assert list(work.iterdir()) == []


def test_a_stale_marker_with_later_backups_is_not_a_fresh_load(host):
    """The marker survives into later backups; their rows give it away."""
    fake = {"FAKE_COMMENT": loaded_marker(host), "FAKE_LATER_ROWS": "1"}
    result, calls = restore(host, "--from", "7", FAKE_RECORDED="", **fake)
    assert result.returncode == 1
    assert "restore it by hand" in output(result)
    assert not stopped(calls)
    # A full run does not take it as loaded either.
    result, calls = restore(host, **fake)
    assert result.returncode == 0, output(result)
    assert any("--single-transaction" in c for c in calls)


def test_a_failed_file_restore_removes_its_staging_directory(host):
    """The plaintext staging copy does not outlive a failed step 4."""
    persistent = host["root"] / "run" / "persistent"
    persistent.chmod(0o500)
    try:
        result, _ = restore(host)
    finally:
        persistent.chmod(0o700)
    assert result.returncode == 1
    assert "Removed the unfinished staging directory" in output(result)
    assert "run again with --from 4" in output(result)
    assert not list(host["root"].glob(".restore-staging.*"))


def test_a_staging_directory_that_cannot_be_removed_is_not_reported_removed(host):
    """If the rm of the plaintext staging copy fails (a second signal can
    end it), the log says to remove it by hand, not that it was removed."""
    stub(
        Path(host["env"]["PATH"].split(os.pathsep)[0]),
        "rm",
        "#!/usr/bin/env bash\n"
        'case "$*" in *.restore-staging.*) exit 1;; esac\n'
        'exec /bin/rm "$@"\n',
    )
    persistent = host["root"] / "run" / "persistent"
    persistent.chmod(0o500)
    try:
        result, _ = restore(host)
    finally:
        persistent.chmod(0o700)
    assert result.returncode == 1
    assert "Could not remove" in output(result)
    assert "remove it by hand (it holds a plaintext copy of the set)" in output(result)
    assert "Removed the unfinished staging directory" not in output(result)
    for left in host["root"].glob(".restore-staging.*"):
        shutil.rmtree(left, ignore_errors=True)


STAGING = ".restore-staging."
DUMP = ".restore-dump."


def leave_staging(host, name=f"{STAGING}aB3xY9"):
    """Leave what a run killed in step 4 leaves (#3799); return its path."""
    folder = host["root"] / name
    (folder / "credentials").mkdir(parents=True)
    (folder / "credentials" / "key").write_text("set key\n")
    return folder


def fake_owner_and_device(host, answer):
    """Make ``stat -c '%u %d'``, asked of a leftover alone, print ``answer``."""
    stub(
        host["tmp"] / "bin",
        "stat",
        "#!/usr/bin/env bash\n"
        f'[ "$2" != "%u %d" ] || {{ echo "{answer}"; exit 0; }}\n'
        f'exec {shutil.which("stat")} "$@"\n',
    )


@pytest.mark.parametrize("extra", [(), ("--from", "4")])
def test_a_killed_runs_staging_folder_is_removed_and_named(host, extra):
    """It is an unencrypted copy of the set with its credentials, so the next
    run removes it, under the copy lock and before anything stops (#3799)."""
    left = [leave_staging(host), leave_staging(host, f"{STAGING}000000")]
    result, _ = restore(host, *extra)
    text = output(result)
    assert result.returncode == 0, text
    for folder in left:
        assert not folder.exists()
        assert f"found {folder}: a killed run leaves an unencrypted copy" in text
        removed = text.index(f"removed {folder}, a killed run's")
        assert text.index("holding the off-site copy lock on") < removed
        assert removed < text.index("1. Stopping every online service")
    # Taken for the removal, and again in step 1.
    assert flock_calls(host) == ["-E 75 -w 60 9"] * 2


def test_a_resume_after_the_load_removes_a_staging_folder_too(host):
    """--from 7 makes no staging folder of its own, but removes a leftover."""
    left = leave_staging(host)
    result, _ = restore(
        host, "--from", "7", FAKE_COMMENT=loaded_marker(host), FAKE_LATER_ROWS="0"
    )
    assert result.returncode == 0, output(result)
    assert f"removed {left}, a killed run's" in output(result)
    assert not left.exists()


@pytest.mark.parametrize(
    ("state", "why"),
    [
        ("a link", "it is not a folder"),
        ("a file", "it is not a folder"),
        ("another owner", "it does not belong to the user"),
        ("another filesystem", "it is on another filesystem"),
        ("a longer name", "its name is not one that this script makes"),
        ("a shorter name", "its name is not one that this script makes"),
        ("another sign", "its name is not one that this script makes"),
        ("no dot", "its name is not one that this script makes"),
    ],
)
@pytest.mark.parametrize("kind", [STAGING, DUMP])
def test_what_may_not_be_a_killed_runs_is_left_alone_and_named(host, kind, state, why):
    """The site's own user can put anything in the runtime root, and root
    deletes what passes; so anything else stays, and the run goes on (#3799)."""
    names = {
        "a longer name": f"{kind}aB3xY9z",
        "a shorter name": f"{kind}aB3xY",
        "another sign": f"{kind}aB3-Y9",
        "no dot": f"{kind[:-1]}-aB3xY9",
    }
    left = host["root"] / names.get(state, f"{kind}aB3xY9")
    outside = host["tmp"] / "outside"
    outside.mkdir()
    (outside / "kept").write_text("kept\n")
    if state == "a link":
        left.symlink_to(outside)
    elif state == "a file":
        left.write_text("kept\n")
    else:
        leave_staging(host, left.name)
    if state == "another owner":
        fake_owner_and_device(host, f"{os.getuid() + 1} {left.stat().st_dev}")
    elif state == "another filesystem":
        fake_owner_and_device(host, f"{os.getuid()} {left.stat().st_dev + 1}")
    # Beside it, one that is a killed run's still goes.
    gone = None
    if state in names:
        gone = leave_staging(host, f"{kind}ZZZZZZ")
    result, _ = restore(host)
    text = output(result)
    assert result.returncode == 0, text
    assert f"found {left}: " in text
    assert f"left {left} alone: {why}" in text
    assert f"removed {left}" not in text
    if state == "a link":
        assert left.is_symlink()
    elif state == "a file":
        assert left.read_text() == "kept\n"
    else:
        assert (left / "credentials" / "key").exists()
    assert (outside / "kept").read_text() == "kept\n"
    assert gone is None or not gone.exists()


def test_a_staging_folder_stays_while_another_run_holds_the_lock(host):
    """It may be the one that run is filling right now (#3799)."""
    left = leave_staging(host)
    result, calls = restore(host, FAKE_FLOCK_FAIL="75")
    assert result.returncode == 1
    assert "holds the copy lock" in output(result)
    assert f"found {left}: " in output(result)
    assert "removed " not in output(result)
    assert (left / "credentials" / "key").exists()
    assert not stopped(calls)


def test_a_run_that_ends_early_names_a_staging_folder(host):
    """`plan`, and a run that a check refuses, change nothing but say that it
    is there (#3799)."""
    left = leave_staging(host)
    result, _ = restore(host, mode="plan")
    assert result.returncode == 0, output(result)
    assert f"found {left}: " in output(result)
    result, calls = restore(host, FAKE_MARKER="parishkit-stewardship:other")
    assert result.returncode == 1
    assert f"found {left}: " in output(result)
    assert (left / "credentials" / "key").exists()
    assert not stopped(calls) and flock_calls(host) == []


def test_a_staging_folder_goes_before_the_room_is_measured(host):
    """Else the copy a killed run left could keep every later run out."""
    left = leave_staging(host)
    result, _ = restore(host, FAKE_FREE="1000")
    assert result.returncode == 1
    text = output(result)
    assert text.index(f"removed {left}") < text.index("KiB free")
    assert "nothing changed but the leftover folder removed above." in text
    assert not left.exists()


def test_a_replacement_removes_a_staging_folder_too(new_host):
    """There is nothing to lock before step 3 makes the backups directory, so
    it is named at once and goes there (#3799)."""
    left = leave_staging(new_host)
    result, _ = new(new_host)
    text = output(result)
    assert result.returncode == 0, text
    assert text.index(f"found {left}: ") < text.index("3. Preparing this host")
    assert text.index("3. Preparing this host") < text.index(f"removed {left}, ")
    assert not left.exists()


def test_a_staging_folder_that_cannot_be_removed_is_said_to_stay(host):
    """The restore goes on, and never says that it was removed. The removal
    stays on the root's own filesystem, should one be mounted inside (#3799)."""
    left = leave_staging(host)
    stub(
        host["tmp"] / "bin",
        "rm",
        "#!/usr/bin/env bash\n"
        f'[ "$*" != "-rf --one-file-system -- {left}" ] || exit 1\n'
        'exec /bin/rm "$@"\n',
    )
    result, _ = restore(host)
    assert result.returncode == 0, output(result)
    assert f"could not remove {left}; remove it by hand" in output(result)
    assert f"removed {left}" not in output(result)
    assert (left / "credentials" / "key").exists()


@pytest.mark.parametrize("happens", ["it goes", "it comes"])
def test_the_staging_folders_are_listed_again_under_the_lock(host, happens):
    """While this run waited, the run that held the lock may have removed its
    own, or have been killed and left one (#3799)."""
    left = host["root"] / f"{STAGING}aB3xY9"
    if happens == "it goes":
        leave_staging(host)
        change = f'rm -rf "{left}"'
    else:
        change = f'mkdir "{left}"'
    stub(
        host["tmp"] / "bin",
        "flock",
        f'#!/usr/bin/env bash\n[ "$*" = "{ROOT_LOCK}" ] || {change}\n',
    )
    result, _ = restore(host)
    text = output(result)
    assert result.returncode == 0, text
    assert (f"found {left}: " in text) is (happens == "it goes")
    assert (f"removed {left}, " in text) is (happens == "it comes")
    assert not left.exists()


def test_the_staging_folder_itself_is_never_given_away(host):
    """Only its contents go to the owner: a later run knows its own by the
    folder's owner (#3799)."""
    stub(
        host["tmp"] / "bin",
        "chown",
        '#!/usr/bin/env bash\necho "$*" >>"$FAKE_STATE/chown"\n'
        f'exec {shutil.which("chown")} "$@"\n',
    )
    result, _ = restore(host)
    assert result.returncode == 0, output(result)
    calls = (host["tmp"] / "state" / "chown").read_text().split()
    given = [Path(word) for word in calls if STAGING in word]
    assert {path.name for path in given} == {
        "config",
        "credentials",
        "media",
        ".stewardship-provisioned.json",
    }


@pytest.mark.parametrize(
    ("graces", "limit"),
    [
        ({"web": "30s", "worker": "420s", "postgres": "900s"}, 780),
        ({"web": None}, 370),
        ({"web": "360s", "worker": "7m0s"}, 2160),
    ],
    ids=["the longest", "Docker's own", "not in seconds"],
)
def test_the_stop_limit_follows_the_deployments_grace(host, graces, limit):
    """A limit equal to the services' own grace ended the restore in step 1
    over one slow service (#3799); the message says the limit that did."""
    services = {
        name: {"stop_grace_period": grace} if grace else {}
        for name, grace in graces.items()
    }
    compose = host["root"] / "config" / "services" / "compose.json"
    compose.write_text(json.dumps({"services": services}))
    # The stop runs to its limit: the clock then reads that much later.
    stub(
        host["tmp"] / "bin",
        "timeout",
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == *" stop web "* ]]; then\n'
        '    echo "$2" >"$FAKE_STATE/late"; exit 124; fi\n'
        'while [[ $1 == -* ]]; do shift; done; shift; exec "$@"\n',
    )
    stub(
        host["tmp"] / "bin",
        "date",
        "#!/usr/bin/env bash\n"
        f'now=$({shutil.which("date")} "$@")\n'
        'if [ "$*" = "-u +%s" ] && [ -e "$FAKE_STATE/late" ]; then\n'
        '    now=$((now + $(cat "$FAKE_STATE/late"))); fi\n'
        'echo "$now"\n',
    )
    result, _ = restore(host)
    # An expired limit exits 124, as timeout(1) does.
    assert result.returncode == 124
    text = output(result)
    assert (host["tmp"] / "state" / "late").read_text() == f"{limit}\n"
    assert "TIMEOUT: stopping the online services killed after" in text
    assert f"(limit {limit}s)" in text
    assert "Stopped in step 1" in text


def is_gnu(program):
    """Whether ``program`` calls itself GNU coreutils' (uutils' does not)."""
    version = subprocess.run([program, "--version"], capture_output=True, text=True)
    return "GNU coreutils" in version.stdout


@pytest.fixture(params=["own", "GNU"])
def real_timeout(host, request):
    """Put a real `timeout` in the stand-in's place: the host's own, then GNU's.

    A server runs GNU's where it has it: as `timeout` on Ubuntu 24.04, and as
    `gnutimeout`, in a package its coreutils needs, on Ubuntu 26.04, whose own
    is uutils' (#3563). uutils' ends differently once signalled (#3562); its
    case is kept for a system that has it and no `gnutimeout`. Where the
    host's own is GNU's, both cases run that one. A host's `gnutimeout` leads
    here too (`install_gnu_tools`).
    """
    if request.param == "own":
        real = shutil.which("timeout")
    else:
        both = map(shutil.which, ("timeout", "gnutimeout"))
        real = next((path for path in both if path and is_gnu(path)), None)
    if real is None:
        not_installed("timeout" if request.param == "own" else "GNU timeout")
    # The link keeps the name `timeout`: uutils' programs are one file, which
    # goes by the name it is started with.
    timeout = Path(host["env"]["PATH"].split(":")[0]) / "timeout"
    timeout.unlink()
    timeout.symlink_to(real)


@pytest.mark.usefixtures("real_timeout")
@pytest.mark.parametrize(
    ("name", "number", "hang"),
    [
        ("TERM", 15, "--single-transaction"),
        ("INT", 2, "--single-transaction"),
        ("HUP", 1, "--single-transaction"),
        ("TERM", 15, 'cat >"$1/restore.pgdump"'),
        ("TERM", 15, 'exec env "PK_RESTORE_RUN='),
    ],
)
def test_a_signal_stops_step_six_at_once(host, name, number, hang):
    """A signal during the copy, conversion or load stops it at once.

    The load's session is ended, any conversion in the container stopped by
    its mark, and the copies deleted.

    Runs with a real timeout, so the background job, its timeout and the
    stand-in docker it waits on are all real processes.
    """
    text, state = signalled_in_step_six(host, name, number, FAKE_HANG=hang)
    assert "The load did not commit" in text
    assert list(host["store"].iterdir()) == []
    log = next((host["root"] / "logs").glob("restore-*.log")).read_text()
    calls = (host["tmp"] / "docker.log").read_text()
    assert "INTERRUPTED" in log and "pg_terminate_backend" in calls
    # The conversion inside the container is stopped by its mark.
    assert "pk-restore-*/convert.mark" in calls
    assert "run again with --from 6" in log
    # The hung client was stopped, not left behind.
    assert ended(int((state / "hang.pid").read_text()))


def signalled_in_step_six(host, name, number, **fake):
    """Run pk-restore until a FAKE call hangs in step 6, send it SIGname, and
    return its output and the stand-ins' state directory once it has ended,
    at once and with the signal's status."""
    state = host["tmp"] / "state"
    # The typed confirmation comes from a file: on Python 3.12, communicate()
    # flushes a stdin pipe the test already closed and raises.
    typed = host["tmp"] / "typed"
    typed.write_text(UUID + "\n")
    with typed.open() as typed_in:
        process = subprocess.Popen(
            ["bash", str(SCRIPT), "run", *arguments(host)],
            stdin=typed_in,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**host["env"], **fake},
            text=True,
        )
    try:
        deadline = time.monotonic() + 30
        while not (state / "hang.pid").exists() and process.poll() is None:
            if time.monotonic() > deadline:
                raise subprocess.TimeoutExpired(process.args, 30)
            time.sleep(0.05)
        started = time.monotonic()
        # Nothing is sent to a run that has ended (poll() above reaped it).
        process.send_signal(getattr(signal, "SIG" + name))
        text, _ = process.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        # Only the test's own, still unreaped, child is stopped.
        process.kill()
        text, _ = process.communicate()
        pytest.fail(f"pk-restore hung before or after SIG{name}: {text[-1500:]}")
    assert time.monotonic() - started < 10, "the signal waited for the load"
    assert process.returncode == 128 + number, text[-1500:]
    assert f"INTERRUPTED: SIG{name} in step 6" in text
    return text, state


def ended(pid):
    """Whether process ``pid`` is gone (or only a zombie) within 5 seconds,
    read from /proc: nothing is signalled, not even with signal 0."""
    assert Path("/proc/self/stat").exists(), "this test needs /proc (Linux)"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        except FileNotFoundError:
            return True
        if fields[0] == "Z":
            return True
        time.sleep(0.05)
    return False


@pytest.mark.usefixtures("real_timeout")
def test_a_signal_stops_a_conversion_left_outside_the_tree_by_its_mark(host):
    """A conversion the docker client's tree no longer holds (inside the
    container, in production) is found by the mark in its environment and
    stopped, as is the hung pg_restore (PS-R-011, proposed, #2670)."""
    text, state = signalled_in_step_six(host, "TERM", 15, FAKE_CONVERT_HANG="1")
    assert "The load did not commit" in text
    calls = (host["tmp"] / "docker.log").read_text()
    assert "pk-restore-*/convert.mark" in calls
    assert ended(int((state / "hang.pid").read_text()))
    assert ended(int((state / "left.pid").read_text())), "the marked conversion"


@pytest.mark.parametrize(("name", "number"), [("INT", 2), ("TERM", 15), ("HUP", 1)])
@pytest.mark.parametrize(
    ("hang", "step", "said"),
    [
        # `limited ... docker pull ... >/dev/null`, before anything stopped.
        (
            "pull --quiet ghcr",
            1,
            "==> Refused before anything stopped; nothing changed.",
        ),
        # Step 8's `limited ... >/dev/null 2>"$work/health.err"`.
        (
            "pk-stewardship health",
            8,
            "==> Stopped in step 8 with web and caddy perhaps running and the other "
            "online services stopped. Fix the cause, then run again with --from 7.",
        ),
    ],
    ids=["pull", "health check"],
)
def test_a_signal_during_a_redirected_call_ends_the_run(
    host, name, number, hang, step, said
):
    """bash runs a trap inside the call it interrupted, with that call's
    redirections in place: here a foreground `limited` call whose output
    goes to /dev/null (and, for the health check, whose errors go to a file
    the work directory holds). The signal reaches the script alone, so its
    trap runs once the call has ended. The handlers' lines still reach the
    terminal and the run's log, and the run ends with 128 plus the signal's
    number rather than wait for ever for the log's tee, which the copy of
    the pipe that bash keeps for the call holds open (#2689's review)."""
    work = Path(host["env"]["TMPDIR"])
    state = host["tmp"] / "state"
    typed = host["tmp"] / "typed"
    typed.write_text(UUID + "\n")
    fake = {"FAKE_HANG": hang, "FAKE_HANG_SECONDS": "2"}
    with typed.open() as typed_in:
        process = subprocess.Popen(
            ["bash", str(SCRIPT), "run", *arguments(host)],
            stdin=typed_in,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**host["env"], **fake},
            text=True,
        )
    try:
        deadline = time.monotonic() + 30
        while not (state / "hang.pid").exists():
            assert process.poll() is None, "the run ended before the call"
            assert time.monotonic() < deadline, "the call never started"
            time.sleep(0.05)
        started = time.monotonic()
        process.send_signal(getattr(signal, "SIG" + name))
        text, _ = process.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        # Only the test's own, still unreaped, child is stopped; its tee
        # then ends too.
        process.kill()
        process.communicate()
        pytest.fail(f"pk-restore (process {process.pid}) hung after SIG{name}")
    assert time.monotonic() - started < 12, "the run waited after the call"
    assert process.returncode == 128 + number, text[-1500:]
    log = next((host["root"] / "logs").glob("restore-*.log")).read_text()
    for where in (text, log):
        assert f"INTERRUPTED: SIG{name} in step {step}\n" in where, where[-1500:]
        assert said in where, where[-1500:]
    assert list(work.iterdir()) == []


# Bits of /proc's SigIgn mask: signal N is bit N - 1.
IGNORED_BITS = {"HUP": 1 << 0, "INT": 1 << 1, "PIPE": 1 << 12, "TERM": 1 << 14}
# The step 6 calls run as background jobs (`background`): bash starts those
# with INT (and QUIT) ignored, as it does every asynchronous command without
# job control. The real GNU timeout resets INT for its command; the
# stand-in timeout here does not.
BACKGROUND = ("cat >", "pg_restore --file", "--single-transaction")


def ignored_at_start(host, *patterns):
    """Which of HUP, INT, PIPE and TERM each recorded call (FAKE_SIGIGN)
    started with ignored, for the calls containing any of ``patterns``
    (every call without any): a list of (call, names)."""
    found = []
    for line in (host["tmp"] / "state" / "sigign").read_text().splitlines():
        mask, call = line.split(" ", 1)
        if patterns and not any(p in call for p in patterns):
            continue
        names = {n for n, bit in IGNORED_BITS.items() if int(mask, 16) & bit}
        found.append((call, names))
    return found


def test_a_run_starts_every_call_with_the_default_signals(host):
    """No signal is set to "ignore" for the run's calls (PS-R-003, proposed,
    #2670): its write guard is a no-op SIGPIPE handler, which a program's
    start resets, so every call starts with PIPE, HUP and TERM at their
    defaults, and INT too outside step 6's background jobs."""
    assert Path("/proc/self/status").exists(), "this test needs /proc (Linux)"
    result, _ = restore(host, FAKE_SIGIGN="1")
    assert result.returncode == 0, output(result)
    calls = ignored_at_start(host)
    assert len(calls) > 20
    for call, names in calls:
        if any(p in call for p in BACKGROUND):
            names.discard("INT")
        assert names == set(), call


def test_the_cleanup_after_a_failure_starts_calls_with_the_default_signals(host):
    """finish catches later signals with a no-op handler instead of ignoring
    them, so the cleanup's own calls (ending the load's session, stopping
    the conversion, deleting the copies) start with HUP, INT, TERM and PIPE
    at their defaults (PS-R-003, PS-R-016, proposed, #2670)."""
    assert Path("/proc/self/status").exists(), "this test needs /proc (Linux)"
    result, _ = restore(host, FAKE_SIGIGN="1", FAKE_FAIL="--single-transaction")
    assert result.returncode == 1, output(result)
    assert "The load did not commit" in output(result)
    cleanup = ignored_at_start(
        host, "pg_terminate_backend", "pk-restore-*/convert.mark", "rm -rf"
    )
    assert len(cleanup) >= 3, cleanup
    assert all(names == set() for _, names in cleanup), cleanup


@pytest.mark.parametrize(("name", "number"), [("INT", 2), ("TERM", 15), ("HUP", 1)])
def test_an_interrupt_s_cleanup_starts_calls_with_the_default_signals(
    host, name, number
):
    """interrupted catches later signals with a no-op handler instead of
    ignoring them, so removing the interrupted one-off's container starts
    with HUP, INT, TERM and PIPE at their defaults (PS-R-003, PS-R-016,
    proposed, #2670). The signal reaches the script alone, during the
    one-off's foreground call."""
    assert Path("/proc/self/status").exists(), "this test needs /proc (Linux)"
    state = host["tmp"] / "state"
    typed = host["tmp"] / "typed"
    typed.write_text(UUID + "\n")
    fake = {
        "FAKE_SIGIGN": "1",
        "FAKE_HANG": "admin-recovery restore-begin",
        "FAKE_HANG_SECONDS": "2",
    }
    with typed.open() as typed_in:
        process = subprocess.Popen(
            ["bash", str(SCRIPT), "run", *arguments(host)],
            stdin=typed_in,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**host["env"], **fake},
            text=True,
        )
    try:
        deadline = time.monotonic() + 30
        while not (state / "hang.pid").exists():
            assert process.poll() is None, "the run ended before the one-off"
            assert time.monotonic() < deadline, "the one-off never started"
            time.sleep(0.05)
        process.send_signal(getattr(signal, "SIG" + name))
        text, _ = process.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        # Only the test's own, still unreaped, child is stopped.
        process.kill()
        process.communicate()
        pytest.fail(f"pk-restore (process {process.pid}) hung after SIG{name}")
    assert process.returncode == 128 + number, text[-1500:]
    assert f"INTERRUPTED: SIG{name} in step 7" in text
    assert "removed (SIG" + name + ")" in text
    removed = ignored_at_start(host, "rm --force")
    assert len(removed) == 1 and removed[0][1] == set(), removed


def sh_c_scripts(text):
    """Each `sh -c` in ``text`` outside comment lines: (its quote, its
    script, the text right after the script's closing quote)."""
    code = "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))
    found = []
    for start in [m.end() for m in re.finditer(r"\bsh -c ", code)]:
        quote, end = code[start], start + 1
        assert quote in "'\"", code[start : start + 40]
        while code[end] != quote:
            # Inside double quotes a backslash escapes the next character.
            end += 2 if quote == '"' and code[end] == "\\" else 1
        found.append((quote, code[start + 1 : end], code[end + 1 : end + 20]))
    return found


# updater_hold's script: the words of each call follow it later (#3555).
# The restore's own two locks are closed the same way (#3983).
WITHOUT_LOCKS = [
    ("'", f'exec {closed}; exec "$@"', " sh)\n")
    for closed in ("4<&- 5<&- 6<&-", "8<&- 9<&-")
]


def test_every_sh_c_script_is_fixed_text():
    """No `sh -c` script is built from a value: each is single-quoted, or
    (stop_conversion's) expands only the process-tree block's own two
    functions, and its values follow as positional parameters (PS-R-001,
    proposed, #2670). The two that close locks are held to their
    exact text, since their values do not follow there."""
    scripts = sh_c_scripts(SCRIPT.read_text())
    locks = [s for s in scripts if (*s[:2], s[2][:5]) in WITHOUT_LOCKS]
    assert [(*s[:2], s[2][:5]) for s in locks] == WITHOUT_LOCKS
    scripts = [s for s in scripts if s not in locks]
    assert len(scripts) == 7
    for quote, script, after in scripts:
        assert after.startswith(' sh "$'), (script, after)
        if quote == '"':
            fixed = script.replace("$(declare -f is_pid refused_line)", "", 1)
            assert not re.search(r"(?<!\\)[$`]", fixed), script
    assert [q for q, _, _ in scripts].count('"') == 1


def test_a_store_path_with_shell_characters_reaches_each_call_unchanged(host):
    """Step 6's paths go into the container as arguments, never into a
    script a shell parses: a store path (here the fake container's) with
    spaces, quotes, `;` and `$(...)` is copied, converted, loaded and
    deleted like any other (PS-R-001, proposed, #2670)."""
    odd = host["tmp"] / 'st ore; it\'s "odd" $(printf INJ%sED x) `id` -x'
    odd.mkdir()
    result, calls = restore(host, FAKE_STORE=str(odd))
    assert result.returncode == 0, output(result)
    copied = (host["tmp"] / "state" / "copied").read_bytes()
    assert copied == host["dump"].read_bytes()
    assert list(odd.iterdir()) == []
    assert "INJxED" not in output(result) + "\n".join(calls)


@pytest.mark.parametrize(
    "names", [["HUP"], ["INT"], ["TERM"], ["CHLD"], ["HUP", "INT"]]
)
def test_a_signal_ignored_at_start_is_refused_before_anything_runs(host, names):
    """bash cannot trap a signal that was ignored when it started, so the
    run refuses, saying which, before any check or Docker call (PS-R-003,
    PS-R-016 and the shell scripts section of the process-safety spec,
    proposed, #2670). The test's own child starts with the signals
    ignored; nothing is signalled."""
    log = host["tmp"] / "docker.log"

    def ignore():
        for name in names:
            signal.signal(getattr(signal, "SIG" + name), signal.SIG_IGN)

    result = subprocess.run(
        ["bash", str(SCRIPT), "run", *arguments(host)],
        input=f"{UUID}\n",
        env=host["env"],
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=ignore,
    )
    listed = " ".join("SIG" + n for n in names)
    assert result.returncode == 1, output(result)
    assert (
        f"pk-restore: started with a signal ignored ({listed}; under nohup"
        in output(result)
    )
    assert "==> Refused before anything stopped; nothing changed." in output(result)
    assert not log.exists() or log.read_text() == ""
    assert list(Path(host["env"]["TMPDIR"]).iterdir()) == []


def posix_run(host, preexec=None):
    """Run pk-restore under `bash -o posix`, where `trap -p` prints INT,
    not SIGINT; ``preexec`` runs in the child before bash starts."""
    return subprocess.run(
        ["bash", "-o", "posix", str(SCRIPT), "run", *arguments(host)],
        input=f"{UUID}\n",
        env=host["env"],
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=preexec,
    )


def test_posix_mode_is_not_refused_for_its_trap_names(host):
    """bash -o posix lists traps as INT, not SIGINT; the ignored-signal
    check accepts both, so a normal run is not refused."""
    result = posix_run(host)
    assert result.returncode == 0, output(result)
    assert "started with a signal ignored" not in output(result)


def test_chld_ignored_is_still_refused_in_posix_mode(host):
    """The CHLD check also accepts either name for the trap."""

    def ignore():
        signal.signal(signal.SIGCHLD, signal.SIG_IGN)

    result = posix_run(host, ignore)
    assert result.returncode == 1, output(result)
    assert "started with a signal ignored (SIGCHLD;" in output(result)


def test_pipe_ignored_at_start_is_not_refused(host):
    """PIPE is not checked: ignored, a write to a closed pipe fails instead
    of ending the writer, which stops nothing."""

    def ignore():
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    result = subprocess.run(
        ["bash", str(SCRIPT), "run", *arguments(host)],
        input=f"{UUID}\n",
        env=host["env"],
        capture_output=True,
        text=True,
        timeout=60,
        preexec_fn=ignore,
    )
    assert result.returncode == 0, output(result)


def test_a_host_without_pgrep_is_refused_before_anything_runs(host, tmp_path):
    """An interrupted step's timeout and docker client are found, and
    stopped, only by walking its tree with pgrep (stop_job). So without
    pgrep (procps) the run is refused before it calls docker, as pk-admin
    refuses."""
    directory = tmp_path / "no-pgrep"
    directory.mkdir()
    # The stand-ins first, then a link to every other program on the
    # system's PATH (the first of each name), as on a host without procps.
    stand_ins, *system = host["env"]["PATH"].split(os.pathsep)
    for folder in system:
        for program in sorted(Path(folder).glob("*")) if Path(folder).is_dir() else ():
            link = directory / program.name
            if program.name != "pgrep" and not link.exists() and not link.is_symlink():
                link.symlink_to(program)
    result, calls = restore(host, PATH=f"{stand_ins}{os.pathsep}{directory}")
    assert result.returncode == 1, output(result)
    assert (
        "pk-restore: pgrep is not installed (procps); it stops what this script "
        "starts\n" in output(result)
    )
    assert "==> Refused before anything stopped; nothing changed." in output(result)
    assert calls == []
    assert list(Path(host["env"]["TMPDIR"]).iterdir()) == []


def test_an_image_without_automation_sessions_skips_revoking(host):
    """A release without automation sessions has nothing to end."""
    help_text = (
        "usage: [{validate-deployment,collect-static,retarget-image,"
        "restore-check,restore-begin}]"
    )
    result, calls = restore(host, FAKE_HELP=help_text)
    assert result.returncode == 0, output(result)
    assert not any("revoke-automation-sessions" in c for c in calls)


# --- A replacement host (--replacement) and a drill host (--drill) ---------

HELP_NEW_HOST = HELP.replace("restore-begin}", "restore-begin,database-roles}")


@pytest.fixture
def new_host(host):
    """The same set, restored onto a host with no runtime root yet.

    The drill marker (a test hook) names the stand-in hostname, so --drill
    admits this host; the set's own web.yaml (in files.tar) names the paths
    and the public origin, which resolves to another host's address unless
    FAKE_RESOLVES says otherwise ("" for no address).
    """
    shutil.rmtree(host["root"])
    marker = host["tmp"] / "restore-drill-host"
    marker.write_text("parishkit-restore-drill-host drillbox\n")
    host["env"]["PK_RESTORE_DRILL_MARKER"] = str(marker)
    host["env"]["PK_RESTORE_TEST_HOOKS"] = "1"
    host["env"]["FAKE_HELP"] = HELP_NEW_HOST
    host["marker"] = marker
    return host


def new(host, *extra, mode="run", typed=UUID, **fake):
    """Run pk-restore --replacement with the recorded manifest digest."""
    return restore(
        host,
        "--replacement",
        "--project",
        "stewardship",
        "--manifest-digest",
        sha256(host["manifest"]),
        *extra,
        mode=mode,
        typed=typed,
        **fake,
    )


def changed(host, calls):
    """Whether anything past the checks happened on the new host."""
    lock = host["root"] / "run" / "startup.lock"
    return lock.exists() or any(
        " up " in c or "database-roles" in c or "collect-static" in c for c in calls
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--replacement",), "needs --manifest-digest"),
        (("--drill",), "needs --manifest-digest"),
        (("--manifest-digest", "0" * 64), "only for --replacement"),
        (
            ("--replacement", "--manifest-digest", "not-hex"),
            "needs --manifest-digest",
        ),
    ],
)
def test_replacement_usage_errors_run_nothing(host, extra, message):
    """--replacement needs a digest; the digest is only for --replacement."""
    result, calls = restore(host, "--project", "stewardship", *extra)
    assert result.returncode == 2, output(result)
    assert message in output(result)
    assert calls == []


@pytest.mark.parametrize("mode", ["plan", "run"])
@pytest.mark.parametrize("option", ["--replacement", "--drill"])
def test_a_new_host_must_be_told_the_project(new_host, mode, option):
    """Without --project it refuses before it reads or changes anything (#4254).

    The set's files are gone, so a refusal that names the project proves that
    none of them was looked at first.
    """
    digest = sha256(new_host["manifest"])
    for name in ("manifest", "files"):
        new_host[name].unlink()
    result, calls = restore(new_host, option, "--manifest-digest", digest, mode=mode)
    assert result.returncode == 2, output(result)
    for text in (
        "need --project",
        "parishkit-stewardship if the installer made the site",
        "stewardship if it was set up by hand",
        "the operators' notes",
        "/etc/cron.d",
    ):
        assert text in output(result)
    assert calls == []
    assert not new_host["root"].exists()


def test_the_local_environment_has_no_replacement(host):
    """The laptop environment restores in place only."""
    (host["root"] / ".parishkit-local").write_text("")
    host["yaml"].write_text("profile: local\n")
    tag = "parishkit-stewardship-local:" + "a" * 40 + "-1"
    result, calls = new(host, "--image", tag)
    assert result.returncode == 2, output(result)
    assert "no replacement host" in output(result)
    assert calls == []


@pytest.mark.parametrize("drill", [False, True])
def test_the_replacement_plan_runs_nothing(new_host, drill):
    """`plan` lists steps 3 to 8 and creates nothing, not even the root."""
    extra = ("--drill",) if drill else ()
    result, calls = new(new_host, *extra, mode="plan")
    assert result.returncode == 0, output(result)
    assert calls == []
    assert not new_host["root"].exists()
    for text in ("\n3. ", "\n4. ", "\n5. ", "\n6. ", "\n7. ", "\n8. "):
        assert text in result.stdout
    assert ("web alone" in result.stdout) is drill
    assert ("drill marker" in result.stdout) is drill


def test_a_replacement_prepares_the_host_and_creates_the_roles(new_host):
    """Steps 3, 4, 5, 6, 7 and 8 in order onto a host with nothing yet."""
    root = new_host["root"]
    result, calls = new(new_host)
    assert result.returncode == 0, output(result)

    def first(text):
        return next(i for i, c in enumerate(calls) if text in c)

    order = [
        "ps --all --format",
        "pull --quiet " + IMAGE,
        " validate-deployment --config /run/operator.yaml",
        " restore-check --manifest /set/manifest.json",
        "--entrypoint pg_restore",
        " collect-static --destination ",
        " up --detach --wait postgres valkey",
        f"database-provision database-roles --config {root}/config/services/"
        f"database-provision.yaml --confirm-deployment {UUID}",
        "shobj_description",
        'cat >"$1/restore.pgdump" sh /var/lib/postgresql/pk-restore-',
        "-e PGAPPNAME=pk-restore postgres",
        " retarget-image --config /run/operator.yaml --image " + IMAGE,
        " pull --quiet",
        "admin-recovery restore-begin",
        RECREATE_VALKEY,
        " up --detach --wait web caddy",
        "pk-stewardship health",
    ]
    positions = [first(text) for text in order]
    assert positions == sorted(positions)
    # A new host has nothing to stop and nothing to move aside.
    assert not stopped(calls[: first("--single-transaction")])
    assert not list(root.rglob("*.pre-restore-*"))
    # Step 3's directories and the startup interlock, private to the owner.
    for name in ("backups", "cache", "logs", "reports", "run"):
        assert (root / name).stat().st_mode & 0o777 == 0o700
    for name in ("caddy/config", "caddy/data", "postgresql", "valkey"):
        assert (root / "run" / "persistent" / name).is_dir()
    lock = root / "run" / "startup.lock"
    assert lock.read_text() == "parishkit-stewardship-startup-v1\n"
    assert lock.stat().st_mode & 0o777 == 0o600
    # The set's files are in place, and the static files were collected.
    assert (root / "credentials" / "key").read_text() == "set key\n"
    assert json.loads(new_host["record"].read_text()) == {"image": IMAGE}
    assert [p.name for p in (root / "cache" / "static").iterdir()] == ["app.js"]
    assert (new_host["tmp"] / "state" / "comment").read_text().strip() == (
        loaded_marker(new_host)
    )
    assert list(new_host["store"].iterdir()) == []
    assert len(list((root / "logs").glob("restore-*.log"))) == 1


def test_an_unrecorded_digest_goes_ahead_and_says_so(new_host):
    """Without the printed digest nothing proves the set's origin."""
    result, _ = new(new_host, "--manifest-digest", "unrecorded")
    assert result.returncode == 0, output(result)
    assert "nothing proves where set" in output(result)


@pytest.mark.parametrize(
    ("setup", "fake", "extra", "typed", "message"),
    [
        (
            None,
            {"FAKE_ALL": "stewardship|web|/srv/x/compose.json\\n"},
            (),
            UUID,
            "started it, run again with --from 5",
        ),
        ("store", {}, (), UUID, "made it, run again with --from 5"),
        ("config", {}, (), UUID, "stopped in step 4, run again with --from 4"),
        ("record", {}, (), UUID, "already holds a deployment"),
        (
            None,
            {"FAKE_SET_ID": "00000000-0000-4000-8000-00000000000f"},
            (),
            UUID,
            "runtime row names another",
        ),
        (None, {}, (), "00000000-0000-4000-8000-000000000001", "typed UUID"),
        (None, {"FAKE_CRONTAB": "0 2 * * * rclone copy a b"}, (), UUID, "cron"),
        (None, {"FAKE_HELP": HELP}, (), UUID, "no database-roles"),
        (None, {"FAKE_CHECK": "3"}, (), UUID, "does not match its own image"),
        (None, {"FAKE_FREE": "1000"}, (), UUID, "KiB free"),
        (None, {}, ("--compose", "/elsewhere/compose.json"), UUID, "not inside"),
    ],
)
def test_every_replacement_guard_refuses_before_anything_changes(
    new_host, setup, fake, extra, typed, message
):
    """A failed check exits 1, says why and has prepared nothing."""
    root = new_host["root"]
    if setup == "store":
        new_host["store"].mkdir(parents=True)
        (new_host["store"] / "PG_VERSION").write_text("18\n")
    elif setup == "config":
        (root / "config").mkdir(parents=True)
    elif setup == "record":
        root.mkdir()
        new_host["record"].write_text("{}\n")
    result, calls = new(new_host, *extra, typed=typed, **fake)
    assert result.returncode == 1, output(result)
    assert message in output(result)
    assert "nothing changed" in output(result)
    assert not changed(new_host, calls)


def test_a_wrong_manifest_digest_refuses(new_host):
    """The manifest must be the one the backup printed."""
    result, calls = new(new_host, "--manifest-digest", "0" * 64)
    assert result.returncode == 1, output(result)
    assert "not the manifest the backup recorded" in output(result)
    assert not changed(new_host, calls)


def test_a_path_outside_the_root_is_restored_by_hand(new_host):
    """Every path of the set must be under the runtime root."""
    with tarfile.open(new_host["files"]) as archive:
        document = json.loads(archive.extractfile("config/services/web.yaml").read())
    document["deployment"]["paths"]["media"] = "/srv/media"
    write_tar(
        new_host["files"],
        {**SET_FILES, "config/services/web.yaml": json.dumps(document).encode()},
    )
    manifest = json.loads(new_host["manifest"].read_text())
    manifest["files"]["plaintext_sha256"] = sha256(new_host["files"])
    new_host["manifest"].write_text(json.dumps(manifest))
    result, calls = new(new_host)
    assert result.returncode == 1, output(result)
    assert "outside" in output(result)
    assert not changed(new_host, calls)


def test_a_failed_role_step_resumes_at_five(new_host):
    """A failure in step 5 names --from 5, which then finishes the restore."""
    result, _ = new(new_host, FAKE_FAIL="database-roles")
    assert result.returncode == 1, output(result)
    assert "run again with --from 5" in output(result)
    result, calls = new(new_host, "--from", "5")
    assert result.returncode == 0, output(result)
    # Steps 3 and 4 are not repeated; the static files are collected again.
    assert not any("startup.lock" in c for c in calls)
    assert any(" collect-static " in c for c in calls)
    assert any("database-roles" in c for c in calls)
    assert any("--single-transaction" in c for c in calls)


def test_a_failed_load_on_a_new_host_did_not_commit_and_resumes_at_six(new_host):
    """An empty database answers that the load did not commit."""
    result, _ = new(new_host, FAKE_FAIL="--single-transaction")
    assert result.returncode == 1, output(result)
    assert "did not commit" in output(result)
    assert "run again with --from 6" in output(result)
    result, calls = new(new_host, "--from", "6")
    assert result.returncode == 0, output(result)
    assert not any("database-roles" in c for c in calls)


@pytest.mark.parametrize("start", ["5", "6", "7"])
def test_a_resumed_replacement_starts_postgres_and_goes_on(new_host, start):
    """With postgres down, --from 5 to 7 only says how to start it: the
    runbook's part on a lost database would send its reader, who may be in
    that part's own step 5, back to its moves (#3850)."""
    result, _ = new(new_host, FAKE_FAIL="database-roles")
    assert result.returncode == 1, output(result)
    with_database_files(new_host)
    result, calls = new(new_host, "--from", start, FAKE_RUNNING="valkey")
    assert result.returncode == 1, output(result)
    assert "postgres is not running" in output(result)
    assert START in output(result)
    assert "The database is gone" not in output(result)
    assert not any(" up " in c for c in calls)


def test_from_five_needs_the_files_restored(new_host):
    """--from 5 before step 4 finished refuses."""
    result, calls = new(new_host, "--from", "5")
    assert result.returncode == 1, output(result)
    assert "step 4 did not finish" in output(result)
    assert not changed(new_host, calls)


def test_from_six_refuses_a_database_with_other_data(new_host):
    """A replacement loads only into an empty database."""
    result, _ = new(new_host, FAKE_FAIL="--single-transaction")
    assert result.returncode == 1
    result, calls = new(new_host, "--from", "6", FAKE_RELATIONS="40")
    assert result.returncode == 1, output(result)
    assert "already holds data" in output(result)
    assert not any("--single-transaction" in c for c in calls)


def test_from_seven_on_a_new_host_needs_the_set_loaded(new_host):
    """--from 7 checks the load's own proof."""
    result, _ = new(new_host, FAKE_FAIL="retarget-image")
    assert result.returncode == 1
    assert "run again with --from 7" in output(result)
    result, calls = new(new_host, "--from", "7", FAKE_COMMENT="")
    assert result.returncode == 1, output(result)
    assert "has not loaded" in output(result)
    result, calls = new(new_host, "--from", "7")
    assert result.returncode == 0, output(result)
    assert not any("--single-transaction" in c for c in calls)


def test_a_drill_starts_web_alone_with_no_route_out(new_host):
    """No caddy, no pull, and web is cut off from egress before it starts."""
    result, calls = new(new_host, "--drill")
    assert result.returncode == 0, output(result)

    def first(text):
        return next(i for i, c in enumerate(calls) if text in c)

    order = [
        "admin-recovery restore-begin",
        RECREATE_VALKEY,
        " create web",
        "network disconnect stewardship_application-egress webid",
        "PortBindings",
        "start webid",
        "pk-stewardship health",
        "ps --all --filter",
    ]
    positions = [first(text) for text in order]
    assert positions == sorted(positions)
    assert not any("caddy" in c and (" up " in c or " start " in c) for c in calls)
    assert not any(" up " in c and " web" in c for c in calls)
    assert not any("compose" in c and c.endswith(" pull --quiet") for c in calls)
    assert not any("network disconnect stewardship_backend" in c for c in calls)
    assert "Destroy this host" in result.stdout


def test_a_drill_resolving_elsewhere_runs(new_host):
    """An origin that resolves to another host's address is not this host."""
    result, _ = new(new_host, "--drill", FAKE_RESOLVES="203.0.113.9")
    assert result.returncode == 0, output(result)


@pytest.mark.parametrize(
    ("marker", "fake", "message"),
    [
        (None, {}, "is missing"),
        ("parishkit-restore-drill-host otherbox\n", {}, "does not mark this host"),
        ("parishkit-restore-drill-host\n", {}, "does not mark this host"),
        (
            "parishkit-restore-drill-host stewardship.example.org\n",
            {"FAKE_HOSTNAME": "stewardship.example.org"},
            "the set's public origin",
        ),
        (
            "parishkit-restore-drill-host drillbox\n",
            {"FAKE_RESOLVES": "10.0.0.5"},
            "resolves to this host",
        ),
    ],
)
def test_every_drill_guard_refuses_before_anything_changes(
    new_host, marker, fake, message
):
    """Without the drill marker, or on the origin's own host, nothing runs."""
    if marker is None:
        new_host["marker"].unlink()
    else:
        new_host["marker"].write_text(marker)
    result, calls = new(new_host, "--drill", **fake)
    assert result.returncode == 1, output(result)
    assert message in output(result)
    assert "nothing changed" in output(result)
    assert not changed(new_host, calls)


def test_a_drill_against_a_live_deployment_refuses(host):
    """A host that holds a deployment (Production's shape) is never drilled."""
    marker = host["tmp"] / "restore-drill-host"
    marker.write_text("parishkit-restore-drill-host drillbox\n")
    result, calls = restore(
        host,
        "--drill",
        "--project",
        "stewardship",
        "--manifest-digest",
        sha256(host["manifest"]),
        PK_RESTORE_DRILL_MARKER=str(marker),
        PK_RESTORE_TEST_HOOKS="1",
        FAKE_HELP=HELP_NEW_HOST,
    )
    assert result.returncode == 1, output(result)
    assert "already holds a deployment" in output(result)
    assert not stopped(calls)
    assert not any(" up " in c or "pull" in c for c in calls)


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        ({"FAKE_STUCK": "1"}, "which is not internal"),
        ({"FAKE_PORTS": "1"}, "publishes a port"),
        ({"FAKE_PUBLISH_ALL": "true"}, "publishes a port"),
    ],
)
def test_a_drill_web_with_a_route_out_never_starts(new_host, fake, message):
    """web starts only once it is on internal networks alone."""
    result, calls = new(new_host, "--drill", **fake)
    assert result.returncode == 1, output(result)
    assert message in output(result)
    assert not any(c.startswith("start ") for c in calls)
    # The web it created and refused is removed.
    assert "rm --force webid" in calls


def test_a_drill_with_other_containers_refuses(new_host):
    """Only postgres, valkey and web may exist on a drill host."""
    result, _ = new(new_host, "--drill", FAKE_CREATED="postgres valkey web caddy")
    assert result.returncode == 1, output(result)
    assert "other containers (caddy)" in output(result)


def test_a_drill_needs_the_origin_to_resolve(new_host):
    """An origin that does not resolve cannot be shown not to be this host."""
    result, calls = new(new_host, "--drill", FAKE_RESOLVES="")
    assert result.returncode == 1, output(result)
    assert "does not resolve" in output(result)
    assert not changed(new_host, calls)


def test_the_drill_marker_path_is_fixed_without_the_test_hook(new_host):
    """PK_RESTORE_DRILL_MARKER counts only for the tests' own hook."""
    result, calls = new(new_host, "--drill", PK_RESTORE_TEST_HOOKS="")
    assert result.returncode == 1, output(result)
    assert "/etc/parishkit/restore-drill-host" in output(result)
    assert not changed(new_host, calls)


def test_a_renderer_named_project_under_the_root_is_refused(new_host):
    """A project started without -p (any name) from the root counts too."""
    compose = new_host["root"] / "config" / "services" / "compose.json"
    listing = f"parishkit-stewardship|postgres|{compose}\\n"
    result, calls = new(new_host, FAKE_ALL=listing)
    assert result.returncode == 1, output(result)
    assert "project parishkit-stewardship" in output(result)
    assert not changed(new_host, calls)


def test_an_unlistable_store_is_refused(new_host):
    """A store that cannot be listed is never taken for an empty one."""
    if os.geteuid() == 0:
        pytest.skip("root lists any directory")
    new_host["store"].mkdir(parents=True)
    new_host["store"].chmod(0)
    try:
        result, calls = new(new_host)
    finally:
        new_host["store"].chmod(0o700)
    assert result.returncode == 1, output(result)
    assert "cannot list" in output(result)
    assert not changed(new_host, calls)


@pytest.mark.parametrize(
    ("drill", "service", "admitted"),
    [
        (False, "caddy", True),
        (True, "caddy", False),
        (False, "worker", False),
        (False, "mail-dispatch", False),
    ],
)
def test_a_resume_admits_only_the_restore_containers(
    new_host, drill, service, admitted
):
    """--from 5 refuses a background or (drilling) caddy container."""
    extra = ("--drill",) if drill else ()
    result, _ = new(new_host, *extra, FAKE_FAIL="database-roles")
    assert result.returncode == 1, output(result)
    compose = new_host["root"] / "config" / "services" / "compose.json"
    listing = "".join(
        f"stewardship|{name}|{compose}\\n" for name in ("postgres", "valkey", service)
    )
    result, calls = new(new_host, *extra, "--from", "5", FAKE_ALL=listing)
    assert (result.returncode == 0) is admitted, output(result)
    if not admitted:
        assert "a resume admits only" in output(result)
        assert not any("database-roles" in c for c in calls)


def test_another_project_from_the_root_is_refused_on_resume(new_host):
    """A resume never runs beside a second project from the same root."""
    result, _ = new(new_host, FAKE_FAIL="database-roles")
    assert result.returncode == 1
    compose = new_host["root"] / "config" / "services" / "compose.json"
    result, calls = new(
        new_host,
        "--from",
        "5",
        FAKE_ALL=f"parishkit-stewardship|postgres|{compose}\\n",
    )
    assert result.returncode == 1, output(result)
    assert "also runs from" in output(result)
    assert not any("database-roles" in c for c in calls)


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        ({"FAKE_FAIL": "NetworkSettings.Networks"}, "cannot list web's networks"),
        ({"FAKE_NETWORKS": ""}, "web is on no network"),
    ],
)
def test_a_drill_web_whose_networks_cannot_be_shown_never_starts(
    new_host, fake, message
):
    """A failed or empty network listing refuses; it never passes vacuously."""
    result, calls = new(new_host, "--drill", **fake)
    assert result.returncode == 1, output(result)
    assert message in output(result)
    assert not any(c.startswith("start ") for c in calls)
    assert "rm --force webid" in calls


def test_a_drill_host_with_no_address_is_refused(new_host):
    """An empty hostname -I cannot show this host is not the origin's."""
    result, calls = new(new_host, "--drill", FAKE_ADDRESSES="")
    assert result.returncode == 1, output(result)
    assert "lists no address" in output(result)
    assert not changed(new_host, calls)


# --- Valkey reads the restored ACL file (#2631) ------------------------------


def valkey_calls(calls):
    """The Docker calls that name valkey."""
    return [c for c in calls if "valkey" in c.split()]


@pytest.mark.parametrize("start", [None, "7"], ids=["full run", "from 7"])
def test_a_same_host_run_recreates_valkey_after_the_files(host, start):
    """#2631: step 1 leaves valkey running on the ACL file from before step
    4 replaced it, and valkey reads that file only when it starts. Step 8
    recreates valkey alone, after step 7 and before web starts, and touches
    it nowhere else: no stop, no removal, and postgres is not recreated. A
    resume at step 7 recreates it too."""
    fake = {}
    if start is not None:
        fake = {
            "FAKE_COMMENT": loaded_marker(host),
            "FAKE_RECORDED": "",
            "FAKE_LATER_ROWS": "0",
        }
    extra = () if start is None else ("--from", start)
    result, calls = restore(host, *extra, **fake)
    assert result.returncode == 0, output(result)
    assert [c for c in valkey_calls(calls) if not c.endswith(RECREATE_VALKEY)] == []
    recreate = [i for i, c in enumerate(calls) if c.endswith(RECREATE_VALKEY)]
    assert len(recreate) == 1
    assert calls[recreate[0]].startswith("compose -f ")
    begin = next(i for i, c in enumerate(calls) if " restore-begin " in c)
    web = next(i for i, c in enumerate(calls) if " up --detach --wait web caddy" in c)
    assert begin < recreate[0] < web
    assert not any(" postgres" in c and (" up " in c or " stop " in c) for c in calls)
    assert "8. Recreating valkey so it reads the restored password list" in output(
        result
    )


@pytest.mark.parametrize("drill", [False, True], ids=["replacement", "drill"])
def test_a_new_host_recreates_valkey_before_web(new_host, drill):
    """#2631: step 5 starts valkey after step 4's files, and step 8
    recreates it all the same (a resume may find one an earlier run
    started), before web is created."""
    extra = ("--drill",) if drill else ()
    result, calls = new(new_host, *extra)
    assert result.returncode == 0, output(result)
    start = next(
        i
        for i, c in enumerate(calls)
        if c.endswith(" up --detach --wait postgres valkey")
    )
    recreate = [i for i, c in enumerate(calls) if c.endswith(RECREATE_VALKEY)]
    web = next(
        i
        for i, c in enumerate(calls)
        if " create web" in c or " up --detach --wait web" in c
    )
    assert len(recreate) == 1
    assert start < recreate[0] < web


@pytest.mark.parametrize("replacement", [False, True])
def test_the_plan_names_the_valkey_recreate(host, replacement):
    """#2631: both plans list step 8's recreate of valkey."""
    if replacement:
        result, calls = new(host, mode="plan")
    else:
        result, calls = restore(host, mode="plan")
    assert result.returncode == 0, output(result)
    # The classic plan makes only the read-only project lookup (#2632);
    # the replacement plan makes no Docker call at all.
    if replacement:
        assert calls == []
    else:
        assert len(calls) == 1 and calls[0].startswith("compose ls ")
    assert "8. Recreate valkey" in result.stdout


@pytest.mark.parametrize("fake", ["FAKE_FAIL", "FAKE_TIMEOUT"])
def test_a_failed_valkey_recreate_resumes_at_seven_and_never_starts_web(host, fake):
    """#2631: a recreate that fails or runs past its limit stops in step 8
    and says to run again with --from 7 (safe to repeat), a timeout logs
    what, limit and elapsed, and web is never created or started."""
    result, calls = restore(host, **{fake: "--force-recreate"})
    # A killed command exits 124, as timeout(1) does; a failed one exits 1.
    assert result.returncode == (124 if fake == "FAKE_TIMEOUT" else 1)
    text = output(result)
    assert "Stopped in step 8" in text
    assert "run again with --from 7" in text
    if fake == "FAKE_TIMEOUT":
        assert "TIMEOUT: recreating valkey killed after " in text
        assert "(limit 600s)" in text
        log = next((host["root"] / "logs").glob("restore-*.log")).read_text()
        assert "TIMEOUT: recreating valkey killed after " in log
    if fake == "FAKE_FAIL":
        # The timeout stub kills the call before docker records it.
        assert any(c.endswith(RECREATE_VALKEY) for c in calls)
    assert not any(" web" in c and (" up " in c or " create " in c) for c in calls)


def test_the_guides_name_the_valkey_recreate():
    """#2631: the runbook's step 8 gives the command pk-restore runs, and the
    local-environment guide points at it instead of its own recreate."""
    runbook = (ROOT / "docs/guides/stewardship-backup-runbook.md").read_text()
    restore_for_real = runbook.split("\n## Restore for real\n")[1].split("\n## ")[0]
    step_8 = restore_for_real.split("\n8. ")[1].split("\n9. ")[0]
    command = "docker compose ..." + RECREATE_VALKEY
    assert command in " ".join(step_8.split())
    assert RECREATE_VALKEY.strip() in " ".join(SCRIPT.read_text().split())
    assert "(step 8 recreates `valkey`)" in restore_for_real.split("\n2. ")[0]
    guide = (ROOT / "docs/guides/stewardship-local-environment.md").read_text()
    local = guide.split("\n### Restoring on pk-local\n")[1].split("\n## ")[0]
    assert "--force-recreate" not in local
    assert "stewardship-backup-runbook.md#restore-for-real" in local


# --- PostgreSQL's connection sources (#2111) --------------------------------


def layout(running, rendered):
    """The stand-in's FAKE_* settings for a database network layout change."""
    from .test_upgrade_script import LAYOUT

    return {
        "FAKE_LAYOUT_RUNNING": running,
        "FAKE_RENDER_LAYOUT": rendered,
        **{"FAKE_" + name.upper(): value for name, value in LAYOUT.items()},
    }


@pytest.mark.parametrize("drill", [False, True], ids=["same host", "drill"])
def test_a_set_from_before_the_source_rules_recreates_the_stores_first(request, drill):
    """postgres and valkey move to the rendered networks before any one-off.

    postgres runs on the networks of the set's (older) rendering, from the
    current deployment or from step 5; once retarget-image renders the
    source rules, every container is removed and postgres and valkey start
    again on the rendered networks, before revoke-automation-sessions and
    restore-begin need the admin-recovery network.
    """
    if drill:
        result, calls = new(
            request.getfixturevalue("new_host"), "--drill", **layout("OLD", "NEW")
        )
    else:
        result, calls = restore(request.getfixturevalue("host"), **layout("OLD", "NEW"))
    assert result.returncode == 0, output(result)
    retarget = next(i for i, c in enumerate(calls) if " retarget-image " in c)
    stop = next(i for i, c in enumerate(calls) if c.endswith(" stop postgres valkey"))
    remove = calls.index("rm id-postgres id-valkey")
    start = max(
        i
        for i, c in enumerate(calls)
        if c.endswith(" up --detach --wait postgres valkey")
    )
    recovery = next(i for i, c in enumerate(calls) if " restore-begin " in c)
    assert retarget < stop < remove < start < recovery
    assert "the database layout changes; recreating postgres and valkey" in output(
        result
    )
    assert "network backend differs from the rendered one (ip_range)" in output(result)


@pytest.mark.parametrize(
    "call", [" stop postgres valkey", "stop --time 60 id-", "rm id-"]
)
def test_a_one_off_created_at_the_full_stops_first_look_is_left_to_run(host, call):
    """#3132: it starts after the look that listed it as created. It is never
    stopped; the second look names it, and the run says when to repeat."""
    result, calls = restore(host, FAKE_ONEOFF=call, **layout("OLD", "NEW"))
    assert result.returncode == 1, output(result)
    assert "stop --time 60 id-postgres id-valkey" in calls
    assert [c for c in calls if "id-backup" in c] == [
        "rm id-postgres id-valkey id-backup"
    ]
    assert (
        "One-off containers of stewardship are still running (backup-worker); "
        "postgres and valkey are stopped. Repeat once they finish.\n"
        "pk-restore: recreating postgres and valkey with the rendered networks "
        "and command failed\n"
    ) in output(result)
    assert "Stopped in step 7" in output(result)
    assert "run again with --from 7" in output(result)
    assert not any(c.startswith("network rm ") for c in calls)
    assert not any(" restore-begin " in c for c in calls)


def test_a_finished_one_off_is_removed_but_not_stopped(host):
    """#3132: one that ended long ago goes with the other containers."""
    result, calls = restore(host, FAKE_ONEOFF="exited", **layout("OLD", "NEW"))
    assert result.returncode == 0, output(result)
    stop = calls.index("stop --time 60 id-postgres id-valkey")
    assert stop < calls.index("rm id-postgres id-valkey id-backup")
    assert "One-off containers" not in output(result)


def rendered_postgres_command(*settings):
    """A rendered postgres command with these ``-c`` settings (#2625)."""
    command = ["postgres"]
    for setting in settings:
        command += ["-c", setting]
    return command


LOCKS = "max_locks_per_transaction=512"


def test_a_postgres_with_another_command_is_recreated_after_the_retarget(host):
    """#2625: postgres started before a rendered setting changed runs the old
    command; once retarget-image renders the new one, the full stop
    recreates postgres and valkey with it, before any one-off."""
    rendered = json.loads(layout("NEW", "NEW")["FAKE_COMPOSE_NEW"])
    rendered["services"]["postgres"]["command"] = rendered_postgres_command(LOCKS)
    result, calls = restore(
        host,
        **{
            **layout("NEW", "NEW"),
            "FAKE_COMPOSE_NEW": json.dumps(rendered),
            "FAKE_POSTGRES_CMD": json.dumps(rendered_postgres_command()),
        },
    )
    assert result.returncode == 0, output(result)
    retarget = next(i for i, c in enumerate(calls) if " retarget-image " in c)
    stop = next(i for i, c in enumerate(calls) if c.endswith(" stop postgres valkey"))
    recovery = next(i for i, c in enumerate(calls) if " restore-begin " in c)
    assert retarget < stop < recovery
    assert "postgres runs a command other than the rendered one" in output(result)


def render_locks(host):
    """Make the fixture's Compose file render max_locks_per_transaction."""
    compose = host["root"] / "config" / "services" / "compose.json"
    compose.write_text(
        json.dumps(
            {"services": {"postgres": {"command": rendered_postgres_command(LOCKS)}}}
        )
    )


@pytest.mark.parametrize(("locks", "refused"), [("64", True), ("512", False)])
def test_the_lock_table_is_checked_before_anything_stops(host, locks, refused):
    """#2625: a postgres below the rendered max_locks_per_transaction is
    refused before step 1, with the command that recreates it; the rendered
    value or more passes."""
    render_locks(host)
    result, calls = restore(host, FAKE_LOCKS=locks)
    assert any("SHOW max_locks_per_transaction" in c for c in calls)
    if refused:
        assert result.returncode == 1, output(result)
        assert "max_locks_per_transaction 64, not the rendered 512" in output(result)
        assert "up --detach --wait postgres" in output(result)
        assert "nothing changed" in output(result)
        assert not stopped(calls)
    else:
        assert result.returncode == 0, output(result)


def test_a_fake_clock_is_refused_before_the_lock_check(host):
    """#2625: the lock check's refusal names a `docker compose ... up` with
    no faketime override, so a fake-clock deployment is refused first and
    never reaches it."""
    local_environment(host, clock="fake")
    render_locks(host)
    result, calls = restore(host, FAKE_LOCKS="64")
    assert result.returncode == 1, output(result)
    assert "clock mode is fake" in output(result)
    assert "max_locks_per_transaction" not in output(result)
    assert not any("SHOW max_locks_per_transaction" in c for c in calls)
    assert not stopped(calls)


@pytest.mark.parametrize(("start", "listed"), [(None, True), ("7", False)])
def test_the_plan_lists_the_lock_check_when_it_loads(host, start, listed):
    """#2625: the plan names the lock check before anything stops, for a
    run that reaches step 6's load."""
    extra = () if start is None else ("--from", start)
    result, calls = restore(host, *extra, mode="plan")
    assert result.returncode == 0, output(result)
    # Only the read-only project lookup `run` also makes (#2632).
    assert len(calls) == 1 and calls[0].startswith("compose ls ")
    assert ("max_locks_per_transaction" in result.stdout) is listed


def test_an_unchanged_layout_restores_without_recreating_the_stores(host):
    """A set rendered with the same networks needs no restart of postgres."""
    result, calls = restore(host, **layout("NEW", "NEW"))
    assert result.returncode == 0, output(result)
    assert not any(c.endswith(" stop postgres valkey") for c in calls)
    assert "the database layout changes" not in output(result)


def test_the_database_sources_are_checked_from_web_and_admin_recovery(host):
    """An image with the source check runs it from both services after health."""
    help_text = HELP.replace("restore-begin}", "restore-begin,database-sources}")
    result, calls = restore(host, FAKE_HELP=help_text)
    assert result.returncode == 0, output(result)
    health = next(i for i, c in enumerate(calls) if "pk-stewardship health" in c)
    web = next(
        i
        for i, c in enumerate(calls)
        if " exec -T web " in c and "database-sources" in c
    )
    oneoff = next(
        i for i, c in enumerate(calls) if " admin-recovery database-sources " in c
    )
    assert health < web < oneoff
    assert calls[web].endswith(
        f"database-sources --config {host['root']}/config/services/web.yaml"
    )
    # Without the command (a release before #2111) nothing is checked; the
    # set is loaded already, so the repeat resumes at step 7. Step 7 moved
    # the static tree aside under the run's per-second stamp; clear that so
    # a repeat within the same second does not refuse to reuse the name.
    for aside in (host["root"] / "cache").glob("static.pre-restore-*"):
        shutil.rmtree(aside)
    result, calls = restore(host, "--from", "7")
    assert result.returncode == 0, output(result)
    assert not any("database-sources" in c for c in calls)
    assert "has no database source check" in output(result)


def test_a_source_difference_fails_the_restore_but_leaves_web_up(host):
    """The login and source were printed by the check; the review must wait."""
    help_text = HELP.replace("restore-begin}", "restore-begin,database-sources}")
    result, calls = restore(host, FAKE_HELP=help_text, FAKE_FAIL="database-sources")
    assert result.returncode == 1, output(result)
    assert "or the database sources differ from the rendered ones" in output(result)
    assert "do not release the Restore review" in output(result)
    assert "Stopped in step" not in output(result)
    assert not any(c.startswith(("rm ", "stop ")) for c in calls)


def test_a_cold_start_health_retry_prints_progress_not_error(host):
    """Two failed tries then a pass: progress lines, no ERROR (#2378)."""
    result, calls = restore(host, FAKE_HEALTH_FAILS="2")
    assert result.returncode == 0, output(result)
    assert sum("pk-stewardship health" in c for c in calls) == 3
    assert "ERROR" not in output(result)
    assert "    waiting for web (try 1 of 12)\n" in result.stdout
    assert "    waiting for web (try 2 of 12)\n" in result.stdout
    assert "try 3 of 12" not in output(result)
    assert "web is healthy" in output(result)


def test_web_never_healthy_prints_the_last_tries_diagnostics(host):
    """Twelve failed tries: the captured ERROR is shown, then the refusal."""
    result, calls = restore(host, FAKE_HEALTH_FAILS="12")
    assert result.returncode == 1, output(result)
    assert sum("pk-stewardship health" in c for c in calls) == 12
    assert "waiting for web (try 11 of 12)" in result.stdout
    assert "try 12 of 12" not in output(result)
    # Only the last try's diagnostics, then the refusal.
    error = "ERROR: dependency observation incomplete; retry diagnostics\n"
    refusal = "pk-restore: web did not turn healthy"
    assert result.stdout.count(error) == 1
    assert result.stdout.index(error) < result.stdout.index(refusal)


def test_a_killed_health_try_is_logged_at_once(host):
    """A try killed at its limit prints its TIMEOUT line even when retried."""
    result, _ = restore(host, FAKE_TIMEOUT="pk-stewardship health")
    assert result.returncode == 1, output(result)
    assert result.stdout.count("TIMEOUT: web's health check killed after") == 12


def test_a_stopped_caddy_keeps_its_networks(host):
    """Step 1 stopped caddy; the full stop must not take its networks away."""
    result, calls = restore(host, FAKE_LAYOUT_CADDY="1", **layout("OLD", "NEW"))
    assert result.returncode == 0, output(result)
    assert any(c.endswith(" id-caddy") and "NetworkSettings" in c for c in calls)
    removed = (host["tmp"] / "state" / "networks_removed").read_text().split()
    assert removed == ["net-backend"]


HELP_HBA = HELP.replace("restore-begin}", "restore-begin,database-sources,hba-check}")


def rules(running, rendered):
    """A layout whose retargeted file renders PostgreSQL's source rules."""
    from .test_upgrade_script import _rendered

    fake = layout(running, rendered)
    document = _rendered(rendered == "NEW")
    document["services"]["postgres"]["command"] = ["postgres", "-c", "hba_file=/x"]
    fake[f"FAKE_COMPOSE_{rendered}"] = json.dumps(document)
    return fake


@pytest.mark.parametrize("running", ["NEW", "OLD"], ids=["matching", "recreated"])
def test_the_rendered_rules_are_reloaded_and_checked_before_any_one_off(host, running):
    """Recreated or not, postgres reloads the rules and the check answers t."""
    result, calls = restore(host, FAKE_HELP=HELP_HBA, **rules(running, "NEW"))
    assert result.returncode == 0, output(result)
    retarget = next(i for i, c in enumerate(calls) if " retarget-image " in c)
    render = next(i for i, c in enumerate(calls) if " hba-check --config " in c)
    pending = next(i for i, c in enumerate(calls) if " -v since=infinity" in c)
    reload = next(i for i, c in enumerate(calls) if "pg_reload_conf()" in c)
    checks = [i for i, c in enumerate(calls) if " -v since=2026-10-25" in c]
    begin = next(i for i, c in enumerate(calls) if " restore-begin " in c)
    web = next(
        i
        for i, c in enumerate(calls)
        if " exec -T web " in c and "database-sources" in c
    )
    # Rendered offline and read-only, like the retarget.
    assert "--network none" in calls[render] and "readonly" in calls[render]
    assert retarget < render < pending < reload < checks[0] < begin
    # The source check repeats the hba check, since the probes cannot tell
    # the rendered method from another.
    assert begin < checks[-1] < web
    assert "the rendered source rules are in force" in output(result)
    assert "the hba check answers t" in output(result)
    stopped = any(c.endswith(" stop postgres valkey") for c in calls)
    assert stopped is (running == "OLD")


@pytest.mark.parametrize(
    ("answers", "why"),
    [
        ({"FAKE_HBA_FILE": "hba_file_differs"}, "the mounted pg_hba.conf differs"),
        ({"FAKE_HBA": "hba_file_invalid"}, "pg_hba.conf has errors"),
        ({"FAKE_HBA": "hba_file_not_mounted"}, "PostgreSQL does not use the mounted"),
    ],
)
def test_rules_not_in_force_stop_the_restore_before_any_one_off(host, answers, why):
    """Nothing connects to a database on rules the check did not prove."""
    result, calls = restore(host, FAKE_HELP=HELP_HBA, **rules("NEW", "NEW"), **answers)
    assert result.returncode == 1, output(result)
    assert f"The hba check failed: {why}" in output(result)
    assert "source rules are not in force" in output(result)
    assert not any(" restore-begin " in c for c in calls)


def test_an_image_with_rules_but_no_hba_check_is_refused(host):
    """A rendering with rules needs the image's check to prove them."""
    help_text = HELP.replace("restore-begin}", "restore-begin,database-sources}")
    result, calls = restore(host, FAKE_HELP=help_text, **rules("NEW", "NEW"))
    assert result.returncode == 1, output(result)
    assert "renders source rules but has no hba-check" in output(result)
    assert not any(" restore-begin " in c for c in calls)


def test_a_failed_hba_check_at_the_source_check_fails_with_web_up(host):
    """Rules that stop being the rendered ones after step 7 fail the run."""
    result, calls = restore(
        host, FAKE_HELP=HELP_HBA, FAKE_HBA="t hba_file_differs", **rules("NEW", "NEW")
    )
    assert result.returncode == 1, output(result)
    assert "The hba check failed: the mounted pg_hba.conf differs" in output(result)
    assert "do not release the Restore review" in output(result)
    assert any(" restore-begin " in c for c in calls)
    assert not any(c.startswith(("rm ", "stop ")) for c in calls)


def test_a_rendering_without_rules_reloads_and_checks_nothing(host):
    """A restore with an image from before #2111 has no rules to prove."""
    result, calls = restore(host, FAKE_HELP=HELP_HBA, **layout("NEW", "NEW"))
    assert result.returncode == 0, output(result)
    for fragment in ("hba-check", "pg_reload_conf", " -v since="):
        assert not any(fragment in c for c in calls), fragment


# ---------------------------------------------------------------------------
# The off-site uploader (#235): an image that lists uploader-password-check.
# Step 4 keeps the host's password file for a set without one, step 7 runs
# database-grants --after-restore SET, and step 8 checks the sources from
# the backup-uploader profile too.

HELP_UPLOADER = HELP.replace(
    "restore-begin}",
    "restore-begin,database-sources,database-grants,uploader-password-check}",
)
UPLOADER_FILE = Path("credentials") / "database" / "backup-uploader"


def uploader_set(host, password=None, extra=None):
    """Re-seal the fixture's set with a credentials/database directory.

    With ``password``, the set carries its own uploader password file;
    ``extra`` adds or replaces members (``False`` drops one). The manifest's
    plaintext digest
    follows the new files.tar.
    """
    set_web = json.dumps(
        {
            **json.loads((host["root"] / "config/services/web.yaml").read_text()),
            "set": True,
        }
    ).encode()
    members = {
        **SET_FILES,
        "config/services/web.yaml": set_web,
        "credentials/database": None,
        "credentials/database/web": b"set web password\n",
    }
    if password is not None:
        members[str(UPLOADER_FILE)] = password
    members.update(extra or {})
    write_tar(host["files"], {k: v for k, v in members.items() if v is not False})
    manifest = json.loads(host["manifest"].read_text())
    manifest["files"]["plaintext_sha256"] = sha256(host["files"])
    host["manifest"].write_text(json.dumps(manifest))
    host["env"]["FAKE_RECORDED"] = sha256(host["manifest"])


def host_password(host, value=b"the host's uploader password\n", tree=None):
    """Give the host (or a moved-aside ``tree``) an uploader password file."""
    path = (tree or host["root"] / "credentials") / "database" / "backup-uploader"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)
    path.chmod(0o600)
    return path


def index(calls, text):
    """The first call containing ``text``."""
    return next(i for i, c in enumerate(calls) if text in c)


def test_an_uploader_image_keeps_the_hosts_password_and_runs_the_grants(host):
    """A set from before the login: the host's file, then grants after restore."""
    import stat

    uploader_set(host)
    host_password(host)
    result, calls = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 0, output(result)
    restored = host["root"] / UPLOADER_FILE
    assert restored.read_bytes() == b"the host's uploader password\n"
    assert not restored.is_symlink()
    assert stat.S_IMODE(restored.stat().st_mode) == 0o600
    assert restored.stat().st_uid == os.getuid()
    assert "kept the host's off-site uploader password file from " in result.stdout
    assert "credentials.pre-restore-" in result.stdout
    services = f"{host['root']}/config/services"
    grants = index(calls, "database-provision database-grants")
    assert calls[grants].endswith(
        f"database-grants --config {services}/database-provision.yaml "
        f"--confirm-deployment {UUID} --after-restore {SET}"
    )
    assert index(calls, " retarget-image ") < grants < index(calls, " restore-begin ")
    sources = index(calls, " backup-uploader database-sources ")
    assert calls[sources].endswith(
        f"database-sources --config {services}/backup-uploader.yaml"
    )
    assert index(calls, " admin-recovery database-sources ") < sources
    assert "from web, admin-recovery and backup-uploader" in result.stdout


def test_a_set_with_its_own_uploader_password_keeps_it(host):
    """The set's file is the cluster's; nothing is copied over it."""
    uploader_set(host, password=b"the set's uploader password\n")
    host_password(host)
    result, _ = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 0, output(result)
    assert (host["root"] / UPLOADER_FILE).read_bytes() == (
        b"the set's uploader password\n"
    )
    assert "kept the host's off-site uploader password file" not in result.stdout


def test_a_resumed_run_takes_the_newest_moved_aside_file(host):
    """--from 4 after a failed run: this run's moved-aside tree has none.

    The failed run's tree (the newest other one) holds the host's own file;
    an older restore's tree holds another, which is not taken.
    """
    uploader_set(host)
    older = host["root"] / "credentials.pre-restore-20260901T000000Z"
    newer = host["root"] / "credentials.pre-restore-20261001T000000Z"
    host_password(host, b"an older restore's password\n", tree=older)
    host_password(host, b"the host's own password\n", tree=newer)
    result, _ = restore(host, "--from", "4", FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 0, output(result)
    assert (host["root"] / UPLOADER_FILE).read_bytes() == b"the host's own password\n"
    assert f"from {newer}/database/backup-uploader" in result.stdout


def test_a_linked_uploader_file_is_never_followed(host, tmp_path):
    """A symlink in the moved-aside tree is not a regular file: nothing copied."""
    uploader_set(host)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("not a password\n")
    link = host["root"] / "credentials" / "database" / "backup-uploader"
    link.parent.mkdir(parents=True)
    link.symlink_to(elsewhere)
    result, _ = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 0, output(result)
    assert not (host["root"] / UPLOADER_FILE).exists()
    assert "no moved-aside tree has one" in result.stdout


@pytest.mark.parametrize("kind", ["link", "file"])
def test_a_planted_temporary_name_is_refused_not_written_through(host, tmp_path, kind):
    """A set's backup-uploader.copying link (or file) is never written into.

    Root's cp would otherwise write the host's password through the link,
    and chown and chmod would re-own and re-mode the link's target.

    Each kind runs on a fresh host: a second run on the same host within
    the same UTC second reuses the first run's pre-restore stamp, and
    step 4 then refuses the existing moved-aside config tree before it
    reaches the temporary name (#2344).
    """
    victim = tmp_path / "victim"
    victim.write_bytes(b"untouched\n")
    victim.chmod(0o644)
    planted = victim if kind == "link" else b"a planted file\n"
    uploader_set(host, extra={f"{UPLOADER_FILE}.copying": planted})
    host_password(host)
    result, _ = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 1, output(result)
    assert "backup-uploader.copying already exists" in output(result)
    assert victim.read_bytes() == b"untouched\n"
    assert victim.stat().st_mode & 0o777 == 0o644
    assert not (host["root"] / UPLOADER_FILE).exists()


def test_a_linked_restored_database_directory_is_refused(host, tmp_path):
    """The set's credentials/database is a link: nothing is copied through it."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    members = {"credentials/database": elsewhere, "credentials/database/web": False}
    uploader_set(host, extra=members)
    host_password(host)
    result, _ = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 1, output(result)
    assert "(or it is a symbolic link)" in output(result)
    assert list(elsewhere.iterdir()) == []


def test_a_linked_moved_aside_database_directory_is_refused(host, tmp_path):
    """The moved-aside tree's database/ is a link: its target is never read.

    An older restored tree could hold one; any root-readable file there
    would otherwise become the uploader's password.
    """
    uploader_set(host)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "backup-uploader").write_bytes(b"any root-readable file\n")
    (host["root"] / "credentials" / "database").symlink_to(elsewhere)
    result, _ = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 1, output(result)
    assert "or its database directory is a symbolic link" in output(result)
    assert not (host["root"] / UPLOADER_FILE).exists()


@pytest.mark.parametrize("where", ["rendering", "yaml"])
def test_a_moved_uploader_password_file_refuses_before_anything_stops(host, where):
    """postgres.password_files moving the file: step 4 could not keep it.

    Step 7's database-grants would then refuse with the services down, so
    the move (rendered, or in the deployment YAML) refuses up front.
    """
    uploader_set(host)
    host_password(host)
    moved = str(host["tmp"] / "elsewhere" / "backup-uploader")
    if where == "rendering":
        web = host["root"] / "config/services/web.yaml"
        document = json.loads(web.read_text())
        postgres = document["deployment"].setdefault("postgres", {})
        postgres.setdefault("password_files", {})["backup-uploader"] = moved
        web.write_text(json.dumps(document))
    else:
        host["yaml"].write_text(
            f"deployment:\n  postgres:\n    password_files:\n"
            f"      backup-uploader: {moved}\n"
        )
    result, calls = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 1, output(result)
    assert "postgres.password_files moves the off-site uploader's" in output(result)
    assert not stopped(calls)


def test_the_default_uploader_path_in_the_rendering_is_not_a_move(host):
    """A rendering that names the default path explicitly restores as usual."""
    uploader_set(host)
    host_password(host)
    web = host["root"] / "config/services/web.yaml"
    document = json.loads(web.read_text())
    postgres = document["deployment"].setdefault("postgres", {})
    postgres.setdefault("password_files", {})["backup-uploader"] = str(
        host["root"] / UPLOADER_FILE
    )
    web.write_text(json.dumps(document))
    result, _ = restore(host, FAKE_HELP=HELP_UPLOADER)
    assert result.returncode == 0, output(result)


def test_an_image_without_the_uploader_runs_no_grants_or_uploader_check(host):
    """Every image lists smoke; only uploader-password-check is the marker."""
    uploader_set(host)
    host_password(host)
    help_text = HELP.replace("restore-begin}", "restore-begin,database-sources,smoke}")
    result, calls = restore(host, FAKE_HELP=help_text)
    assert result.returncode == 0, output(result)
    assert not any("database-grants" in c for c in calls)
    assert not any(" backup-uploader " in c for c in calls)
    assert "from web and admin-recovery" in result.stdout


def test_an_uploader_image_without_database_grants_refuses_first(host):
    """The needed list refuses before anything stops."""
    help_text = HELP_UPLOADER.replace("database-grants,", "")
    result, calls = restore(host, FAKE_HELP=help_text)
    assert result.returncode == 1, output(result)
    assert "has no database-grants" in output(result)
    assert not stopped(calls)


def test_a_refused_restore_grant_stops_in_step_seven(host):
    """A mismatched file (or any refusal) stops there; --from 7 resumes."""
    uploader_set(host)
    host_password(host)
    result, calls = restore(host, FAKE_HELP=HELP_UPLOADER, FAKE_FAIL="database-grants")
    assert result.returncode == 1, output(result)
    assert "Stopped in step 7" in output(result)
    assert "run again with --from 7" in output(result)
    assert not any(" restore-begin " in c for c in calls)


@pytest.mark.parametrize("drill", [False, True])
def test_a_new_host_creates_the_login_through_the_restore_grants(new_host, drill):
    """Replacement and drill: step 7's grants, then the uploader's source check."""
    new_host["env"]["FAKE_HELP"] = HELP_NEW_HOST.replace(
        "database-roles}",
        "database-roles,database-sources,database-grants,uploader-password-check}",
    )
    result, calls = new(new_host, *(["--drill"] if drill else []))
    assert result.returncode == 0, output(result)
    grants = index(calls, "database-provision database-grants")
    assert calls[grants].endswith(f"--after-restore {SET}")
    assert index(calls, " retarget-image ") < grants < index(calls, " restore-begin ")
    assert index(calls, "database-roles") < grants
    assert any(" backup-uploader database-sources " in c for c in calls)


# ---------------------------------------------------------------------------
# The off-site uploader's copy lock and cron line (#235, E2).


def flock_calls(host):
    """The flock stand-in's recorded calls, one per line, but the run's own
    lock on the runtime root (#3983), which every run takes first."""
    path = host["tmp"] / "state" / "flock"
    calls = path.read_text().splitlines() if path.exists() else []
    return [call for call in calls if call != ROOT_LOCK]


def assert_lock_waits(calls, limit):
    """The directory lock alone (since the contract release, #235), bounded."""
    assert calls == [f"-E 75 -w {limit} 9"], calls


def test_the_run_holds_the_copy_lock_before_anything_stops(host):
    """The directory lock, at most 60 seconds, before step 1's stop."""
    result, calls = restore(host)
    assert result.returncode == 0, output(result)
    assert_lock_waits(flock_calls(host), 60)
    # Taken in step 1 before its stop: an expired wait stops nothing (below).
    text = output(result)
    assert text.index("1. Stopping every online service") < text.index(
        "holding the off-site copy lock on"
    )
    # The expand release's legacy lock file is neither created nor locked.
    assert not (host["root"] / "backups" / ".offsite-copy.lock").exists()


def test_a_copy_still_running_refuses_before_anything_stops(host):
    """An expired wait is logged with its limit and refuses the run."""
    result, calls = restore(host, FAKE_FLOCK_FAIL="75")
    assert result.returncode == 1
    text = output(result)
    assert "TIMEOUT: waiting for the off-site copy lock on" in text
    assert "(limit 60s)" in text
    assert "or an off-site copy holds the copy lock" in text
    assert "Stopping a running uploader" in text
    assert not stopped(calls)


def test_a_leftover_or_planted_legacy_lock_file_is_ignored(host):
    """Since the contract (#235) the file at the legacy name is never opened.

    A FIFO there could hang an open; it is never touched at all.
    """
    os.mkfifo(host["root"] / "backups" / ".offsite-copy.lock")
    result, calls = restore(host)
    assert result.returncode == 0, output(result)
    assert_lock_waits(flock_calls(host), 60)


def test_a_failed_copy_lock_call_is_not_logged_as_a_timeout(host):
    """Only flock's 75 is an expired wait; another failure says it failed."""
    result, calls = restore(host, FAKE_FLOCK_FAIL="1")
    assert result.returncode == 1
    text = output(result)
    assert "FAILED: flock on the off-site copy lock on" in text
    assert "exited with status 1" in text
    assert "TIMEOUT" not in text
    assert not stopped(calls)


def test_one_off_containers_do_not_inherit_the_copy_lock(host):
    """A client left by a killed run cannot keep the lock (#235, B-L4)."""
    result, calls = restore(host)
    assert result.returncode == 0, output(result)
    assert flock_calls(host) and any(" run --name " in call for call in calls)
    assert not (host["tmp"] / "state" / "held-fds").exists()


# ---------------------------------------------------------------------------
# The dump copy that the checks read (#3983).


def before_608(host):
    """Make the set one from before #608; return the extra options it needs."""
    manifest = json.loads(host["manifest"].read_text())
    del manifest["image"], manifest["migrations"]
    host["manifest"].write_text(json.dumps(manifest))
    host["env"]["FAKE_RECORDED"] = sha256(host["manifest"])
    return ("--image", IMAGE)


def dump_run(request, kind):
    """The host and the options of one kind of run."""
    if kind in ("same host", "old set"):
        host = request.getfixturevalue("host")
        return host, before_608(host) if kind == "old set" else ()
    host = request.getfixturevalue("new_host")
    options = ["--manifest-digest", sha256(host["manifest"])]
    options += ["--project", "stewardship"]
    return host, ("--drill" if kind == "drill" else "--replacement", *options)


COPYING = pytest.mark.parametrize("kind", ["old set", "replacement"])


def dump_copies(host):
    """What is in the runtime root under the dump copy's name."""
    return list(host["root"].glob(".restore-dump*"))


@pytest.mark.parametrize("kind", ["same host", "old set", "replacement", "drill"])
def test_the_checks_dump_copy_is_private_and_goes(request, kind):
    """Only the file goes to the containers' user and into the containers; a
    same-host run of a set that lists its migrations makes no copy."""
    host, options = dump_run(request, kind)
    bin_dir = host["tmp"] / "bin"
    stub(
        bin_dir,
        "docker",
        FAKE_DOCKER.replace(
            'echo "$*" >>"$FAKE_LOG"\n',
            'echo "$*" >>"$FAKE_LOG"\n'
            f'for place in "{host["root"]}"/.restore-dump.*{{,/*}}; do\n'
            '    [ ! -e "$place" ] || stat -c "%a %F" "$place" >>"$FAKE_STATE/modes"\n'
            "done\n",
            1,
        ),
    )
    stub(
        bin_dir,
        "chown",
        '#!/usr/bin/env bash\necho "$PWD: $*" >>"$FAKE_STATE/chown"\n'
        f'exec {shutil.which("chown")} "$@"\n',
    )
    result, calls = restore(host, *options)
    assert result.returncode == 0, output(result)
    assert dump_copies(host) == []
    assert list((host["tmp"] / "work").iterdir()) == []
    readers = [
        call
        for call in calls
        if " restore-check " in call or " --entrypoint pg_restore " in call
    ]
    given = (host["tmp"] / "state" / "chown").read_text().splitlines()
    given = [line for line in given if ".restore-dump" in line]
    if kind == "same host":
        assert len(readers) == 1 and "database.pgdump" not in readers[0]
        assert given == [] and not (host["tmp"] / "state" / "modes").exists()
        return
    assert len(readers) == (1 if kind == "old set" else 2)
    folder = re.escape(str(host["root"])) + r"/\.restore-dump\.[A-Za-z0-9]{6}"
    for call in readers:
        mount = (
            rf"source={folder}/database\.pgdump,target=/set/database\.pgdump,readonly"
        )
        assert re.search(mount, call), call
        assert not re.search(rf"source={folder},", call), call
    # Inside the folder, by relative name, and never the folder itself.
    assert len(given) == 1
    assert re.fullmatch(rf"{folder}: -h \d+:\d+ database\.pgdump", given[0])
    modes = set((host["tmp"] / "state" / "modes").read_text().splitlines())
    assert modes == {"700 directory", "600 regular file"}


def start_and_hang(host, *options, seconds):
    """Start a run, with the real flock from here on, and return its process
    once its restore-check, which reads the dump copy, hangs for ``seconds``."""
    real = shutil.which("flock")
    if real is None:
        not_installed("flock")
    stub(host["tmp"] / "bin", "flock", f'#!/usr/bin/env bash\nexec {real} "$@"\n')
    typed = host["tmp"] / "typed"
    typed.write_text(UUID + "\n")
    with typed.open() as typed_in:
        process = subprocess.Popen(
            ["bash", str(SCRIPT), "run", *arguments(host, *options)],
            stdin=typed_in,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={
                **host["env"],
                "FAKE_HANG": " restore-check --manifest",
                "FAKE_HANG_SECONDS": str(seconds),
            },
        )
    deadline = time.monotonic() + 30
    while not (host["tmp"] / "state" / "hang.pid").exists():
        if process.poll() is not None or time.monotonic() > deadline:
            # Only the test's own child; kill() does nothing once it ended.
            process.kill()
            process.wait(timeout=10)
            pytest.fail("the run never reached its restore-check")
        time.sleep(0.05)
    return process


@COPYING
def test_a_run_killed_with_its_dump_copy_is_cleaned_up_by_the_next(request, kind):
    """SIGKILL between the copy and its removal: `plan` names what is left,
    and the next run names and removes it, once the call that the killed run
    was waiting for has ended; until then it says so and leaves the copy."""
    host, options = dump_run(request, kind)
    process = start_and_hang(host, *options, seconds=8)
    process.kill()
    assert process.wait(timeout=10) == -signal.SIGKILL
    (left,) = dump_copies(host)
    assert (left / "database.pgdump").read_bytes() == host["dump"].read_bytes()
    result, _ = restore(host, *options, mode="plan")
    assert f"found {left}: a killed run leaves an unencrypted copy" in output(result)
    result, calls = restore(host, *options)
    assert result.returncode == 1 and calls == [], output(result)
    assert "or what a killed one started is still ending" in output(result)
    assert f"found {left}: " in output(result) and left.exists()
    deadline = time.monotonic() + 40
    while subprocess.run(["flock", "-n", str(host["root"]), "true"]).returncode:
        assert time.monotonic() < deadline, "the killed run's lock was never let go"
        time.sleep(0.1)
    result, _ = restore(host, *options)
    text = output(result)
    assert result.returncode == 0, text
    removed = text.index(f"removed {left}, a killed run's unencrypted copy")
    assert text.index(f"found {left}: ") < removed < text.index("restore-check: {")
    assert dump_copies(host) == []


@COPYING
def test_a_second_run_at_once_says_so_and_changes_nothing(request, kind):
    """It leaves the copy that the first one reads, which then goes on."""
    host, options = dump_run(request, kind)
    process = start_and_hang(host, *options, seconds=8)
    try:
        (copy,) = dump_copies(host)
        result, calls = restore(host, *options)
        assert process.poll() is None, "the first run ended too soon to tell"
        text = output(result)
        assert result.returncode == 1 and calls == [], text
        assert f"another pk-restore works on {host['root']}, or waits" in text
        assert f"Find it with: sudo fuser -v {host['root']}\n" in text
        assert "up to 11 minutes in the checks, about an hour in step 6" in text
        assert "Refused before anything stopped; nothing changed." in text
        assert "TIMEOUT" not in text and (copy / "database.pgdump").exists()
        assert process.wait(timeout=40) == 0
    finally:
        process.kill()
        process.wait(timeout=10)
    assert dump_copies(host) == []


def test_a_lock_that_fails_otherwise_is_not_called_another_run(host):
    """Only flock's 75 means that it is held."""
    result, calls = restore(host, FAKE_ROOT_LOCK="1")
    assert result.returncode == 1 and calls == []
    assert "exited with status 1" in output(result)
    assert "another pk-restore" not in output(result)


@COPYING
@pytest.mark.parametrize("end", ["a refusal", "a signal"])
def test_every_end_that_can_be_caught_removes_the_dump_copy(request, kind, end):
    """At once, as before; a signal waits for the call that it came in."""
    host, options = dump_run(request, kind)
    if end == "a refusal":
        result, calls = restore(host, *options, FAKE_CHECK="1")
        assert result.returncode == 1
        assert "restore-check refused (exit 1)" in output(result)
        assert any(".restore-dump." in call for call in calls)
    else:
        process = start_and_hang(host, *options, seconds=2)
        assert dump_copies(host)
        process.terminate()
        assert process.wait(timeout=30) == 128 + signal.SIGTERM
    assert dump_copies(host) == []


@COPYING
def test_a_dump_copy_that_cannot_be_removed_is_said_to_stay(request, kind):
    """The log says to remove it by hand; the next run would too."""
    host, options = dump_run(request, kind)
    stub(
        host["tmp"] / "bin",
        "rm",
        '#!/usr/bin/env bash\ncase "$*" in *.restore-dump.*) exit 1;; esac\n'
        'exec /bin/rm "$@"\n',
    )
    result, calls = restore(host, *options)
    assert result.returncode == 1 and not stopped(calls)
    (left,) = dump_copies(host)
    assert f"Could not remove {left}; remove it by hand" in output(result)


@COPYING
def test_the_dump_copy_needs_room_in_the_runtime_root(request, kind):
    """Refused before it is made, but after what killed runs left has gone,
    which could be what fills the root."""
    host, options = dump_run(request, kind)
    left = [leave_staging(host, f"{DUMP}aB3xY9")]
    if kind == "old set":
        left.append(leave_staging(host))
    result, calls = restore(host, *options, FAKE_FREE="1000")
    text = output(result)
    assert result.returncode == 1 and not stopped(calls)
    assert "/ has 1000 KiB free; the copy of the dump" in text
    for folder in left:
        assert text.index(f"removed {folder}, ") < text.index("KiB free")
    assert dump_copies(host) == []
    assert not any(" restore-check " in call for call in calls)


def test_a_resume_needs_room_for_the_dump_copy_alone(host):
    """With the services down, no margin that the rest does not need."""
    options = (*before_608(host), "--from", "7")
    loaded = {"FAKE_COMMENT": loaded_marker(host), "FAKE_LATER_ROWS": "0"}
    result, _ = restore(host, *options, FAKE_FREE="0", **loaded)
    assert result.returncode == 1
    assert "the copy of the dump that the checks read needs 1 KiB" in output(result)
    result, calls = restore(host, *options, FAKE_FREE="1", **loaded)
    assert result.returncode == 0, output(result)
    assert any(".restore-dump." in call for call in calls)


@COPYING
def test_the_dump_is_never_written_through_a_swapped_folder(request, kind):
    """The site's own user can put a link in the new folder's place: here to
    /tmp, which is root's and which anyone can write in."""
    host, options = dump_run(request, kind)
    if Path("/tmp").stat().st_uid == os.getuid():
        pytest.fail("/tmp must be another user's for this test")
    planted = Path("/tmp/database.pgdump")
    assert not planted.exists()
    stub(
        host["tmp"] / "bin",
        "mktemp",
        f'#!/usr/bin/env bash\nmade=$({shutil.which("mktemp")} "$@") || exit\n'
        'case $made in *.restore-dump.*) rmdir "$made"; ln -s /tmp "$made" ;; esac\n'
        'echo "$made"\n',
    )
    result, calls = restore(host, *options)
    try:
        assert not planted.exists()
    finally:
        planted.unlink(missing_ok=True)
    assert result.returncode == 1 and not stopped(calls)
    assert "cannot copy the dump into" in output(result)
    assert dump_copies(host) == [] and Path("/tmp").is_dir()


def test_a_new_hosts_question_comes_after_the_dump_copy_is_gone(new_host):
    """A person may take any time to answer, and the copy must not wait."""
    options = ("--replacement", "--project", "stewardship")
    options += ("--manifest-digest", sha256(new_host["manifest"]))
    process = subprocess.Popen(
        ["bash", str(SCRIPT), "run", *arguments(new_host, *options)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=new_host["env"],
    )
    try:
        deadline = time.monotonic() + 30
        logs = new_host["root"] / "logs"
        while not any(
            "Type the deployment UUID" in log.read_text()
            for log in logs.glob("restore-*.log")
        ):
            assert process.poll() is None, "the run ended before its question"
            assert time.monotonic() < deadline, "the question never came"
            time.sleep(0.05)
        assert ".restore-dump." in (new_host["tmp"] / "docker.log").read_text()
        assert dump_copies(new_host) == []
        process.terminate()
        assert process.wait(timeout=20) == 128 + signal.SIGTERM
    finally:
        process.kill()
        process.wait(timeout=10)
        process.stdin.close()


def test_the_plan_names_the_dump_copys_room(request):
    """Only where the checks make one; and that one run works at a time."""
    host = request.getfixturevalue("host")
    said = f"for a copy of the dump in {host['root']}"
    for copies in (False, True):
        options = before_608(host) if copies else ()
        result, _ = restore(host, *options, mode="plan")
        assert (said in result.stdout) is copies
        assert "no other\n  pk-restore works on" in result.stdout
    result, _ = new(request.getfixturevalue("new_host"), "--image", IMAGE, mode="plan")
    assert said in result.stdout


def test_a_missing_log_dir_or_parent_makes_nothing_on_a_new_host(new_host):
    """A mistyped path is refused before the runtime root is made."""
    result, _ = new(new_host, "--log-dir", str(new_host["tmp"] / "none"))
    assert result.returncode == 1 and "(--log-dir)" in output(result)
    assert not new_host["root"].exists()
    mistyped = new_host["tmp"] / "mistyped" / "root"
    result, _ = new(new_host, "--runtime-root", str(mistyped))
    assert result.returncode == 1 and f"cannot create {mistyped}" in output(result)
    assert not mistyped.parent.exists()


@pytest.mark.parametrize("fake", [{}, {"FAKE_CHECK": "1"}], ids=["runs", "refused"])
def test_a_new_hosts_root_is_made_for_the_lock_with_the_log_elsewhere(new_host, fake):
    """With --log-dir outside the root, nothing else had made it by then."""
    logs = new_host["tmp"] / "logs"
    logs.mkdir()
    result, _ = new(new_host, "--log-dir", str(logs), **fake)
    text = output(result)
    assert result.returncode == len(fake), text
    assert new_host["root"].stat().st_mode & 0o777 == 0o700
    said = f"nothing changed but the empty directories made first: {new_host['root']}."
    assert (said in text) is bool(fake)


def test_no_docker_client_has_the_runs_locks(host):
    """Nor one of the shared blocks' calls: a client that a killed run left
    behind would keep the next one out."""
    docker = FAKE_DOCKER.replace(
        'echo "$*" >>"$FAKE_LOG"\n',
        'echo "$*" >>"$FAKE_LOG"\n'
        "for fd in /dev/fd/*; do\n"
        f'    if [ "$fd" -ef "{host["root"]}" ] ||'
        f' [ "$fd" -ef "{host["root"]}/backups" ]; then\n'
        '        echo "$fd $*" >>"$FAKE_STATE/held"\n'
        "    fi\n"
        "done\n",
        1,
    )
    stub(host["tmp"] / "bin", "docker", docker)
    result, calls = restore(
        host, *before_608(host), FAKE_HELP=HELP_HBA, **rules("OLD", "NEW")
    )
    assert result.returncode == 0, output(result)
    for shared in ("rm id-", " hba-check --config ", "pg_reload_conf()"):
        assert any(shared in call for call in calls)
    assert not (host["tmp"] / "state" / "held").exists()


UPLOADER_LINES = {
    "compose": (
        "*/5 * * * * root docker compose -f /opt/parishkit/config/services/"
        "compose.json -p stewardship run --rm -T backup-uploader"
    ),
    "wrapper": "*/5 * * * * root stewardship-backup-uploader",
    "path": "*/5 * * * * root /usr/local/sbin/stewardship-backup-uploader",
}


@pytest.mark.parametrize("form", sorted(UPLOADER_LINES))
@pytest.mark.parametrize("where", ["crontab", "system", "cron.d"])
def test_the_uploaders_cron_line_refuses_before_anything_stops(host, where, form):
    """Its line names backup-uploader, which the job filter matches (#235).

    As the runbook gives it, or run by a wrapper, by name or by path.
    """
    line = UPLOADER_LINES[form]
    fake = {}
    if where == "crontab":
        fake["FAKE_CRONTAB"] = line
    elif where == "system":
        (host["tmp"] / "crontab").write_text(line + "\n")
    else:
        (host["tmp"] / "cron.d" / "stewardship").write_text(line + "\n")
    result, calls = restore(host, **fake)
    assert result.returncode == 1
    assert "disable the backup and off-host copy cron jobs" in output(result)
    assert line in output(result)
    assert not stopped(calls)
    assert flock_calls(host) == []


# The list of the answers a restore loses (#4246): a line per Family, as the
# query answers it. The DUIDs and times must reach the file and nothing else.
ONE = "7001 2026-10-11 03:00:00 UTC"
TWO = ONE + "\n7002 2026-10-11 04:30:00 UTC"
ASKED = " -v backup_began="


def lists(host):
    """The lists of lost answers on the host."""
    return sorted((host["tmp"] / "lists").iterdir())


def everything_said(host, result):
    """The run's output and every log, none of which may hold a list's lines."""
    logs = (host["root"] / "logs").glob("restore-*.log")
    said = output(result) + "".join(log.read_text() for log in logs)
    assert "7001" not in said and "03:00:00" not in said
    return said


def test_a_restore_saves_the_list_of_the_answers_it_loses(host):
    """Its loss is said before the question; the list, made again once the
    site is stopped, is root's alone, outside the runtime root, and named at
    the end. The run asks nothing more than the UUID (one line on a pipe)."""
    result, calls = restore(host, FAKE_ANSWERS=ONE, FAKE_ANSWERS_STOPPED=TWO)
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    before = " ".join(said[: said.index("Type the deployment UUID")].split())
    assert "Nothing has changed yet: to stop, press Enter without the UUID." in before
    assert "going on with the update loses no answer" in before
    (saved,) = lists(host)
    assert re.fullmatch(rf"answers-after-{SET}-\d{{8}}T\d{{6}}Z-\w+\.txt", saved.name)
    assert saved.read_text() == TWO + "\n"
    assert saved.stat().st_mode & 0o777 == 0o600
    # Before the question, then after the stop, and before anything is replaced.
    warning = "THE RESTORE LOSES ANSWERS. Families that submitted since this backup"
    assert said.index(f"{warning} began: 1\n") < said.index("Type the deployment UUID")
    asked = [i for i, c in enumerate(calls) if ASKED in c]
    stop = next(i for i, c in enumerate(calls) if " stop web " in c)
    assert len(asked) == 2 and asked[0] < stop < asked[1]
    assert said.index(f"{saved} (Families on it: 2)") < said.index(" Restored set ")
    assert said.index("4. Restoring the files") > said.index("saved the list of")
    end = result.stdout[result.stdout.index("Next, by hand") :]
    assert f"    {saved} (Families on it: 2)\n" in end and "Delete it" in end


def test_the_lists_query_is_the_guides_and_takes_the_set_as_a_value(host):
    """The two queries are one text, and the set's name reaches psql as a
    variable. What is sent, and how, is what the operational restore test
    runs through the real psql (``check_answers_list``)."""
    from .runtime_backup_restore import ANSWERS_OPTIONS, answers_statements

    result, calls = restore(host)
    assert result.returncode == 0, output(result)
    sql = (host["tmp"] / "state" / "answers.sql").read_text()
    guide = (ROOT / "docs/guides/stewardship-answers-after-backup.md").read_text()
    _, query, _ = re.findall(r'(?s) -c "([^"]+)"', guide)
    expected = query.replace("'$SET'", ":'backup_began'")
    assert " ".join(expected.split()) + ";" in " ".join(sql.split())
    assert "BEGIN TRANSACTION READ ONLY;" in sql and SET not in sql
    assert "SET statement_timeout = '50s';" in sql
    assert sql == answers_statements()
    asked = [c for c in calls if ASKED in c]
    words = " ".join((*ANSWERS_OPTIONS, f"backup_began={SET}"))
    assert len(asked) == 2
    assert all(c.endswith(f" {words}") and " timeout 60 psql " in c for c in asked)


def test_a_restore_that_loses_no_answer_says_so_and_leaves_no_file(host):
    """None since the backup, as on a site in Testing, whose answers the query
    leaves out."""
    result, _ = restore(host)
    assert result.returncode == 0, output(result)
    said = output(result)
    assert "answers given in Testing do not count" in said
    assert "the restore loses no Family's answer" in said
    assert said.count("answers given in Testing do not count") == 2
    assert "LOSES ANSWERS" not in said and "Give the office" not in said
    assert "COULD NOT LIST" not in said and "may be on no" not in said
    assert lists(host) == []


def test_an_answer_that_comes_in_during_the_checks_is_listed(host):
    """None before the question, one until the stop: the file is made then."""
    result, _ = restore(host, FAKE_ANSWERS_STOPPED=ONE)
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    (saved,) = lists(host)
    assert saved.read_text() == ONE + "\n"
    assert "no Family has submitted since this backup began" in said
    end = result.stdout[result.stdout.index("Next, by hand") :]
    assert f"{saved} (Families on it: 1)" in end


def test_an_empty_second_answer_never_hides_the_first_list(host):
    """The list made before the question stays, and the run says so."""
    result, _ = restore(host, FAKE_ANSWERS=ONE, FAKE_ANSWERS_STOPPED="")
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    (saved,) = lists(host)
    assert f"kept the list made before the question: {saved}" in said
    assert "loses no Family's answer" not in said


def flushes(host):
    """What was flushed to disk, but for step 4's files."""
    log = host["tmp"] / "state" / "sync"
    lines = log.read_text().splitlines() if log.exists() else []
    return [line.rsplit(" ", 1)[0] for line in lines if not line.startswith("-f ")]


def test_the_list_is_on_disk_before_anything_is_replaced(host):
    """The file and its folder, each time it is made: a power cut after the
    load's commit must not lose it."""
    result, _ = restore(host, FAKE_ANSWERS=ONE)
    assert result.returncode == 0, output(result)
    (saved,) = lists(host)
    assert flushes(host) == [f"{saved} {saved.parent}"] * 2
    last = (host["tmp"] / "state" / "sync").read_text().splitlines()[-1]
    assert last.startswith("-f "), "step 4's flush comes after the list's"


@pytest.mark.parametrize("how", ["fails", "hangs"])
def test_a_flush_that_fails_is_said_and_stops_nothing(host, how):
    """The list counts as made, and step 4's own flush still works."""
    fake = {"FAKE_ANSWERS": ONE}
    if how == "hangs":
        fake["FAKE_TIMEOUT"] = f"sync {host['tmp']}"
    else:
        stub(
            host["tmp"] / "bin",
            "sync",
            '#!/usr/bin/env bash\n[ "$1" = -f ] || exit 1\n',
        )
    result, _ = restore(host, **fake)
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    (saved,) = lists(host)
    assert f"could not flush {saved} to disk" in said
    assert ("TIMEOUT: flushing the list to disk killed" in said) is (how == "hangs")
    assert (
        f"saved the list of the Families whose answers the restore loses: {saved}"
        in (said)
    )


@pytest.mark.parametrize(
    ("fake", "why"),
    [
        (
            # As psql prints an error that has a position.
            {"FAKE_ANSWERS_ERROR": "ERROR:  invalid page in block 7\nLINE 1: x\n  ^"},
            "    ERROR:  invalid page in block 7\n",
        ),
        ({"FAKE_FAIL": ASKED.strip()}, "failed without a reason (is the disk full?)"),
        (
            {"FAKE_ANSWERS_ERROR": "canceling statement due to statement timeout"},
            "TIMEOUT: the database ended the query after ",
        ),
        ({"FAKE_TIMEOUT": ASKED.strip()}, "TIMEOUT: listing the lost answers killed"),
        ({"FAKE_ANSWERS": ONE, "FAKE_ANSWERS_CUT": "1"}, "answer broke off"),
        (
            {"FAKE_ANSWERS": ONE, "PK_RESTORE_LIST_DIR": "/no/such"},
            "cannot make a file",
        ),
        ({"FAKE_ANSWERS": ONE, "full": "1"}, "No space left on device"),
    ],
    ids=["damaged", "no reason", "slow", "hanging", "cut", "no folder", "full disk"],
)
def test_a_list_that_cannot_be_made_is_said_before_the_question(host, fake, why):
    """Said with the reason while stopping costs nothing; the restore then
    goes on, tries once more after the stop, leaves no part of a list, and ends
    with what the office can still do."""
    fake = dict(fake)
    if fake.pop("full", None):
        stub(
            host["tmp"] / "bin",
            "mktemp",
            "#!/usr/bin/env bash\n"
            '[[ $* == *answers-after* ]] || exec /usr/bin/mktemp "$@"\n'
            'ln -s /dev/full "${*: -1}" && echo "${*: -1}"\n',
        )
    result, calls = restore(host, **fake)
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    assert result.stdout.count("WARNING: no list can be made") == 1
    assert said.index(why) < said.index("Type the deployment UUID")
    assert "do not type the UUID" in said
    # The stand-in for an expired limit answers before Docker is called.
    assert len([c for c in calls if ASKED in c]) == (0 if "FAKE_TIMEOUT" in fake else 2)
    assert result.stdout.count("WARNING: tried again, and still no list") == 1
    end = result.stdout[result.stdout.index("Next, by hand") :]
    assert "COULD NOT LIST THE FAMILIES" in end
    assert "office must ask all Families who answered since the backup" in end
    assert "Give the office the list" not in end
    guide = (ROOT / "docs/guides/stewardship-answers-after-backup.md").read_text()
    assert "**If the database can't be asked any more,**" in guide
    assert lists(host) == []


def test_a_list_that_failed_at_first_is_made_after_the_stop(host):
    """The cause may have passed once the site is quiet."""
    result, _ = restore(
        host,
        FAKE_ANSWERS=ONE,
        FAKE_ANSWERS_ERROR="ERROR:  too busy",
        FAKE_ANSWERS_WHEN="up",
    )
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    (saved,) = lists(host)
    assert saved.read_text() == ONE + "\n"
    assert "WARNING: no list can be made" in said and "saved the list of" in said
    assert "COULD NOT LIST" not in said


@pytest.mark.parametrize("fails", ["the count", "the reason"])
def test_no_failure_around_the_list_ends_the_run(host, fails):
    """A grep that fails, as with a full /tmp, costs at most the list."""
    counts = fails == "the count"
    match = '[ "$*" = "-c " ]' if counts else "[[ $* == *answers.err* ]]"
    stub(
        host["tmp"] / "bin",
        "grep",
        f'#!/usr/bin/env bash\n! {match} || exit 2\nexec {shutil.which("grep")} "$@"\n',
    )
    fake = {} if counts else {"FAKE_ANSWERS_ERROR": "ERROR:  invalid page"}
    result, _ = restore(host, FAKE_ANSWERS=ONE, **fake)
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    assert "unbound variable" not in said
    assert ("COULD NOT LIST THE FAMILIES" in said) is not counts
    assert len(lists(host)) == counts


def test_the_lists_code_needs_no_temporary_file_to_speak():
    """A here-document or here-string that can't be written (a full /tmp)
    would end the run under `set -e`; the query's own is in a condition."""
    text = SCRIPT.read_text()
    code = text[text.index("\nsave_list() {") : text.index("\nconfirm_typed() {")]
    assert re.findall(r"<<+\S*", code) == ['<<<"$answers_sql");']
    assert not re.search(r"^ *save_list", code.split("\n}\n", 1)[1], re.M)


def test_a_list_that_cannot_be_completed_after_the_stop_stays_as_it_was(host):
    """What came in between is said to be missing; the restore goes on."""
    result, _ = restore(
        host,
        FAKE_ANSWERS=ONE,
        FAKE_ANSWERS_ERROR="FATAL:  the database system is in recovery mode",
        FAKE_ANSWERS_WHEN="stopped",
    )
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    (saved,) = lists(host)
    assert saved.read_text() == ONE + "\n"
    assert "could not look for lost answers again" in said
    assert "in recovery mode" in said and "may be on no list" in said
    end = result.stdout[result.stdout.index("Next, by hand") :]
    assert f"{saved} (Families on it: 1)" in end
    assert re.search(
        r"submitted from \d\d:\d\d:\d\d UTC until the site was stopped", end
    )


def next_second():
    """Let the clock reach a new second: a run names what it moves aside by the
    second it began, and refuses a name that is there."""
    time.sleep(1.1)


def cut_off(host, where):
    """Run a restore that loses an answer and stops at ``where``; the list."""
    fake = {
        "step 1": {"FAKE_FAIL": " stop web "},
        "step 4": {},
        "step 6": {"FAKE_FAIL": "--single-transaction"},
        "after the load": {"FAKE_LOAD_STATUS": "1"},
        "step 7": {"FAKE_FAIL": "restore-begin --config"},
        "step 8": {"FAKE_FAIL": RECREATE_VALKEY},
    }[where]
    persistent = host["root"] / "run" / "persistent"
    if where == "step 4":
        persistent.chmod(0o500)
    try:
        result, _ = restore(host, FAKE_ANSWERS=ONE, **fake)
    finally:
        persistent.chmod(0o700)
    assert result.returncode != 0, output(result)
    (saved,) = lists(host)
    # The failure's own account names it too.
    assert f"{saved} (Families on it: 1)" in output(result).split("==> Stopped in")[1]
    next_second()
    return saved


@pytest.mark.parametrize(
    ("where", "start", "loaded"),
    [
        ("step 1", (), False),
        ("step 4", ("--from", "4"), False),
        ("step 6", ("--from", "6"), False),
        ("after the load", ("--from", "7"), True),
        ("step 7", ("--from", "7"), True),
        ("step 8", ("--from", "7"), True),
    ],
)
def test_a_repeated_run_keeps_the_first_list_and_names_it_again(
    host, where, start, loaded
):
    """Wherever the first run stopped, its list outlives the next one, whose
    database may be the set's already: that one is not asked."""
    first = cut_off(host, where)
    result, calls = restore(host, *start, FAKE_ANSWERS=ONE)
    assert result.returncode == 0, output(result)
    said = everything_said(host, result)
    assert first.read_text() == ONE + "\n"
    named = f"{first} (Families on it: 1)"
    assert said.index("already listed") < said.index("Type the deployment UUID")
    assert named in result.stdout[result.stdout.index("Next, by hand") :]
    assert any(ASKED in c for c in calls) is not loaded
    assert len(lists(host)) == (1 if loaded else 2)
    before = " ".join(said[: said.index("Type the deployment UUID")].split())
    assert ("no new list can be made any more, by hand neither" in before) is loaded
    assert "no list of lost answers for this set" not in said


def test_a_resume_after_the_load_without_a_list_says_so(host):
    """Else its reader would make one by hand from the restored database,
    which knows of no lost answer."""
    result, _ = restore(host, FAKE_FAIL="restore-begin --config")
    assert result.returncode != 0 and lists(host) == []
    next_second()
    result, calls = restore(host, "--from", "7")
    assert result.returncode == 0, output(result)
    assert not any(ASKED in c for c in calls)
    text = result.stdout
    before = " ".join(text[: text.index("Type the deployment UUID")].split())
    assert (
        f"no list of lost answers for this set is in {host['tmp'] / 'lists'}" in before
    )
    assert "no new list can be made any more, by hand neither" in before
    end = text[text.index("Next, by hand") :]
    assert "No list of lost answers is in" in end
    assert "log of the run that loaded the set" in end


@pytest.mark.parametrize(
    ("typed", "fake"),
    [("", {}), (UUID, {"FAKE_FREE": "1000"})],
    ids=["not typed", "a later check"],
)
def test_a_refused_run_deletes_only_its_own_list(host, typed, fake):
    """Nothing is lost then. A list made by hand, or by an earlier run, stays
    and is named."""
    by_hand = host["tmp"] / "lists" / f"answers-after-{SET}-101112.txt"
    by_hand.write_text(ONE + "\n")
    result, calls = restore(host, typed=typed, FAKE_ANSWERS=TWO, **fake)
    assert result.returncode == 1, output(result)
    assert "LOSES ANSWERS" in output(result)
    assert not stopped(calls)
    assert lists(host) == [by_hand] and by_hand.read_text() == ONE + "\n"
    assert str(by_hand) in everything_said(host, result)


@pytest.mark.parametrize(
    ("extra", "fake"),
    [
        ((), {"FAKE_RECORDED": ""}),
        ((), {"FAKE_MARKER": "parishkit-stewardship:other"}),
        ((), {"FAKE_RUNNING": "valkey web"}),
        ((), {"FAKE_NO_ANSWER": "1"}),
        (("--from", "6"), {"loaded": "1"}),
    ],
    ids=["other set", "other site", "stopped", "damaged", "loaded"],
)
def test_no_list_is_made_from_a_database_it_would_not_be_true_of(host, extra, fake):
    """Such a run refuses before the question, never starts PostgreSQL, and
    claims nothing about lost answers."""
    if "loaded" in fake:
        fake = {"FAKE_COMMENT": loaded_marker(host), "FAKE_LATER_ROWS": "0"}
    result, calls = restore(host, *extra, FAKE_ANSWERS=ONE, **fake)
    assert result.returncode == 1, output(result)
    assert not any(ASKED in c or " up " in c for c in calls)
    assert "since this backup began" not in output(result)
    assert "Type the deployment UUID" not in output(result)
    assert lists(host) == []


@pytest.mark.parametrize("drill", [False, True], ids=["replacement", "drill"])
def test_a_new_host_makes_no_list(new_host, drill):
    """It has no database to ask. A replacement says where the list could
    still be made; a drill, which loses no answer, says nothing. A list that
    a failed same-host restore left on this very server is named."""
    left = new_host["tmp"] / "lists" / f"answers-after-{SET}-101112.txt"
    left.write_text(ONE + "\n")
    extra = ("--drill",) if drill else ()
    fake = {"FAKE_NETWORKS": "stewardship_backend"} if drill else {}
    result, calls = new(new_host, *extra, FAKE_ANSWERS=ONE, **fake)
    assert result.returncode == 0, output(result)
    assert not any(ASKED in c for c in calls)
    assert ("If the old server's database still answers" in result.stdout) is not drill
    assert ("Give the office the list" in result.stdout) is not drill
    assert lists(new_host) == [left]


@pytest.mark.parametrize(("start", "listed"), [((), True), (("--from", "7"), False)])
def test_the_plan_names_the_list_when_it_would_make_one(host, start, listed):
    """From step 7 on, the database is the set's already."""
    result, _ = restore(host, *start, mode="plan")
    assert result.returncode == 0, output(result)
    assert ("whose answers the restore loses" in result.stdout) is listed


def test_a_commented_uploader_line_does_not_refuse(host):
    """The shared collection drops comments, as before."""
    (host["tmp"] / "crontab").write_text(
        "# */5 * * * * root run --rm -T backup-uploader\n"
    )
    result, _ = restore(host)
    assert result.returncode == 0, output(result)


def test_a_replacement_takes_the_copy_lock_once_step_3_made_the_directory(new_host):
    """A new host has no backups directory until step 3 creates it."""
    result, _ = new(new_host)
    assert result.returncode == 0, output(result)
    assert_lock_waits(flock_calls(new_host), 60)
    text = output(result)
    assert text.index("3. Preparing this host") < text.index(
        "holding the off-site copy lock"
    )
