"""The recovery tools on a server with the updater (#3550; HT-R-033).

The scripted rollback and upgrade (`tools/stewardship-upgrade-host.sh`) and the
restore (`tools/stewardship-ops/pk-restore`) share one block of shell that
meets the updater, and so do the image clean-up
(`tools/stewardship-prune-images.sh`) and the development deploy
(`tools/stewardship-dev-deploy.sh`; #3556). The block's own tests run it
alone, with the real `flock` and `jq`; the others run each script whole, with
its neighbours' stand-ins. Each runs a copy that names a directory of the
test's for the updater's files.

`test_upgrade_script.py`, `test_pk_restore.py`, `test_prune_images_script.py`
and `test_dev_deploy_guard.py` hold the scripts, unchanged, to what they do
without the updater's state; the updater's own run of the host half is in
`test_upgrade_host_progress.py`.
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

import fcntl
import shutil
import signal
import subprocess
import time

import pytest

from . import test_dev_deploy_guard as dev_deploy
from . import test_pk_restore as pk_restore
from . import test_prune_images_script as prune
from . import test_upgrade_script as host_half
from . import updater_state
from .test_upgrade_script import CURRENT, HOST, flock_calls, run_host, run_local

# The scripts run for real, kill paths included (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

LOCKS = ("server.lock", "stewardship-install.intent", "stewardship-install.lock")
NEXT = "sudo parishkit-stewardship-update --record-running"
BUSY = "recovery tool, image clean-up or development deploy is running, or"
UNFINISHED = (
    f'change to "{updater_state.TARGET}" (at "change") did not finish and is not marked'
)
BESIDE = {"STEWARDSHIP_BESIDE_UPDATER": "1"}
# The restore's own fixture, a deployment with a set to restore.
deployed = pk_restore.host


def state_dir(tmp_path):
    """The updater's state directory of this test."""
    return tmp_path / "updater-state"


def updater(tmp_path, failed=None):
    """Give the server the updater's state: its ``state.json`` and, unless
    ``failed`` is None, the record of a change so marked."""
    (tmp_path / "run").mkdir(exist_ok=True)
    directory = state_dir(tmp_path)
    directory.mkdir(mode=0o700)
    files = {"state.json": updater_state.STATE}
    if failed is not None:
        files["changing"] = {**updater_state.CHANGING, "failed": failed}
    for name, fields in files.items():
        (directory / name).write_text(updater_state.whole(fields))
        (directory / name).chmod(0o600)
    return directory


def contents(directory):
    """Every file of the updater's, whole (not the status directory, which the
    host half makes on every server, #3553)."""
    files = [path for path in directory.iterdir() if path.name != "status"]
    return {path.name: path.read_bytes() for path in files}


def redirected(tmp_path, text):
    """A script's ``text`` with the updater's directory and locks moved into
    the test's own, each named in the script exactly once."""
    (tmp_path / "run").mkdir(exist_ok=True)
    moves = {"/var/lib/parishkit-stewardship": str(state_dir(tmp_path))}
    moves |= {f"/run/parishkit-{n}": f"{tmp_path}/run/parishkit-{n}" for n in LOCKS}
    for old, new in moves.items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def locks_made(tmp_path):
    """The names of the lock files in the test's /run."""
    return sorted(path.name for path in (tmp_path / "run").iterdir())


def locks_free(tmp_path):
    """Whether each of the three locks could be taken now."""
    free = []
    for name in LOCKS:
        with (tmp_path / "run" / f"parishkit-{name}").open("rb") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                free.append(False)
            else:
                free.append(True)
    return free


# ---------------------------------------------------------------------------
# The shared block alone, with the real flock and jq.

TAKE = (
    "updater_wait=1\n"
    "if ! updater_here; then echo none; exit 0; fi\n"
    "updater_hold || exit 1\n"
    'echo "held: $updater_next"\n'
    "read -r _ || :\n"
)


def need_programs():
    """Skip without the real jq and flock, which the block needs."""
    if shutil.which("jq") is None or shutil.which("flock") is None:
        # As run_host: only a run off CI (the image has no jq) may skip.
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("the CI runner lacks jq or flock; the block cannot run")
        pytest.skip("the block needs jq and flock")


