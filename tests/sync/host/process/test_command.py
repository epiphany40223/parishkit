"""The host command through its built zipapp, and the real host's calls
(tier P).

The zipapp ``build`` makes, run as the host command and as a lock holder
in holder mode: a held call through it keeps the holder's messages on the
tool's standard error (``syscalls.REPORT``) and out of the call's output,
and Python starts isolated, with the flags the host command's launcher
gives (``command.launcher``), so nothing in the program's environment (a
``PYTHONPATH`` with a shadow of a module the zipapp imports) changes how
the holder starts. Holder mode proves its locks first, so the held call
holds the real lock files in ``/run`` and its program is a stand-in at
``/usr/bin/podman`` (the container has no Podman), called exactly as the
flow calls Podman, for the image a ``state.json`` at its real path names
(holder mode runs nothing else); run directly, or
given those files' descriptors without their locks, it refuses and runs
nothing. Then ``host.Host.run`` over the real
machine: a call's output read back from its unlinked file, a call that
writes past ``supervise.OUTPUT_LIMIT`` stopped and its read-back cut
(R-PROC-22), and a Podman call without its flags refused before anything
starts (R-OTH-2). Every tool and holder runs the harness first, so their
signals are held to it.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import dataclasses  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import build, locks, statefiles  # noqa: E402
from parishkit.hosttools.host import Host  # noqa: E402
from parishkit.hosttools.supervise import OUTPUT_LIMIT, Call  # noqa: E402
from parishkit.sync.host import command as host_command  # noqa: E402
from parishkit.sync.host import oneoff, paths, tools  # noqa: E402

from .harness import HARNESS  # noqa: E402
from .test_locks import conflicts, lockset  # noqa: E402
from .test_syscalls import SH, SOURCE, read, sh  # noqa: E402

# Tier P's bounds for this file (#2225 task 6.1). Each call here ends
# within a second or two when it works; the limits only keep a broken one
# from hanging the tier P job, so they are generous, never tuned to pass.
# TOOL_LIMIT is the tool's own limit on a whole zipapp run. The held test
# needs a holder limit the program outlives (HOLDER_LIMIT) and a tool
# limit far past it, so the holder, not the tool, is the one that stops
# the program; the program sleeps PROGRAM_SLEEP, well past both.
TOOL_LIMIT = 30.0
HOLDER_LIMIT = 1.0
PROGRAM_SLEEP = 30

# Runs the zipapp named first in its arguments as ``python3 ZIPAPP`` does,
# after the harness, with the arguments after it.
RUN_ZIPAPP = """
import runpy, sys
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


@pytest.fixture
def lock_files():
    """The three locks at their real paths in /run: holder mode proves it
    holds those very files (``command.INHERITED``), so no scratch copy
    will do. The tier P job's container is its own, run as root."""
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    assert Path(paths.OUTPUT_DIR).is_dir()
    return paths.LAYOUT.locks


# The stand-in for Podman a held call runs: holder mode runs nothing but
# /usr/bin/podman. It says it started, then sleeps past its limit.
STAND_IN = f"#!/bin/sh\necho started\nexec sleep {PROGRAM_SLEEP}\n"


@pytest.fixture
def podman():
    """A stand-in at /usr/bin/podman, removed after. The tier P container
    has no Podman (nor may it: a real one would be overwritten here)."""
    path = Path(str(paths.PODMAN))
    assert not path.exists(), "tier P's container must have no Podman"
    path.write_text(STAND_IN)
    path.chmod(0o755)
    try:
        yield path
    finally:
        path.unlink()


# A one-off's call as the flow writes it, for the stand-in to run, and
# the state.json that names its image as the installed one.
NAME = "parishkit-sync-run-4321-00000000000000a1"
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
FIELDS = {
    "release": "sync-v1.2.3",
    "version": "1.2.3",
    "sync_image": IMAGE,
}


@pytest.fixture
def installed():
    """A ``state.json`` at its real path naming IMAGE, removed after (with
    its directory, if this made it): holder mode runs a one-off only of
    the installed image. The tier P container has no Sync installed."""
    directory = Path(str(paths.STATE_DIR))
    made = not directory.exists()
    directory.mkdir(mode=0o755, exist_ok=True)
    path = Path(str(paths.STATE))
    assert not path.exists(), "tier P's container must have no Sync installed"
    statefiles.write_state(Host(oneoff.check).durable(), paths.FILES, FIELDS)
    try:
        yield path
    finally:
        path.unlink()
        if made:
            directory.rmdir()


@pytest.fixture
def zipapp(tmp_path):
    """The host command's zipapp, built as the image's build stage does."""
    path = tmp_path / "parishkit-sync"
    tool = tools.TOOLS["parishkit-sync"]
    path.write_bytes(build.zipapp(tool, "1.2.3", Path(SOURCE), build.ZIP_EPOCH))
    return path


