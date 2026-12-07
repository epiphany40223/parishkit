"""The last fact the lock holder rests on (host-tooling spec, Processes).

A one-off's Podman client runs as a member of its holder's process group,
so a stop's KILL to that group reaches it. Podman's own helpers, conmon
(one per container) and aardvark-dns (a named network's DNS), must not
be members: they outlive the client by design and never inherit a lock
(R-LCK-11). This proves, on the runner's Podman run as root (4.9.3,
Ubuntu 24.04's, as on the hosts, where the tools run as root), that a
client started in a group of its own leaves both in groups and sessions
other than its own.

What it starts: Podman, by absolute path, which pulls one pinned image
through mirror.gcr.io, creates a named network (and with it
aardvark-dns) and runs one container, all named uniquely for the run;
and one short ``sleep``, a control. What it removes: the container and
the network, by exact name. The test process sends no signal (the
conftest's harness refuses every one); the job's one signal is Podman's
own, the SIGKILL ``podman rm --force --time 0`` sends its container.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")

import os  # noqa: E402
import signal  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

PODMAN = "/usr/bin/podman"
# The image sync-process runs in, through the registry mirror (#892).
IMAGE = (
    "mirror.gcr.io/library/ubuntu:24.04"
    "@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391"
)
# Names this run alone uses.
NAME = f"pk-podman-fact-{os.getpid()}-{time.time_ns()}"


def wait(pid, what, seconds):
    """Wait, bounded, for a child to end; return its exit status. Nothing
    stops it at the bound (no signal may be sent): the test fails, and the
    job's own limit ends the rest."""
    deadline = time.monotonic() + seconds
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(status)
        assert time.monotonic() < deadline, f"{what} hung"
        time.sleep(0.1)


def podman(*arguments, seconds=180):
    """Run Podman in a process group of its own, bounded; return its exit
    status, output and group (its PID)."""
    with tempfile.TemporaryFile() as output:
        pid = os.posix_spawn(
            PODMAN,
            [PODMAN, *arguments],
            # The job's own; what a group is does not depend on it.
            dict(os.environ),
            file_actions=[
                (os.POSIX_SPAWN_OPEN, 0, "/dev/null", os.O_RDONLY, 0),
                (os.POSIX_SPAWN_DUP2, output.fileno(), 1),
                (os.POSIX_SPAWN_DUP2, output.fileno(), 2),
            ],
            setpgroup=0,
        )
        status = wait(pid, f"podman {arguments[0]}", seconds)
        output.seek(0)
        text = output.read().decode(errors="replace")
    return status, text, pid


def remove(name, network):
    """Remove the container and the network by exact name, each tried even
    if the other fails; return what failed, for the test to report."""
    failures = []
    for arguments in (
        ("rm", "--force", "--time", "0", name),
        ("network", "rm", "--force", network),
    ):
        try:
            status, text, _ = podman(*arguments, seconds=60)
        except AssertionError as error:
            failures.append(f"podman {' '.join(arguments)}: {error}")
            continue
        if status != 0:
            failures.append(f"podman {' '.join(arguments)}: {status}: {text}")
    return failures


def processes():
    """Return each process's command line, group and session, from /proc."""
    found = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            stat = Path("/proc", name, "stat").read_bytes()
            command = Path("/proc", name, "cmdline").read_bytes()
        except OSError:
            continue  # it ended while it was read
        fields = stat.rsplit(b")", 1)[1].split()
        found[int(name)] = (command.split(b"\0"), int(fields[2]), int(fields[3]))
    return found


def test_the_harness_is_armed_and_refuses_every_signal():
    # Failing examples, one for each call the harness refuses: signal 0
    # would harm nothing, so an unarmed harness would let it through (or
    # the call fail some other way) and this would fail.
    for send in (
        lambda: os.kill(os.getpid(), 0),
        lambda: os.killpg(os.getpgrp(), 0),
        lambda: signal.pthread_kill(threading.get_ident(), 0),
        lambda: signal.pidfd_send_signal(0, 0),
        lambda: signal.raise_signal(0),
    ):
        with pytest.raises(RuntimeError, match="refused"):
            send()


def test_the_fact_runs_as_root_as_on_the_hosts():
    assert os.geteuid() == 0


def test_the_runners_podman_is_the_hosts():
    status, text, _ = podman("--version")
    assert (status, text.strip()) == (0, "podman version 4.9.3")


def test_processes_reads_a_members_group_and_session():
    # The control: a child started without a group of its own is a member
    # of this process's group and session, and processes() says so.
    pid = os.posix_spawn("/usr/bin/sleep", ["/usr/bin/sleep", "2"], {})
    try:
        _, pgid, sid = processes()[pid]
        assert (pgid, sid) == (os.getpgrp(), os.getsid(0))
    finally:
        assert wait(pid, "sleep", 10) == 0


def test_conmon_and_aardvark_dns_leave_the_clients_group():
    network = f"{NAME}-net"
    try:
        check_the_helpers(network)
    except BaseException as error:
        # The real failure goes on; a cleanup that also failed is noted.
        for failure in remove(NAME, network):
            error.add_note(f"cleanup failed too: {failure}")
        raise
    failures = remove(NAME, network)
    assert not failures, failures


def check_the_helpers(network):
    """Run the container on the network and check its helpers' groups."""
    status, text, _ = podman("network", "create", network)
    assert status == 0, text
    status, text, client = podman(
        "run",
        "--detach",
        "--name",
        NAME,
        "--network",
        network,
        "--log-driver",
        "none",
        IMAGE,
        "sleep",
        "300",
    )
    assert status == 0, text
    container = text.strip().splitlines()[-1]
    found = processes()
    conmon = [
        (pgid, sid)
        for command, pgid, sid in found.values()
        if command[0].endswith(b"conmon") and container.encode() in b" ".join(command)
    ]
    aardvark = [
        (pgid, sid)
        for command, pgid, sid in found.values()
        if command[0].endswith(b"aardvark-dns")
    ]
    assert conmon, "no conmon for the container"
    assert aardvark, "no aardvark-dns for the network"
    # The client's group (its PID) is neither helper's group nor session.
    for pgid, sid in conmon + aardvark:
        assert client not in (pgid, sid)