def command(tmp_path, then=TAKE):
    """The command that runs the shared block, then ``then``."""
    need_programs()
    script = tmp_path / "block.sh"
    text = redirected(tmp_path, updater_state.block(HOST))
    script.write_text(f"set -euo pipefail\n{text}{then}")
    return [shutil.which("bash"), str(script)]


def block(tmp_path, **options):
    """Run the shared block to its end; return the finished process."""
    options |= {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True}
    return subprocess.run(command(tmp_path), timeout=30, **options)


def refusal(tmp_path):
    """What the block says as it refuses."""
    result = block(tmp_path)
    assert result.returncode == 1 and result.stdout == ""
    return result.stderr


@pytest.mark.parametrize("directory", ["absent", "empty", "status"])
def test_without_the_updaters_state_the_block_does_nothing(tmp_path, directory):
    """No message, no lock file and no program: PATH holds none. The directory
    alone, or the status directory in it, is not state."""
    if directory != "absent":
        state_dir(tmp_path).mkdir()
    if directory == "status":
        (state_dir(tmp_path) / "status").mkdir()
        (state_dir(tmp_path) / "status" / "update-status.json").write_text("{}\n")
    result = block(tmp_path, env={"PATH": "/nonexistent"})
    assert (result.returncode, result.stdout, result.stderr) == (0, "none\n", "")
    assert locks_made(tmp_path) == []


def test_the_block_holds_each_lock_until_the_shell_ends(tmp_path):
    """All three, exclusively, 0600, while the shell lives and no longer."""
    updater(tmp_path)
    pipes = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
    with subprocess.Popen(command(tmp_path), text=True, **pipes) as process:
        said = process.stdout.readline()
        assert said.startswith("held: ") and NEXT in said
        paths = [tmp_path / "run" / f"parishkit-{name}" for name in LOCKS]
        for path in paths:
            assert path.stat().st_mode & 0o777 == 0o600
            with path.open("rb") as file, pytest.raises(BlockingIOError):
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        _, errors = process.communicate("\n", timeout=30)
    assert (process.returncode, errors) == (0, "")
    for path in paths:
        with path.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


# A call as the scripts start one, which waits half a minute at most for a line
# from the pipe named by $CALL, then says that it ended. The shell kills that
# call's `timeout`, its own job, and says how it ended; each of its steps waits
# as long for a line of input, and without one the shell ends (`set -e`).
KILL_TIMEOUT = (
    "updater_hold || exit 1\n"
    'timeout 60 "${without_locks[@]}" '
    "bash -c 'echo started; read -r -t 30 _ <\"$CALL\"; echo ended' &\n"
    "read -r -t 30 _\n"
    'kill -s KILL "$!"\n'
    'wait "$!" || echo "$?"\n'
    "read -r -t 30 _\n"
)


def test_a_call_whose_timeout_is_killed_has_no_lock(tmp_path):
    """The script still holds them, and its call has failed. They go when it
    ends, though the call may go on: known and accepted, as with the updater's
    own holder. Whether it does is up to the `timeout`: GNU's from 9.10 on and
    uutils' have the kernel end it."""
    updater(tmp_path)
    call = tmp_path / "call"
    os.mkfifo(call)
    # Open at both ends, so that neither the call nor a write to it waits.
    line = os.open(call, os.O_RDWR)
    pipes = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
    env = {**os.environ, "CALL": str(call)}
    with subprocess.Popen(
        command(tmp_path, KILL_TIMEOUT), text=True, env=env, **pipes
    ) as process:
        for said in ("started\n", "137\n"):
            assert process.stdout.readline() == said
            assert locks_free(tmp_path) == [False] * 3
            process.stdin.write("\n")
            process.stdin.flush()
        assert process.wait(timeout=30) == 0
        assert locks_free(tmp_path) == [True] * 3
        # The call may still wait for its line; this reads until it is gone.
        os.write(line, b"\n")
        assert process.stdout.read() in ("", "ended\n")
    os.close(line)