def launcher(zipapp):
    """The host command's launcher for ``zipapp``, with this Python (the
    container's may not be /usr/bin/python3) and the harness run first:
    its flags are the launcher's own."""
    python, flags, path = host_command.launcher(str(zipapp))
    assert (python, path) == ("/usr/bin/python3", str(zipapp))
    return (sys.executable, flags, "-c", HARNESS + RUN_ZIPAPP, path)


def test_the_built_zipapp_runs_the_host_command(machine, zipapp, output):
    supervisor, reports = machine
    ended = supervisor.run(
        Call("parishkit-sync", launcher(zipapp), TOOL_LIMIT, 2, output=output.fileno())
    )
    # No command: its usage, with the release stamped in, and nothing run.
    assert (ended.status, ended.timed_out, reports) == (2, False, [])
    said = read(output)
    assert said.startswith("usage: sudo parishkit-sync COMMAND")
    assert "(parishkit-sync 1.2.3)" in said


def test_the_built_updater_starts_with_its_release_stamped_in(
    machine, output, tmp_path
):
    # What the image ships (#2226), started as its unit does, but for its help.
    supervisor, reports = machine
    path = tmp_path / "parishkit-sync-update"
    tool = tools.TOOLS["parishkit-sync-update"]
    path.write_bytes(build.zipapp(tool, "1.2.3", Path(SOURCE), build.ZIP_EPOCH))
    argv = (sys.executable, "-IS", "-c", HARNESS + RUN_ZIPAPP, str(path), "--help")
    ended = supervisor.run(
        Call("parishkit-sync-update", argv, TOOL_LIMIT, 2, output=output.fileno())
    )
    assert (ended.status, ended.timed_out, reports) == (0, False, [])
    assert "(parishkit-sync-update sync-v1.2.3)" in read(output)


@pytest.mark.parametrize("argument", ["--help", "--check-host"])
def test_the_built_installer_starts_and_only_looks(machine, output, trusted, argument):
    # The release's asset (#2225), started as a person does, from a directory that
    # only root can change. A container is no server: the check of the host refuses
    # it, having written nothing.
    supervisor, reports = machine
    path = Path(trusted / "parishkit-sync-install-1.2.3.pyz")
    tool = tools.TOOLS["parishkit-sync-install"]
    path.write_bytes(build.zipapp(tool, "1.2.3", Path(SOURCE), build.ZIP_EPOCH))
    argv = (sys.executable, "-IS", "-c", HARNESS + RUN_ZIPAPP, str(path), argument)
    ended = supervisor.run(
        Call("parishkit-sync-install", argv, TOOL_LIMIT, 2, output=output.fileno())
    )
    help_ = argument == "--help"
    assert (ended.status, ended.timed_out, reports) == (int(not help_), False, [])
    said = read(output)
    if help_:
        assert "Installs Sync sync-v1.2.3 on this server" in said
    else:
        assert "refused: systemd: This host was not started by systemd" in said
        assert "Nothing was changed." in said
    for there in (paths.INSTALL_LOG, paths.INSTALL_LAYOUT.work_dir, paths.CONFIG_DIR):
        assert not Path(str(there)).exists()


# A module the zipapp imports (``host`` does) but Python does not load at
# start: a holder that honoured PYTHONPATH would import this one and end.
SHADOW = "raise SystemExit(97)\n"


def test_a_held_call_runs_through_the_zipapp_its_holders_messages_kept_apart(
    machine, lock_files, podman, installed, zipapp, output, capfd, tmp_path
):
    supervisor, reports = machine
    mine = lockset(machine, lock_files)
    held = mine.for_command("parishkit-sync setup")
    # The holder's environment is its program's (R-PROC-21); started
    # isolated (-I), it ignores the PYTHONPATH there, shadow and all.
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    (shadow / "secrets.py").write_text(SHADOW)
    # The program outlives its own limit, which its holder keeps: the
    # holder says so and stops it. The tool's limit is set well past it,
    # so the holder, not the tool, is the one that acts.
    one_off = host_command.command_call(
        "parishkit-sync setup", NAME, IMAGE, "setup", (), HOLDER_LIMIT
    )
    program = dataclasses.replace(
        one_off, env=(("PYTHONPATH", str(shadow)),), output=output.fileno()
    )
    call = mine.held(program, launcher(zipapp), *held)
    assert call.argv[4:6] == (str(zipapp), "hold")
    ended = supervisor.run(dataclasses.replace(call, limit=TOOL_LIMIT))
    assert (ended.status, ended.timed_out) == (128 + signal.SIGTERM, False)
    # The program's output is the call's; the holder's message is on the
    # tool's standard error, never in that output.
    assert read(output) == "started\n"
    errors = capfd.readouterr().err
    assert "parishkit-sync setup did not finish within its limit (1.0 s)" in errors
    assert reports == []
    mine.release(*held)
    assert not conflicts(lock_files.deployment)