@pytest.mark.parametrize("name", LOCKS)
def test_a_lock_another_run_holds_refuses_after_a_short_wait(tmp_path, name):
    """The refusal names the lock and how to find who holds it."""
    updater(tmp_path)
    path = tmp_path / "run" / f"parishkit-{name}"
    path.touch(mode=0o600)
    with path.open("rb") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        said = refusal(tmp_path)
    assert f"TIMEOUT: waiting for the updater's lock {path} gave up" in said
    assert f"sudo fuser -v {path}" in said
    assert block(tmp_path).returncode == 0


NOT_LOCKS = {
    "link": lambda path: path.symlink_to("elsewhere"),
    "directory": lambda path: path.mkdir(),
    "open to others": lambda path: (path.touch(), path.chmod(0o666)),
}


@pytest.mark.parametrize("plant", NOT_LOCKS)
def test_a_lock_file_that_is_not_one_refuses(tmp_path, plant):
    """Its state is unknown, which is never taken for free (R-LCK-7)."""
    updater(tmp_path)
    path = tmp_path / "run" / f"parishkit-{LOCKS[1]}"
    NOT_LOCKS[plant](path)
    said = refusal(tmp_path)
    assert f"The updater's lock {path} could not be taken" in said
    assert "Never remove a lock file" in said


def test_an_unfinished_hand_off_stopped_nothing_and_does_not_refuse(tmp_path):
    """HT-R-051: it is no unfinished change."""
    (updater(tmp_path) / "handoff").write_text("{}\n")
    result = block(tmp_path)
    assert result.returncode == 0, result.stderr


def moved(path):
    """Move a file out of the updater's directory; return where it is."""
    return path.rename(path.parent.parent / "kept")


def replaced(path, old, new):
    """Change the one ``old`` in a file to ``new``."""
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))


DAMAGE = {
    "missing": ("state.json", moved),
    "linked": ("state.json", lambda path: path.symlink_to(moved(path))),
    "named twice": ("state.json", lambda path: path.hardlink_to(moved(path))),
    "writable by others": ("state.json", lambda path: path.chmod(0o666)),
    "no release": ("state.json", lambda path: path.write_text("{}\n")),
    "dangling": ("changing", lambda path: moved(path) and path.symlink_to("none")),
    "empty": ("changing", lambda path: path.write_text("")),
    "cut short": ("changing", lambda path: replaced(path, "}\n", "")),
    "twice": ("changing", lambda path: path.write_text(path.read_text() * 2)),
    "not marked": ("changing", lambda path: replaced(path, "true", '"true"')),
    "no target": (
        "changing",
        lambda path: replaced(path, f'"{updater_state.TARGET}"', "null"),
    ),
    "too large": ("changing", lambda path: replaced(path, "}\n", "}" + " " * 65536)),
}


@pytest.mark.parametrize("how", DAMAGE)
def test_state_that_cannot_be_read_refuses(tmp_path, how):
    """Never taken for "no change", though the record said "failed"."""
    name, harm = DAMAGE[how]
    path = updater(tmp_path, failed=True) / name
    harm(path)
    said = refusal(tmp_path)
    assert f"The updater's {path} is missing, damaged or not root's" in said


def test_a_directory_that_cannot_be_looked_into_refuses(tmp_path):
    """It may hold state, so it is not taken for a server without any."""
    if os.geteuid() == 0:
        pytest.skip("root looks into every directory")
    directory = updater(tmp_path)
    directory.chmod(0)
    try:
        assert "cannot be known" in refusal(tmp_path)
    finally:
        directory.chmod(0o700)


# ---------------------------------------------------------------------------
# The host half: the scripted rollback and the scripted upgrade.

# A stand-in docker notes each call that was given one of the three locks, under
# any descriptor. A call containing FAKE_WAIT waits until the test makes `go`,
# for at most half a minute or so, and ends with FAKE_WAIT_STATUS.
RECORD = 'echo "$*" >>"$FAKE_LOG"\n'
HELD = RECORD + (
    "for fd in /dev/fd/*; do\n"
    '    for lock in "$FAKE_STATE"/../run/parishkit-*; do\n'
    '        [ ! "$fd" -ef "$lock" ] || echo "$fd $*" >>"$FAKE_STATE/updater-fds"\n'
    "    done\n"
    "done\n"
    'if [ -n "${FAKE_WAIT-}" ] && [[ "$*" == *"$FAKE_WAIT"* ]]; then\n'
    "    for _ in {1..600}; do\n"
    '        [ ! -e "$FAKE_STATE/go" ] || exit "${FAKE_WAIT_STATUS:-0}"\n'
    "        /bin/sleep 0.05\n"
    "    done\n"
    "    exit 99\n"
    "fi\n"
)
# Why a run beside the updater refuses: another run holds a lock (the status
# the stand-in flock answers), or a change is not marked failed.
REFUSALS = pytest.mark.parametrize(
    ("failed", "flock", "why"), [(None, "75", BUSY), (False, "", UNFINISHED)]
)


@pytest.fixture
def server(tmp_path, monkeypatch):
    """The host half and the restore, as copies that look for the updater in
    the test's directories, and a stand-in docker that notes a lock kept."""
    for module, name in ((host_half, "HOST"), (pk_restore, "SCRIPT")):
        original = getattr(module, name)
        copy = tmp_path / "copies" / original.name
        copy.parent.mkdir(exist_ok=True)
        copy.write_text(redirected(tmp_path, original.read_text()))
        monkeypatch.setattr(module, name, copy)
    fake = host_half.FAKE_DOCKER
    assert fake.count(RECORD) == 1
    monkeypatch.setattr(host_half, "FAKE_DOCKER", fake.replace(RECORD, HELD))
    return tmp_path


@pytest.fixture
def real_flock(monkeypatch):
    """Let the host half's stand-in flock take the locks as well.

    The tests run a real `timeout` too: the host half's is GNU's where the
    host has one (`gnutimeout` on Ubuntu 26.04), the restore's always the
    host's own (uutils' there). Each keeps what it inherits, leads a group of
    its own and waits for its command, which is all they need."""
    real = shutil.which("flock")
    if real is None or shutil.which("timeout") is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("the CI runner lacks flock or timeout")
        pytest.skip("needs the real flock and timeout")
    write = host_half.executable_stub

    def written(bin_dir, name, body, **options):
        """Write a stand-in; flock's goes on to the real one."""
        body += f'; exec {real} "$@"' if name == "flock" else ""
        write(bin_dir, name, body, **options)

    monkeypatch.setattr(host_half, "executable_stub", written)


def assert_let_go_at_the_end(tmp_path, *, limited=False):
    """The script is dead and its call goes on: the locks are held, and only
    until that call ends, by itself or (``limited``) at its time limit. A
    limited call is not looked at first: it may have ended already."""
    if not limited:
        assert locks_free(tmp_path) == [False] * 3
        (tmp_path / "state" / "go").touch()
    deadline = time.monotonic() + 15
    while not all(locks_free(tmp_path)):
        assert time.monotonic() < deadline, "the locks were kept"
        time.sleep(0.05)
    assert not (tmp_path / "state" / "updater-fds").exists()


# What follows the updater's three locks: the host half's upgrade lock (8)
# and copy lock (9), then its test of the startup interlock on descriptor 10
# (#3622); pk-restore's copy lock alone.
HOST_TAIL = (" 8", " 9", "-n -E 75 10")
RESTORE_TAIL = (" 9",)


def assert_held(tmp_path, waits, calls, tail):
    """The three locks came first, then the run's own (``tail``, each the end
    of one call, in order), and no docker call was given one."""
    assert waits[:3] == [f"-E 75 -w 5 {fd}" for fd in (4, 5, 6)]
    assert len(waits) == 3 + len(tail), waits
    pairs = zip(waits[3:], tail, strict=True)
    assert all(wait.endswith(end) for wait, end in pairs), waits
    assert calls and not (tmp_path / "state" / "updater-fds").exists()


def assert_named_next(output):
    """The next command is said last but for the line the laptop half reads."""
    lines = output.splitlines()
    assert NEXT in lines[-2] and lines[-1].endswith(f"Replaced release: {CURRENT}")