def holder_mode(zipapp, marker, *descriptors):
    """A call of the zipapp in holder mode whose program would make
    ``marker``, with ``descriptors`` passed at 3 and up (none: as sudo
    starts it, its closefrom having closed every one from 3)."""
    arguments = (locks.HOLD, "x", "60", "1", SH, "-c", f"touch {marker}")
    return Call(
        "parishkit-sync hold",
        (*launcher(zipapp), *arguments),
        TOOL_LIMIT,
        2,
        locks=descriptors,
    )


def test_holder_mode_run_directly_refuses_and_runs_nothing(machine, zipapp, tmp_path):
    # ``sudo parishkit-sync hold x 60 1 /bin/sh -c ...``: no descriptor
    # from 3 up, so no lock; refused on standard error, nothing run.
    supervisor, reports = machine
    marker = tmp_path / "ran"
    call = holder_mode(zipapp, marker)
    errors = tmp_path / "errors"
    with open(errors, "w+b") as file:
        ended = supervisor.run(dataclasses.replace(call, output=file.fileno()))
    assert (ended.status, ended.timed_out, reports) == (2, False, [])
    assert not marker.exists()
    said = errors.read_text()
    assert "parishkit-sync hold is for the host command's own use" in said
    assert "descriptor 3 is not an open lock" in said


def test_holder_mode_given_the_lock_files_but_not_their_locks_refuses(
    machine, lock_files, zipapp, tmp_path
):
    # The very lock files, at 3 and 4, but opened anew: their locks are
    # held, by this test's own takes, through other open file
    # descriptions, so these hold none. Refused, nothing run.
    supervisor, reports = machine
    mine = lockset(machine, lock_files)
    held = mine.for_command("parishkit-sync setup")
    opened = [
        os.open(str(path), os.O_RDWR | os.O_CLOEXEC)
        for path in (lock_files.deployment, lock_files.command)
    ]
    marker = tmp_path / "ran"
    errors = tmp_path / "errors"
    try:
        with open(errors, "w+b") as file:
            call = holder_mode(zipapp, marker, *opened)
            ended = supervisor.run(dataclasses.replace(call, output=file.fileno()))
    finally:
        for fd in opened:
            os.close(fd)
        mine.release(*held)
    assert (ended.status, reports) == (2, [])
    assert not marker.exists()
    said = errors.read_text()
    assert f"descriptor 3 does not hold {lock_files.deployment} (shared)" in said


def test_the_host_reads_a_calls_output_back_from_its_unlinked_file(machine):
    supervisor, reports = machine
    result = Host(oneoff.check, supervisor).run(sh("echo out; echo error >&2; exit 3"))
    assert (result.ended.status, result.output, reports) == (3, b"out\nerror\n", [])


def test_a_call_that_writes_past_the_output_limit_is_stopped_and_its_output_cut(
    machine,
):
    # R-PROC-22: an endless writer is stopped once its file in /run passes
    # the limit (real fstat sizes, a poll apart), and at most the limit is
    # read back, with a line saying how much more there was. It writes
    # about 6 MiB a second, not as fast as it could, so the little it
    # writes past the limit within a poll stays small in the job's /run.
    supervisor, reports = machine
    writer = "while :; do head -c 65536 /dev/zero; sleep 0.01; done"
    result = Host(oneoff.check, supervisor).run(sh(writer, limit=TOOL_LIMIT))
    assert result.ended.overflowed and not result.ended.timed_out
    assert result.output[:OUTPUT_LIMIT] == bytes(OUTPUT_LIMIT)
    assert result.output[OUTPUT_LIMIT:].startswith(b"\n[")
    assert result.output.endswith(b" more bytes of its output were cut]\n")
    (said,) = reports
    assert said.startswith("sh wrote more than 4 MiB of output; stopping it")


def test_the_host_refuses_a_podman_call_without_its_flags_before_it_starts(
    machine, tmp_path
):
    # check knows Podman by its program's name; this one names no real
    # Podman (nothing is there), so even a regression that let the call
    # through would fail to start rather than reach Podman or a registry.
    podman = tmp_path / "absent" / "podman"
    supervisor, _ = machine
    unsafe = Call("podman run", (str(podman), "run", "--rm", "image"), 5, 1)
    with pytest.raises(oneoff.Unsafe):
        Host(oneoff.check, supervisor).run(unsafe)
    assert supervisor.children == []
    assert not podman.exists()