def assert_stopped_nothing(calls, output):
    """A refusal before Docker is asked anything."""
    assert calls == []
    assert "Failed before anything stopped; nothing changed." in output
    assert NEXT not in output


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_an_empty_state_directory_changes_nothing_in_either_mode(server, mode):
    """No refusal, no lock and no word about an updater."""
    state_dir(server).mkdir()
    _, output, _ = run_host(server, mode)
    assert "updater" not in output
    # Only the run's own: the upgrade lock, the copy lock, the interlock's test.
    assert len(flock_calls(server)) == 3 and locks_made(server) == []


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
@pytest.mark.parametrize("before", ["absent", "empty", "status"])
def test_a_run_makes_the_status_directory_once(server, mode, before):
    """The first run on a server that never had it (#3553), a repeat and a
    rollback: the directory is there afterwards, with what was in it."""
    status = state_dir(server) / "status"
    if before == "empty":
        status.parent.mkdir()
    if before == "status":
        status.mkdir(parents=True)
        (status / "update-status.json").write_text("{}\n")
    _, output, _ = run_host(server, mode)
    assert [path.name for path in status.parent.iterdir()] == ["status"]
    kept = ["update-status.json"] if before == "status" else []
    assert [path.name for path in status.iterdir()] == kept
    assert "updater" not in output and locks_made(server) == []


@pytest.mark.parametrize("failed", [None, True])
def test_a_rollback_holds_the_updaters_locks_and_names_the_next_command(server, failed):
    """With no change recorded, or a failed one, which it leaves as it is."""
    before = contents(updater(server, failed))
    calls, output, _ = run_host(server, "rollback")
    assert_held(server, flock_calls(server), calls, HOST_TAIL)
    assert_named_next(output)
    assert ("is marked failed" in output) is bool(failed)
    assert contents(state_dir(server)) == before


@REFUSALS
@pytest.mark.parametrize("mode", ["rollback", "upgrade"])
def test_a_run_refuses_beside_the_updater(server, mode, failed, flock, why):
    """A lock held, or a change not marked failed, whatever the variable says."""
    updater(server, failed)
    calls, output, _ = run_host(server, mode, status=1, env=BESIDE, flock_fail=flock)
    assert why in output
    assert_stopped_nothing(calls, output)


def test_a_rollback_that_fails_once_web_serves_names_the_next_command(server):
    """Another release runs, so the updater must be told all the same."""
    updater(server)
    _, output, _ = run_host(server, "rollback", status=1, origin_fail=1)
    assert "Failed after web started healthy" in output and NEXT in output


@pytest.mark.parametrize("value", [None, "0"])
def test_an_upgrade_refuses_a_server_with_the_updater(server, value):
    """Before any lock or Docker call, naming the updater and the variable."""
    updater(server, failed=True)
    env = {} if value is None else {"STEWARDSHIP_BESIDE_UPDATER": value}
    calls, output, _ = run_host(server, "upgrade", status=1, env=env)
    assert "sudo parishkit-stewardship-update --now" in output
    assert "STEWARDSHIP_BESIDE_UPDATER=1" in output
    assert_stopped_nothing(calls, output)
    assert flock_calls(server) == []


def test_the_variable_upgrades_under_the_updaters_locks(server):
    """It lifts the one refusal, says so, and acts as a rollback does."""
    updater(server)
    calls, output, _ = run_host(server, "upgrade", env=BESIDE)
    assert "STEWARDSHIP_BESIDE_UPDATER=1: upgrading although" in output
    assert_held(server, flock_calls(server), calls, HOST_TAIL)
    assert_named_next(output)


@pytest.mark.parametrize(
    "fake", [{"retarget_fail": 1}, {"web_down": 1, "backup_fail": 1}]
)
def test_a_failed_upgrade_beside_the_updater_names_the_variable_again(server, fake):
    """With web down: a repeat without it would be refused."""
    updater(server)
    _, output, _ = run_host(server, "upgrade", status=1, env=BESIDE, **fake)
    again = ", with STEWARDSHIP_BESIDE_UPDATER=1 again, or roll back (runbook,"
    assert again in output.splitlines()[-1]


RETARGET = " retarget-image "
# Calls of the two functions that start one in the background.
KILLED = {
    "finishes": ("rollback", RETARGET, {}),
    "fails": ("rollback", RETARGET, {"wait_status": 1}),
    "reaches its limit": ("rollback", RETARGET, {"shorten": RETARGET}),
    "is a one-off": ("upgrade", "-T migration", {"noop": "f", "schema_change": "1"}),
}


@pytest.mark.parametrize("how", KILLED)
def test_a_killed_run_keeps_the_locks_until_its_call_ends(server, real_flock, how):
    """Nothing may start beside a call that goes on (#3555, R-LCK-8)."""
    mode, call, fake = KILLED[how]
    updater(server)
    run_host(
        server,
        mode,
        status=-signal.SIGKILL,
        interrupt=(call, signal.SIGKILL),
        drop_output=True,
        real_timeout=True,
        env={**BESIDE, "TMPDIR": str(server)},
        wait=call,
        **fake,
    )
    assert_let_go_at_the_end(server, limited="shorten" in fake)


def test_a_signal_still_stops_the_call_and_lets_the_locks_go(server, real_flock):
    """The job is still `timeout`, which leads the call's group: a client that
    ignores TERM gets KILL, and nothing is left to hold a lock."""
    updater(server)
    _, log = host_half.interrupted_run(
        server,
        signal.SIGTERM,
        "TERM",
        RETARGET,
        "offline",
        env=BESIDE,
        hang_deaf=1,
        real_timeout=True,
    )
    assert "did not end within 5s of TERM; sent KILL" in log
    assert locks_free(server) == [True] * 3


def test_the_laptop_half_passes_the_variable_only_when_it_is_1(tmp_path):
    """Through `env`, after `sudo`; unset and 0 leave the command as it was."""
    _, unset, _ = run_local(tmp_path / "unset")
    _, zero, _ = run_local(tmp_path / "zero", env={"STEWARDSHIP_BESIDE_UPDATER": "0"})
    assert unset == zero and "UPDATER" not in unset[0]
    _, one, _ = run_local(
        tmp_path / "one", env={**BESIDE, "STEWARDSHIP_HOST_SUDO": "1"}
    )
    expected = '&& sudo -n env STEWARDSHIP_BESIDE_UPDATER=1 bash "$f" '
    assert one == [unset[0].replace('&& bash "$f" ', expected)]
    result, calls, _ = run_local(
        tmp_path / "bad", env={"STEWARDSHIP_BESIDE_UPDATER": "yes"}
    )
    assert result.returncode == 1 and calls == []
    assert "STEWARDSHIP_BESIDE_UPDATER must be 0 or 1" in result.stderr


# ---------------------------------------------------------------------------
# The restore.


def watch(deployed):
    """Have the restore's stand-in docker note a lock it was given."""
    docker = deployed["tmp"] / "bin" / "docker"
    text = docker.read_text()
    assert text.count(RECORD) == 1
    docker.write_text(text.replace(RECORD, HELD))


def restore(deployed, **fake):
    """Run the restore; return its status, its output and the Docker calls."""
    watch(deployed)
    result, calls = pk_restore.restore(deployed, **fake)
    return result.returncode, pk_restore.output(result), calls


def test_an_empty_state_directory_changes_nothing_in_a_restore(deployed, server):
    """No lock and no word about an updater."""
    state_dir(server).mkdir()
    status, output, _ = restore(deployed)
    assert status == 0, output
    assert "updater" not in output and locks_made(server) == []
    assert len(pk_restore.flock_calls(deployed)) == 1


@pytest.mark.parametrize("failed", [None, True])
def test_a_restore_holds_the_locks_and_names_the_next_command(deployed, server, failed):
    """With no change recorded, or a failed one, which it leaves as it is."""
    before = contents(updater(server, failed))
    status, output, calls = restore(deployed)
    assert status == 0, output
    assert_held(server, pk_restore.flock_calls(deployed), calls, RESTORE_TAIL)
    assert NEXT in output.splitlines()[-1]
    assert contents(state_dir(server)) == before


@REFUSALS
def test_a_restore_refuses_beside_the_updater(deployed, server, failed, flock, why):
    """A lock held, or a change that is not marked failed."""
    updater(server, failed)
    status, output, calls = restore(deployed, FAKE_FLOCK_FAIL=flock)
    assert status == 1 and why in output
    assert "nothing changed" in output and NEXT not in output
    assert not pk_restore.stopped(calls)


def test_a_restore_that_fails_once_web_serves_names_the_next_command(deployed, server):
    """Its source check fails with web up: another release may run."""
    updater(server)
    listed = pk_restore.HELP.replace("begin}", "begin,database-sources}")
    fake = {"FAKE_HELP": listed, "FAKE_FAIL": "database-sources"}
    status, output, _ = restore(deployed, **fake)
    assert status == 1 and "do not release the Restore review" in output
    assert NEXT in output


@pytest.mark.parametrize("call", ["--single-transaction", RETARGET])
def test_a_killed_restore_keeps_the_locks_until_its_call_ends(
    deployed, server, real_flock, call
):
    """In the load, which a subshell of it waits for, and in a call that the
    script itself waits for (#3555, R-LCK-8)."""
    updater(server)
    watch(deployed)
    for name in ("flock", "timeout"):
        real = f'#!/usr/bin/env bash\nexec {shutil.which(name)} "$@"\n'
        (server / "bin" / name).write_text(real)
    typed = server / "typed"
    typed.write_text(pk_restore.UUID + "\n")
    log = server / "docker.log"
    with typed.open() as typed_in:
        process = subprocess.Popen(
            ["bash", str(pk_restore.SCRIPT), "run", *pk_restore.arguments(deployed)],
            stdin=typed_in,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**deployed["env"], "FAKE_WAIT": call},
        )
    try:
        deadline = time.monotonic() + 30
        while not (log.exists() and call in log.read_text()):
            assert process.poll() is None, "the run ended before the call"
            assert time.monotonic() < deadline, "the call never came"
            time.sleep(0.05)
    finally:
        process.kill()
        process.wait(timeout=10)
    assert_let_go_at_the_end(server)


# ---------------------------------------------------------------------------
# The image clean-up and the development deploy (#3556), with the real flock
# and jq.


@pytest.fixture
def beside(tmp_path, monkeypatch):
    """Both tools as copies that look for the updater in the test's
    directories, and wait a second for a lock."""
    need_programs()
    texts = prune.PRUNE.read_text(), dev_deploy.host_part()
    for text in texts:
        assert text.count("\nupdater_wait=5\n") == 1
    clean, part = (
        redirected(tmp_path, text.replace("\nupdater_wait=5\n", "\nupdater_wait=1\n"))
        for text in texts
    )
    copy = tmp_path / "clean.sh"
    copy.write_text(clean)
    monkeypatch.setattr(prune, "PRUNE", copy)
    monkeypatch.setattr(dev_deploy, "host_part", lambda: part)
    return tmp_path


def clean_up(tmp_path, *args, status=0):
    """Run the clean-up over eight releases; return its Docker calls and its
    output."""
    result, calls, _ = prune.run_prune(tmp_path, prune.releases(), "--keep", "1", *args)
    output = result.stdout + result.stderr
    assert result.returncode == status, output
    return calls, output


def deploy(tmp_path, status=0):
    """Run the deploy's host part; return its Docker calls and its output."""
    return dev_deploy.run_remote(tmp_path, "t", status=status)


BOTH = pytest.mark.parametrize("tool", [clean_up, deploy])


def watch_both(tmp_path, monkeypatch):
    """Have both stand-in dockers do what HELD does, and note at each call
    whether the three locks are held; return the notes."""
    state, script = tmp_path / "state", tmp_path / "watch.sh"
    state.mkdir()
    monkeypatch.setenv("FAKE_STATE", str(state))
    paths = " ".join(f"'{tmp_path}/run/parishkit-{name}'" for name in LOCKS)
    script.write_text(
        f"said=held\nfor path in {paths}; do\n"
        '    ! flock -n -s "$path" true || said="free $path"\ndone\n'
        'echo "$said: $*" >>"$FAKE_STATE/notes"\n' + HELD.removeprefix(RECORD)
    )
    start = "args = sys.argv[1:]\n"
    run = f"subprocess.run(['bash', {str(script)!r}, *args], close_fds=False)\n"
    for module, line, added in (
        (dev_deploy, RECORD, f"bash '{script}' \"$@\"\n"),
        (prune, start, "import subprocess\n" + run),
    ):
        fake = module.FAKE_DOCKER
        assert fake.count(line) == 1
        monkeypatch.setattr(module, "FAKE_DOCKER", fake.replace(line, line + added))
    return state / "notes"


@BOTH
@pytest.mark.parametrize("failed", [None, True])
def test_both_tools_hold_the_locks_while_they_work(beside, monkeypatch, tool, failed):
    """With no change recorded, or a failed one, which they leave as it is."""
    before = contents(updater(beside, failed))
    notes = watch_both(beside, monkeypatch)
    _, output = tool(beside)
    assert {note.split(": ")[0] for note in notes.read_text().splitlines()} == {"held"}
    assert not (beside / "state" / "updater-fds").exists()
    assert ("is marked failed" in output) is bool(failed)
    assert contents(state_dir(beside)) == before


@pytest.mark.parametrize(
    ("tool", "call"), [(clean_up, "image rm "), (deploy, RETARGET)]
)
def test_a_killed_tool_keeps_the_locks_until_its_call_ends(
    beside, monkeypatch, tool, call
):
    """In the subshell that waits for the call: the clean-up's `$(...)`, and
    the deploy's own, whose calls have no time limit (#3555, R-LCK-8)."""
    updater(beside)
    notes = watch_both(beside, monkeypatch)
    monkeypatch.setenv("FAKE_WAIT", call)
    monkeypatch.setenv("TMPDIR", str(beside))
    run = subprocess.run

    def killed(args, **options):
        """Run the tool itself only until ``call``, then kill it."""
        if not {str(beside / "clean.sh"), str(beside / "remote.sh")} & set(args):
            return run(args, **options)
        streams = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL)
        process = subprocess.Popen(args, env=options["env"], **streams)
        try:
            deadline = time.monotonic() + 30
            while not (notes.exists() and call in notes.read_text()):
                assert process.poll() is None, "the run ended before the call"
                assert time.monotonic() < deadline, "the call never came"
                time.sleep(0.05)
        finally:
            process.kill()
            process.wait(timeout=10)
        return subprocess.CompletedProcess(args, process.returncode, "", "")

    monkeypatch.setattr(subprocess, "run", killed)
    tool(beside, status=-signal.SIGKILL)
    assert_let_go_at_the_end(beside)


@BOTH
@REFUSALS
def test_both_tools_refuse_beside_the_updater(beside, tool, failed, flock, why):
    """Before any Docker call; the clean-up says why in the host's log too."""
    updater(beside, failed)
    path = beside / "run" / f"parishkit-{LOCKS[0]}"
    path.touch(mode=0o600)
    with path.open("rb") as file:
        if flock:
            fcntl.flock(file, fcntl.LOCK_EX)
        calls, output = tool(beside, status=1)
    assert calls == [] and why in output
    assert "Nothing was " in output and "updater stands in the way" in output
    if tool is clean_up:
        (log,) = (beside / "logs").glob("stewardship-prune-*.log")
        assert why in log.read_text()


def test_the_updaters_run_id_alone_spares_the_clean_up_no_lock(beside, monkeypatch):
    """Left in a person's shell, the variable changes nothing (#3828): the
    process that starts the script has not the updater's locks open. Its own
    run in an update is in `test_upgrade_host_progress.py`."""
    updater(beside)
    monkeypatch.setenv("PARISHKIT_UPDATE_RUN_ID", "run-1")
    path = beside / "run" / f"parishkit-{LOCKS[1]}"
    path.touch(mode=0o600)
    with path.open("rb") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        calls, output = clean_up(beside, status=1)
    assert calls == [] and BUSY in output
    assert "PARISHKIT_UPDATE_RUN_ID is set, but" in output
    notes = watch_both(beside, monkeypatch)
    clean_up(beside)
    assert {note.split(": ")[0] for note in notes.read_text().splitlines()} == {"held"}
    # As ever, each call's `timeout` leads a group of its own.
    groups = (beside / "docker.calls.groups").read_text().split()
    assert groups and str(os.getpgrp()) not in groups


def test_a_dry_run_of_the_clean_up_asks_nothing(beside):
    """It removes nothing, so an unfinished change is no reason to refuse."""
    updater(beside, failed=False)
    calls, _ = clean_up(beside, "--dry-run")
    assert calls and locks_made(beside) == []
