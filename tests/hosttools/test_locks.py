"""locks and the lock holder's decisions, on fakes (tier L).

The locks over durable and the fake filesystem, whose ``flock`` gives
each descriptor its own lock as two processes would have; waits on
test_supervise's recording ``Syscalls`` and its fake clock. The holder
against a fake of its own: one program, the members it starts, a fake
clock and pidfd signals. The decision that every KILL of a held call goes
to the holder's group. Nothing here starts a process or sends a signal:
the guard holds every test to that. Tier P proves the same with real
locks, processes and signals (process/test_locks.py).
"""

import errno
import io
import os
import re
import signal
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import durable, flow, locks, output, supervise, syscalls
from parishkit.hosttools.layout import SERVER_LOCK
from parishkit.hosttools.locks import LockRefused, Unknown
from parishkit.hosttools.supervise import Call, Child, Interrupted, Refused

from .fakefs import Clock, FakeFilesystem, Tokens
from .neutral import EXAMPLE, SECRETS, secret
from .test_supervise import START, Fake, Process

TERM, CONT, KILL = signal.SIGTERM, signal.SIGCONT, signal.SIGKILL
RUN = PurePosixPath("/run")
BACKUP = "parishkit-sync backup"
# A product's lock files, as its layout gives them: one not Sync's
# (``neutral``), since the shared locks name no product's.
INTENT, DEPLOYMENT, COMMAND = (
    EXAMPLE.locks.intent,
    EXAMPLE.locks.deployment,
    EXAMPLE.locks.command,
)


# The most pauses any lock wait here may take: the longest wait, 60 s at
# a poll of 0.25 s, is 240. A wait past it spins (a pause that neither
# waits nor raises, so the fake clock never moves) and fails at once with
# a message, rather than hanging the run.
MOST_PAUSES = 1000


class Run:
    """One tool's run over a shared fake filesystem: its fake Syscalls, its
    prepared Supervisor, its reports and its Locks, over ``files``
    (``EXAMPLE``'s unless a product's own tests give its own)."""

    def __init__(self, fs, files=EXAMPLE.locks):
        self.fs = fs
        self.fake = Fake()
        self.reports = []
        self.supervisor = supervise.Supervisor(self.fake, self.reports.append, held=())
        self.supervisor.prepare()
        self.pauses = 0
        self.supervisor.pause = self._bounded(self.supervisor.pause)
        disk = durable.Durable(fs, Tokens(), Clock())
        self.locks = locks.Locks(disk, self.supervisor, self.reports.append, files)

    def _bounded(self, pause):
        """``pause``, failing the test once a wait has taken ``MOST_PAUSES``."""

        def counted(until):
            self.pauses += 1
            assert self.pauses <= MOST_PAUSES, (
                f"a lock wait spun: {self.pauses} pauses, the clock at "
                f"{self.fake.clock - START:.2f} s, the first signal "
                f"{self.supervisor.interrupts.first}"
            )
            pause(until)

        return counted


@pytest.fixture
def fs():
    fs = FakeFilesystem()
    fs.plant_dir(RUN)
    return fs


def run(fs, files=EXAMPLE.locks):
    """Another tool's run, over the same filesystem (and ``files``)."""
    return Run(fs, files)


def open_files(fs):
    """The descriptors the fake has open (none is leaked by a refusal)."""
    return set(fs._handles)


def free(fs, path, exclusive=True):
    """Whether another run could take ``path`` now (it lets it go again)."""
    other = run(fs)
    lock = other.locks.take(path, exclusive)
    if lock is None:
        return False
    other.locks.release(lock)
    return True


# The lock files (R-LCK-6).


def test_the_lock_files_are_the_products_and_have_no_default(fs):
    # Shared code names no product's locks (#3469): each tool passes its
    # Layout's, and anything else is refused before a lock is touched.
    tool = run(fs)
    with pytest.raises(TypeError):
        locks.Locks(tool.locks.durable, tool.supervisor, [].append)
    with pytest.raises(TypeError, match="product's"):
        locks.Locks(tool.locks.durable, tool.supervisor, [].append, None)
    assert tool.locks.files == EXAMPLE.locks
    assert fs.operation_names() == []


def test_lock_files_are_made_roots_0600_and_never_removed(fs):
    tool = run(fs)
    held = tool.locks.for_installer()
    for path in (INTENT, DEPLOYMENT):
        assert fs.stat(path) == ("file", 0o600, 0, 0)
    tool.locks.release(*held)
    assert fs.names(RUN) == sorted(p.name for p in (INTENT, DEPLOYMENT))
    assert "fs_unlink" not in fs.operation_names()
    assert open_files(fs) == set()


@pytest.mark.parametrize(
    "plant",
    [
        lambda fs: fs.plant_link(INTENT, RUN / "elsewhere"),
        lambda fs: fs.plant_dir(INTENT),
        lambda fs: fs.plant(INTENT, mode=0o644),
        lambda fs: fs.plant(INTENT, uid=1000),
        lambda fs: fs.plant(INTENT, gid=1000),
        lambda fs: (fs.plant(INTENT), fs.fs_link(INTENT, RUN / "second")),
        lambda fs: fs.plant(INTENT, mode=0, uid=1000),
    ],
    ids=["link", "directory", "mode", "owner", "group", "second name", "no mode"],
)
def test_a_lock_file_that_is_not_roots_plain_0600_is_refused(fs, plant):
    plant(fs)
    before = fs.snapshot()
    tool = run(fs)
    with pytest.raises(Unknown, match="state is unknown"):
        tool.locks.for_installer()
    # Refused as it is: nothing changed, nothing left open.
    assert fs.snapshot() == before
    assert open_files(fs) == set()


def test_another_runs_half_made_lock_file_is_finished_not_refused(fs):
    # Root's, one name, no permissions at all: another run's, killed (or
    # still busy) between its create and its chmod. Only root makes files
    # in /run, so it can be nothing else; it is given its mode, so it
    # neither blocks every later run nor refuses one that meets it.
    fs.plant(INTENT, mode=0)
    tool = run(fs)
    held = tool.locks.for_installer()
    assert fs._lookup(INTENT).meta() == (0o600, 0, 0)
    tool.locks.release(*held)


# The answers (R-LCK-7).


@pytest.mark.parametrize(
    "number", [errno.ENOLCK, errno.EBADF, errno.EINTR, errno.EIO, errno.EALREADY]
)
def test_an_answer_but_taken_or_held_is_unknown_and_refused(fs, number):
    tool = run(fs)
    # Operation 0 opens the intent lock, operation 1 tries it.
    fs.failures[1] = OSError(number, "fails")
    with pytest.raises(Unknown) as raised:
        tool.locks.take(INTENT, True)
    assert raised.value.error.errno == number
    assert open_files(fs) == set()
    assert free(fs, INTENT)


def test_held_is_only_the_answer_that_another_holds_it(fs):
    other = run(fs).locks.take(INTENT, True)
    tool = run(fs)
    assert tool.locks.take(INTENT, True) is None
    assert tool.locks.take(INTENT, False) is None
    run(fs).locks.release(other)
    lock = tool.locks.take(INTENT, True)
    assert (lock.path, lock.exclusive) == (INTENT, True)


# The installer (R-LCK-1 to 4).


def test_the_installer_takes_intent_then_deployment_exclusively(fs):
    tool = run(fs)
    intent, deployment = tool.locks.for_installer()
    assert (intent.path, intent.exclusive) == (INTENT, True)
    assert (deployment.path, deployment.exclusive) == (DEPLOYMENT, True)
    assert [op for op in fs.operations if op[0] != "fs_flock"] == [
        ("fs_open_lock", INTENT, 0o600, 0, 0),
        ("fs_open_lock", DEPLOYMENT, 0o600, 0, 0),
    ]
    assert not free(fs, INTENT, exclusive=False)
    assert not free(fs, DEPLOYMENT, exclusive=False)
    assert tool.fake.waits == 0


def test_a_second_installer_is_refused_saying_how_to_find_the_first(fs):
    run(fs).locks.for_installer()
    second = run(fs)
    with pytest.raises(LockRefused, match=f"sudo fuser -v {INTENT}"):
        second.locks.for_installer()
    # It tolerated a probe's hold for PROBE_WAIT, bounded, then refused.
    assert second.fake.clock == START + locks.PROBE_WAIT
    assert not free(fs, DEPLOYMENT, exclusive=False)


def test_the_installer_tolerates_a_probes_momentary_hold(fs, monkeypatch):
    probe = run(fs).locks.take(INTENT, False)
    tool = run(fs)
    pause = tool.supervisor.pause

    def probe_ends(until):
        run(fs).locks.release(probe)
        pause(until)

    monkeypatch.setattr(tool.supervisor, "pause", probe_ends)
    intent, _ = tool.locks.for_installer()
    assert intent.path == INTENT
    assert tool.fake.clock == START + locks.LOCK_POLL


@pytest.mark.parametrize(
    "holds",
    [
        lambda locks_: locks_.for_command(BACKUP),
        # A holder a killed host command left: the deployment lock alone.
        lambda locks_: locks_.take(DEPLOYMENT, False),
        # A holder a killed installer or update left: exclusive.
        lambda locks_: locks_.take(DEPLOYMENT, True),
    ],
    ids=["a host command", "a killed command's holder", "a killed installer's"],
)
def test_the_installer_waits_bounded_for_host_commands_then_refuses(fs, holds):
    holds(run(fs).locks)
    tool = run(fs)
    start = len(fs.operations)
    with pytest.raises(LockRefused) as refused:
        tool.locks.for_installer()
    # Any of the three holders: the words cover a running host command,
    # and the held call a killed host command, installer or update left
    # (B-10).
    assert tool.reports == [
        "Waiting up to 60 s for a host command, or a call a killed host "
        "command, installer or update left, to finish"
    ]
    assert str(refused.value) == (
        "A host command (it may be waiting at a prompt), or a call a killed "
        "host command, installer or update left, is still running, so "
        "nothing was changed. "
        f"Let it finish, then run this again. Find it with: sudo fuser -v "
        f"{DEPLOYMENT}"
    )
    # Polled every LOCK_POLL, and no longer than COMMAND_WAIT (R-LCK-3).
    assert tool.fake.clock == START + locks.COMMAND_WAIT
    assert tool.fake.waits == locks.COMMAND_WAIT / locks.LOCK_POLL
    # Nothing changed but lock files opened, tried and closed; the intent
    # lock let go.
    done = {operation[0] for operation in fs.operations[start:]}
    assert done == {"fs_open_lock", "fs_flock", "fs_close"}
    assert free(fs, INTENT)


def test_the_installer_goes_on_once_the_host_command_ends(fs, monkeypatch):
    command = run(fs)
    held = command.locks.for_command(BACKUP)
    tool = run(fs)
    pause = tool.supervisor.pause

    def command_ends(until):
        if tool.fake.clock >= START + 2:
            command.locks.release(*held)
        pause(until)

    monkeypatch.setattr(tool.supervisor, "pause", command_ends)
    intent, deployment = tool.locks.for_installer()
    assert deployment.exclusive
    assert START + 2 <= tool.fake.clock <= START + 2 + 2 * locks.LOCK_POLL


def test_a_wait_for_a_lock_is_interruptible(fs):
    run(fs).locks.for_command(BACKUP)
    tool = run(fs)
    tool.fake.signals_at = [(START + 3, signal.SIGINT)]
    opened = open_files(fs)
    with pytest.raises(Interrupted):
        tool.locks.for_installer()
    # The pause the signal came in raised: no pause came after it (a wait
    # that went on would take more, or spin to MOST_PAUSES and fail there).
    assert tool.fake.clock == START + 3
    assert tool.pauses == 3 / locks.LOCK_POLL
    assert open_files(fs) == opened
    assert free(fs, INTENT)


# The host command (R-LCK-1, 4, 5, 16).


def test_a_host_command_holds_its_own_lock_and_the_deployment_lock_shared(fs):
    tool = run(fs)
    command, deployment = tool.locks.for_command(BACKUP)
    assert (command.path, command.exclusive) == (COMMAND, True)
    assert (deployment.path, deployment.exclusive) == (DEPLOYMENT, False)
    # The intent lock was only probed, and let go at once.
    assert free(fs, INTENT)
    assert free(fs, DEPLOYMENT, exclusive=False)
    assert not free(fs, DEPLOYMENT)


def test_a_second_host_command_is_refused_at_once_naming_the_first(fs):
    run(fs).locks.for_command(BACKUP)
    second = run(fs)
    with pytest.raises(LockRefused) as raised:
        second.locks.for_command("parishkit-sync setup")
    assert str(raised.value) == (
        "Another host command is running (parishkit-sync backup, process 100); "
        "only one runs at a time. If that process has ended, a call it left "
        f"is still ending. Find it with: sudo fuser -v {COMMAND}"
    )
    assert (second.fake.clock, second.fake.waits) == (START, 0)


def test_each_host_command_writes_its_note_over_the_one_before(fs):
    first = run(fs)
    first.locks.release(*first.locks.for_command("a much longer name " * 3))
    second = run(fs)
    second.locks.for_command(BACKUP)
    # The note is always NOTE_SIZE bytes: nothing of the longer one is left.
    note = fs.read(COMMAND)
    assert note == b"parishkit-sync backup, process 100".ljust(durable.NOTE_SIZE)
    with pytest.raises(LockRefused, match=r"\(parishkit-sync backup, process 100\)"):
        run(fs).locks.for_command("parishkit-sync setup")


@pytest.mark.parametrize(
    ("note", "named"),
    [
        (b"", "it has not said which yet"),
        (b"ab/" * 200, "ab/" * 26 + "ab... (128 characters)"),
        (b"evil\x1b[2J\xff", "evil\\x1b[2J\ufffd"),
    ],
    ids=["none yet", "too long", "unprintable"],
)
def test_a_note_is_shown_bounded_and_escaped(fs, note, named):
    fs.plant(COMMAND, note)
    other = run(fs).locks.take(COMMAND, True)
    with pytest.raises(LockRefused) as raised:
        run(fs).locks.for_command(BACKUP)
    assert f"running ({named}); only one" in str(raised.value)
    run(fs).locks.release(other)


def test_a_note_that_cannot_be_read_is_said_so(fs):
    other = run(fs).locks.take(COMMAND, True)
    # The refused host command's operations: open, try, then read the note.
    fs.failures[len(fs.operations) + 2] = OSError(errno.EIO, "I/O error")
    unread = r"running \(its note could not be read: I/O error\)"
    with pytest.raises(LockRefused, match=unread):
        run(fs).locks.for_command(BACKUP)
    run(fs).locks.release(other)


def test_a_note_that_cannot_be_written_never_stops_the_run(fs):
    tool = run(fs)
    # Operations: open the command lock, try it, then write its note.
    fs.failures[2] = OSError(errno.ENOSPC, "No space left on device")
    command, _ = tool.locks.for_command(BACKUP)
    assert command.path == COMMAND


@pytest.mark.parametrize(
    "installer",
    [
        lambda locks_: locks_.take(INTENT, True),
        lambda locks_: locks_.for_installer(),
        lambda locks_: locks_.take(DEPLOYMENT, True),
    ],
    ids=["about to start", "running", "deployment only"],
)
def test_a_host_command_never_queues_behind_the_installer(fs, installer):
    installer(run(fs).locks)
    tool = run(fs)
    opened = open_files(fs)
    with pytest.raises(LockRefused, match="installer or an update is running"):
        tool.locks.for_command(BACKUP)
    assert (tool.fake.clock, tool.fake.waits) == (START, 0)
    # Its own lock is let go: the next host command is not refused for it.
    assert open_files(fs) == opened
    assert free(fs, COMMAND)


def test_a_deployment_lock_held_alone_is_said_to_be_a_call_still_ending(fs):
    # A killed installer's holder keeps the deployment lock alone (its
    # intent lock went with it): no installer runs, and the refusal says
    # what may, and how to find it.
    run(fs).locks.take(DEPLOYMENT, True)
    with pytest.raises(LockRefused) as refused:
        run(fs).locks.for_command(BACKUP)
    assert "a call one left when it was killed is still ending" in str(refused.value)
    assert f"sudo fuser -v {DEPLOYMENT}" in str(refused.value)


# The holder's call (R-LCK-8, R-LCK-11).

LAUNCHER = ("/usr/bin/python3", "-IS", "/usr/local/sbin/parishkit-sync")


def podman(**settings):
    return Call("podman run", ("/usr/bin/podman", "run", "x"), 30, 5, **settings)


def test_a_held_call_gives_the_holder_the_deployment_lock_and_the_programs_call(fs):
    tool = run(fs)
    _, deployment = tool.locks.for_installer()
    program = podman(env=(("HOME", "/root"),), output=9)
    call = tool.locks.held(program, LAUNCHER, deployment)
    assert call.argv == (
        *LAUNCHER,
        locks.HOLD,
        "podman run",
        "30",
        "5",
        "/usr/bin/podman",
        "run",
        "x",
    )
    assert (call.limit, call.grace, call.env, call.output) == (30, 5, program.env, 9)
    assert call.locks == (deployment.fd,)
    # The holder reads the program's call back from its arguments.
    back = locks.holder_call(call.argv[len(LAUNCHER) :])
    assert back == Call("podman run", program.argv, 30.0, 5.0)
    # What it runs, read after the holder's arguments; a call that holds
    # nothing runs its own argv.
    assert locks.program(call) == program.argv
    assert locks.program(program) == program.argv


def test_a_host_commands_holder_keeps_its_command_lock_too(fs):
    # Killed outright, the host command's own lock stays with its holder,
    # so no second host command starts while its call may act (R-LCK-16).
    tool = run(fs)
    command, deployment = tool.locks.for_command(BACKUP)
    # The deployment lock at the holder's first descriptor, then the
    # command lock, whatever order they are passed in (the spec's 3, 4).
    for kept in ((command, deployment), (deployment, command)):
        call = tool.locks.held(podman(), LAUNCHER, *kept)
        assert call.locks == (deployment.fd, command.fd)


def test_an_updates_holder_keeps_the_server_wide_lock_too(fs):
    # HT-R-018 (Proposed): killed outright, an update leaves the
    # server-wide lock with its holder, beside the deployment lock (the
    # spec's 3, then 4), so no other product's run starts while its call
    # may act; never the intent lock.
    tool = run(fs)
    server = tool.locks.take(SERVER_LOCK, True)
    _, deployment = tool.locks.for_installer()
    for kept in ((server, deployment), (deployment, server)):
        call = tool.locks.held(podman(), LAUNCHER, *kept)
        assert call.locks == (deployment.fd, server.fd)


def test_only_the_deployment_and_one_more_lock_are_held_never_by_the_program(fs):
    tool = run(fs)
    server = tool.locks.take(SERVER_LOCK, True)
    intent, deployment = tool.locks.for_installer()
    command = tool.locks.take(COMMAND, True)
    for kept in (
        (),
        (intent,),
        (intent, deployment),
        (server,),
        (deployment, command, server),
    ):
        with pytest.raises(ValueError, match="keeps the deployment lock"):
            tool.locks.held(podman(), LAUNCHER, *kept)
    with pytest.raises(ValueError, match="gets no lock"):
        tool.locks.held(podman(locks=(deployment.fd,)), LAUNCHER, deployment)
    with pytest.raises(ValueError, match="locks must be"):
        tool.locks.held(podman(), LAUNCHER, deployment, deployment)


@pytest.mark.parametrize(
    "arguments",
    [
        (),
        ("run", "x", "1", "1", "/bin/true"),
        (locks.HOLD, "x", "1", "1"),
        (locks.HOLD, "x", "nan", "1", "/bin/true"),
        (locks.HOLD, "x", "inf", "1", "/bin/true"),
        (locks.HOLD, "x", "1", "0", "/bin/true"),
    ],
)
def test_a_holder_refuses_arguments_held_did_not_write(arguments):
    with pytest.raises(ValueError):
        locks.holder_call(arguments)


@pytest.mark.parametrize(
    "kept",
    [3, [3], (0,), (1,), (2,), (True,), ("3",), (9,), (5, 5), (4, 9), (3, 4, 6)],
)
def test_a_calls_locks_are_distinct_descriptors_from_3_up_not_its_output(kept):
    # At most two, too: a holder keeps the deployment lock and a host
    # command's own, so REPORT, above them, is always free.
    with pytest.raises(ValueError, match="locks must be"):
        podman(output=9, locks=kept)


# The spawn's file actions (R-LCK-11): the lock reaches its holder alone.

DUP2, CLOSE = os.POSIX_SPAWN_DUP2, os.POSIX_SPAWN_CLOSE


def to_held(actions):
    """The actions that put anything at descriptor HELD."""
    return [a for a in actions if a[0] == DUP2 and a[2] == syscalls.HELD]


@pytest.mark.parametrize("terminal", [False, True])
def test_a_call_without_a_lock_gets_nothing_at_the_holders_descriptor(terminal):
    call = podman(terminal=terminal) if terminal else podman(output=7)
    assert to_held(syscalls.file_actions(call)) == []
    assert all(a[0] != CLOSE for a in syscalls.file_actions(call))


def placed(actions, first=0):
    """Play spawn file actions from descriptor ``first`` on, as the child
    would see them: return {descriptor: what it was in the parent}, for
    every descriptor from 3 up an action leaves open."""
    table = {fd: fd for fd in range(first, 64)}
    for action in actions:
        if action[0] == DUP2:
            table[action[2]] = table[action[1]]
        elif action[0] == CLOSE:
            del table[action[1]]
    return table


@pytest.mark.parametrize("terminal", [False, True])
def test_a_holders_call_gets_its_lock_as_the_holders_descriptor(terminal):
    call = podman(locks=(8,), terminal=terminal)
    actions = syscalls.file_actions(call)
    # Parked above every descriptor named before the standard descriptors
    # are set, so the tool's standard error, for REPORT, is parked before
    # the output replaces it; placed after them, so an output at HELD is
    # already moved; then the parking descriptors are closed.
    assert actions[:2] == [(DUP2, 8, 9), (DUP2, 2, 10)]
    assert actions[-4:] == [
        (DUP2, 9, syscalls.HELD),
        (DUP2, 10, syscalls.REPORT),
        (CLOSE, 9),
        (CLOSE, 10),
    ]
    assert len(actions) == (6 if terminal else 9)


@pytest.mark.parametrize("terminal", [False, True])
def test_a_holder_reports_to_the_tools_standard_error_never_the_output(terminal):
    # The holder's own messages must not land in the call's output, which
    # the tool reads as the program's: the tool's standard error goes to
    # REPORT, taken before the call's output replaces the holder's own.
    call = podman(locks=(4,), terminal=terminal, output=None if terminal else 6)
    table = placed(syscalls.file_actions(call))
    assert table[syscalls.REPORT] == 2
    assert table[2] == (2 if terminal else 6)


@pytest.mark.parametrize(
    ("output", "kept"),
    [
        (None, (syscalls.HELD,)),
        (4, (syscalls.HELD,)),
        (3, (5, 4)),
        (None, (4, 3)),
        (None, (3, 4)),
        (9, (12, 3)),
        (7, (3, 4)),
    ],
    ids=[
        "at HELD",
        "output above",
        "output at HELD",
        "swapped",
        "in place",
        "far",
        "output just above",
    ],
)
def test_each_lock_reaches_its_place_whatever_sits_there(output, kept):
    actions = syscalls.file_actions(podman(output=output, locks=kept))
    table = placed(actions)
    places = range(syscalls.HELD, syscalls.HELD + len(kept))
    assert [table[fd] for fd in places] == list(kept)
    assert table[syscalls.REPORT] == 2
    # The output reaches standard output and error untouched by parking.
    if output is not None:
        assert table[1] == table[2] == output
    # A lock already in its place is copied away and back all the same,
    # since dup2 onto itself would leave it close-on-exec.
    assert all(any(a[0] == DUP2 and a[2] == fd for a in actions) for fd in places)
    # The parking descriptors are closed: nothing but the places is left
    # holding a lock (every other descriptor is close-on-exec).
    parked = [a[1] for a in actions if a[0] == CLOSE]
    assert len(parked) == len(kept) + 1
    assert min(parked) > max(*kept, *places, syscalls.REPORT, output or 0)


# A quiet call, and one run through a held descriptor (cosign's checks):
# standard output to /dev/null, standard error alone to the call's file,
# in that order; the held descriptor at PROGRAM once the standard ones are
# set; spawned by HELD_PROGRAM_PATH, its argv[0] kept.

OPEN = os.POSIX_SPAWN_OPEN
NULL_IN = (OPEN, 0, "/dev/null", os.O_RDONLY, 0)
NULL_OUT = (OPEN, 1, "/dev/null", os.O_WRONLY, 0)


def cosign(**settings):
    """A call of cosign, with ``settings``."""
    return Call("cosign", (str(EXAMPLE.cosign), "x"), 5, 1, **settings)


@pytest.mark.parametrize(
    ("settings", "actions"),
    [
        ({"output": 7}, [NULL_IN, (DUP2, 7, 1), (DUP2, 1, 2)]),
        ({"output": 7, "quiet": True}, [NULL_IN, NULL_OUT, (DUP2, 7, 2)]),
        ({"quiet": True}, [NULL_IN, NULL_OUT, (DUP2, 1, 2)]),
        (
            {"output": 7, "program_fd": 9},
            [NULL_IN, (DUP2, 7, 1), (DUP2, 1, 2), (DUP2, 9, 3)],
        ),
        (
            {"output": 3, "quiet": True, "program_fd": 9},
            [NULL_IN, NULL_OUT, (DUP2, 3, 2), (DUP2, 9, 3)],
        ),
    ],
    ids=["neither", "quiet", "quiet to null", "held", "both, the output at 3"],
)
def test_a_quiet_or_held_descriptor_calls_file_actions(settings, actions):
    assert syscalls.file_actions(cosign(**settings)) == actions


def test_a_call_through_a_held_descriptor_is_spawned_by_it_its_argv_kept():
    assert syscalls.PROGRAM == 3
    assert syscalls.spawn_path(cosign(program_fd=9)) == "/proc/self/fd/3"
    assert syscalls.spawn_path(cosign(quiet=True)) == cosign().argv[0]


@pytest.mark.parametrize("program", [podman(quiet=True), cosign(program_fd=9)])
def test_a_holders_program_is_neither_quiet_nor_run_through_a_descriptor(fs, program):
    tool = run(fs)
    _, deployment = tool.locks.for_installer()
    with pytest.raises(ValueError, match="neither quiet nor run"):
        tool.locks.held(program, LAUNCHER, deployment)


def test_a_silent_call_stays_silent_under_its_holder(fs):
    # Its output is /dev/null's, so no amount of it stops the call.
    tool = run(fs)
    _, deployment = tool.locks.for_installer()
    held = tool.locks.held(podman(silent=True), LAUNCHER, deployment)
    assert (held.silent, held.output) == (True, None)
    assert not tool.locks.held(podman(), LAUNCHER, deployment).silent


# The decision (R-LCK-8): every KILL of a held call goes to the holder's
# group, on every path, timeouts included; nothing goes to the holder alone.


@dataclass
class Recording(Fake):
    """test_supervise's fake, recording any signal to one child alone."""

    def signal_child(self, child, signum):
        self.events.append(("signal_child", child.pid, signum))


def held_call(fs):
    """A held call of ``podman run``, with its deployment lock."""
    tool = run(fs)
    _, deployment = tool.locks.for_command(BACKUP)
    return tool.locks.held(podman(), LAUNCHER, deployment)


def interrupted(fake):
    fake.program(Process())
    fake.signals_at.append((START + 2, signal.SIGINT))


@pytest.mark.parametrize(
    ("setup", "stopped", "raised"),
    [
        (lambda fake: fake.program(Process(runs_for=1)), False, None),
        (lambda fake: fake.program(Process()), True, None),
        (lambda fake: fake.program(Process(on_term=False)), True, None),
        (lambda fake: fake.program(Process(runs_for=1), Process()), True, None),
        (lambda fake: fake.program(Process(), Process(on_term=False)), True, None),
        (interrupted, True, Interrupted),
        (lambda fake: setattr(fake, "unwatched", True), True, supervise.Unwatched),
        (
            lambda fake: setattr(fake, "fail_ended_once", OSError("/proc")),
            True,
            OSError,
        ),
    ],
    ids=[
        "ends in time",
        "timeout",
        "timeout, TERM ignored",
        "members left",
        "timeout, member ignores TERM",
        "interrupt",
        "no pidfd",
        "an error",
    ],
)
def test_every_kill_of_a_held_call_goes_to_the_holders_group(
    fs, setup, stopped, raised
):
    fake = Recording()
    setup(fake)
    tool = supervise.Supervisor(fake, lambda text: None, held=())
    tool.prepare()
    call = held_call(fs)
    if raised is None:
        tool.run(call)
    else:
        with pytest.raises(raised):
            tool.run(call)
    holder = tool.children[0].pid
    sent = fake.signals()
    assert fake.kinds("signal_child") == []
    assert {pgid for pgid, _, _ in sent} <= {holder}
    kills = [signum for _, signum, _ in sent if signum == KILL]
    assert kills == ([KILL] if stopped else [])
    assert fake.kinds("reap") == [("reap", holder, fake.clock)]


def test_a_held_terminal_calls_ctrl_c_is_the_runs_interrupt(fs):
    # The holder ends by its program's SIGINT (see the holder's tests),
    # so the tool reads it as an unheld terminal call's (R-PROC-2).
    fake = Recording()
    fake.program(Process(runs_for=1, status=-signal.SIGINT))
    tool = supervise.Supervisor(fake, lambda text: None, held=())
    tool.prepare()
    mine = run(fs)
    _, deployment = mine.locks.for_installer()
    call = mine.locks.held(podman(terminal=True), LAUNCHER, deployment)
    with pytest.raises(Interrupted) as raised:
        tool.run(call)
    assert raised.value.signum == signal.SIGINT
    assert tool.exit_status() == 130


# The holder (R-LCK-8, R-LCK-9): its program, its limit when the tool is
# gone, and the lock kept until nothing it started runs.

HOLDER = 300  # the holder's PID and group

# The most waits any holder here may take: the longest test is a 100 s
# program at a poll of 0.1 s. Past it, the holder would never end.
MOST_WAITS = 10_000


class Spinning(BaseException):
    """A holder that never ends. Not an ``Exception``: the holder keeps
    waiting through those of its own machine (by design, R-LCK-8), so
    only this stops the test, failing it rather than hanging the run."""


PROGRAM = 301


@dataclass
class HolderFake(supervise.Syscalls):
    """The holder's machine: one program in the holder's group, the
    members it started, a fake clock, signals to the program's pidfd."""

    program: Process = field(default_factory=lambda: Process(runs_for=1))
    members: list = field(default_factory=list)
    pidfd: bool = True
    signals_at: list = field(default_factory=list)
    fail_ended_once: Exception | None = None
    fail_kill: bool = False
    fail_others: list = field(default_factory=list)
    unsure: int = 0
    fail_wait: list = field(default_factory=list)
    clock: float = START
    events: list = field(default_factory=list)
    handler: object = None
    reaped: bool = False
    waits: int = 0
    reports: list = field(default_factory=list)
    ended_by_at: float | None = None
    # The sizes the call's output jumps to, each (seconds after the start,
    # size), and each descriptor and time the holder looked at it.
    output_jumps: list = field(default_factory=list)
    sizes: list = field(default_factory=list)
    # What each inherited descriptor holds, as ``inherited_lock`` answers:
    # (its fstat, its own flocks); any other descriptor is closed.
    inherited: dict = field(default_factory=dict)

    def inherited_lock(self, fd):
        self.events.append(("inherited_lock", fd))
        if fd not in self.inherited:
            raise OSError(errno.EBADF, os.strerror(errno.EBADF))
        return self.inherited[fd]

    def prepare(self, handler):
        self.events.append(("prepare",))
        self.handler = handler

    def output_size(self, fd):
        self.sizes.append((fd, self.clock))
        since = self.clock - START
        return max([0, *(size for at, size in self.output_jumps if at <= since)])

    def spawn_member(self, call, environment):
        self.events.append(("spawn_member", call.argv, environment))
        return PROGRAM, f"pidfd:{PROGRAM}" if self.pidfd else None

    def _settle(self):
        for process in (self.program, *self.members):
            due = (
                process.runs_for is not None and self.clock >= START + process.runs_for
            )
            if process.ended is None and due:
                process.ended = process.status

    def wait(self, children, deadline):
        """Move the clock to the first of: the program's end (if watched),
        a signal to the holder, the deadline."""
        self.waits += 1
        if self.waits >= MOST_WAITS:
            raise Spinning(f"the holder waited {self.waits} times: it never ends")
        if self.fail_wait and not children:
            # A wait of the group wait fails, but the clock moves on, so a
            # holder that keeps looking still sees its members end.
            self.clock += supervise.POLL
            self._settle()
            raise self.fail_wait.pop(0)
        assert deadline < float("inf")
        wakes = [deadline, *(when for when, _ in self.signals_at)]
        if children and self.program.runs_for is not None:
            wakes.append(START + self.program.runs_for)
        self.clock = max(self.clock, min(wakes))
        for when, signum in list(self.signals_at):
            if when <= self.clock:
                self.signals_at.remove((when, signum))
                self.handler(signum)
        self._settle()

    def ended(self, child):
        if self.fail_ended_once is not None:
            error, self.fail_ended_once = self.fail_ended_once, None
            raise error
        self._settle()
        return self.program.ended

    def reap(self, child):
        assert self.program.ended is not None, "reaping a running program blocks"
        self.reaped = True
        self.events.append(("reap", self.clock))
        return self.program.ended

    def signal_child(self, child, signum):
        self.events.append(("signal_child", signum, self.clock))
        if not self.pidfd or self.reaped:
            raise Refused("no pidfd")
        if self.fail_kill and signum == KILL:
            raise OSError(errno.EPERM, "Operation not permitted")
        program = self.program
        if program.ended is None:
            if signum == TERM and program.on_term:
                program.ended = -TERM
            elif signum == KILL and program.on_kill:
                program.ended = -KILL

    def others_running(self):
        """The program, until it has ended, and its members (a zombie does
        not run); ``unsure`` looks that can't tell (None) first."""
        if self.fail_others:
            raise self.fail_others.pop(0)
        if self.unsure:
            self.unsure -= 1
            return None
        self._settle()
        return any(p.ended is None for p in (self.program, *self.members))

    def end_by(self, signum):
        self.ended_by_at = self.clock
        self.events.append(("end_by", signum))

    def killpg(self, pgid, signum):
        self.events.append(("killpg", pgid, signum))

    def getpid(self):
        return HOLDER

    def getpgrp(self):
        return HOLDER

    def now(self):
        return self.clock

    def sent(self):
        return [event[1:] for event in self.events if event[0] == "signal_child"]


def fake_reports(fake):
    """What the holder over ``fake`` reported, as one text."""
    return "\n".join(fake.reports)


# The holder's own environment, as its entry point reads it.
HOLDER_ENVIRONMENT = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}


def hold(fake, limit=5, grace=2):
    """Run the holder over ``fake``; return its exit status and reports."""
    reports = fake.reports
    holder = locks.Holder(fake, reports.append, HOLDER_ENVIRONMENT)
    status = holder.run(Call("podman run", ("/usr/bin/podman", "run"), limit, grace))
    # The holder never signals a group, its own or any other.
    assert [e for e in fake.events if e[0] == "killpg"] == []
    return status, reports, holder


def test_the_holder_starts_its_program_once_it_counts_signals():
    fake = HolderFake(program=Process(runs_for=1, status=3))
    status, reports, _ = hold(fake)
    assert status == 3
    assert [e[0] for e in fake.events] == ["prepare", "spawn_member", "reap"]
    assert (fake.sent(), reports) == ([], [])
    # With the environment its entry point read, which the tool built for
    # the program (R-PROC-21): syscalls never reads it itself.
    assert fake.events[1][2] is HOLDER_ENVIRONMENT


def test_a_program_ended_by_a_signal_is_128_plus_it():
    fake = HolderFake(program=Process(runs_for=1, status=-KILL))
    assert hold(fake)[0] == 128 + KILL


def test_the_holder_keeps_the_limit_when_the_tool_is_gone():
    # The program outlives its limit and the tool never stops it: the
    # holder sends TERM and CONT to it at the limit (R-LCK-9).
    fake = HolderFake(program=Process())
    status, reports, _ = hold(fake)
    assert status == 128 + TERM
    assert fake.sent() == [(TERM, START + 5), (CONT, START + 5)]
    assert reports == [
        "podman run did not finish within its limit (5.0 s); after 5.0 s its "
        "lock holder stops it too, in case its tool has gone"
    ]


def test_a_holder_modes_messages_are_scrubbed_of_the_products_secrets():
    # #3538: flow.hold's refusal on standard error and its holder's
    # reports at REPORT are the only scrubbing of what they name.
    code = secret()

    def refuse(arguments, syscalls, store):
        raise ValueError(f"{output.shown(code)} is not a program it holds")

    errors, stream = io.StringIO(), io.StringIO()
    status = flow.hold(
        "x hold", refuse, [], HolderFake(), None, {}, None, errors, secrets=SECRETS
    )
    assert status == flow.USAGE_STATUS
    assert f"refuses: {SECRETS.removed} is not" in errors.getvalue()
    call = Call(f"run {code}", ("/usr/bin/podman", "run"), 5, 2)
    fake = HolderFake(program=Process())
    status = flow.hold(
        "x hold",
        lambda *_: call,
        [],
        fake,
        None,
        HOLDER_ENVIRONMENT,
        lambda: stream,
        secrets=SECRETS,
    )
    assert status == 128 + TERM
    assert stream.getvalue().startswith(f"run {SECRETS.removed} did not finish")
    assert code not in errors.getvalue() + stream.getvalue()


def test_the_holder_sends_kill_a_grace_after_term():
    fake = HolderFake(program=Process(on_term=False))
    assert hold(fake)[0] == 128 + KILL
    assert fake.sent() == [(TERM, START + 5), (CONT, START + 5), (KILL, START + 7)]


PAST = supervise.OUTPUT_LIMIT + 1


def test_the_holder_stops_a_program_past_the_output_limit_with_no_grace():
    # The tool is gone (it was killed outright); the program writes past
    # the limit at 1 s, long before its own limit (5 s): the holder, which
    # looks at its standard output a poll apart, says so and sends TERM,
    # CONT and KILL at once, with no grace between (R-PROC-22).
    fake = HolderFake(program=Process(on_term=False), output_jumps=[(1.0, PAST)])
    status, reports, _ = hold(fake)
    assert status == 128 + KILL
    (term, cont, kill) = fake.sent()
    assert term == (TERM, kill[1]) and cont == (CONT, kill[1]) and kill[0] == KILL
    assert START + 1 <= kill[1] <= START + 1 + supervise.POLL + 1e-9
    assert reports == [
        f"podman run wrote more than 4 MiB of output; after {kill[1] - START:.1f} s "
        "its lock holder stops it, in case its tool has gone"
    ]
    # Its standard output, which its program shares, and nothing else.
    assert {fd for fd, _ in fake.sizes} == {locks.OUTPUT} == {1}


def test_the_holder_watches_the_output_a_poll_apart_until_the_program_ends():
    fake = HolderFake(program=Process(runs_for=2), output_jumps=[(1.0, 1 << 20)])
    assert hold(fake)[0] == 0
    assert fake.sent() == []
    times = [clock for _, clock in fake.sizes]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert times[-1] >= START + 1.9 and max(gaps) <= supervise.POLL + 1e-9


def test_the_holder_cuts_its_grace_short_for_output_past_the_limit():
    # TERM at the limit (5 s) is ignored; at 6 s the output passes the
    # limit: KILL then, not at the 10 s grace's end (15 s).
    fake = HolderFake(program=Process(on_term=False), output_jumps=[(6.0, PAST)])
    status, reports, _ = hold(fake, grace=10)
    assert status == 128 + KILL
    assert fake.sent()[:2] == [(TERM, START + 5), (CONT, START + 5)]
    (kill,) = fake.sent()[2:]
    assert kill[0] == KILL and START + 6 <= kill[1] <= START + 6 + supervise.POLL + 1e-9
    assert len(reports) == 2 and "wrote more than 4 MiB" in reports[1]


# Holder mode's proof that a tool's spawn started it (check_inherited):
# each inherited descriptor holds its lock file, by flock, itself.

EXPECTED = (
    (syscalls.HELD, DEPLOYMENT, False),
    (syscalls.HELD + 1, COMMAND, True),
)


def holding(fs, files=EXAMPLE.locks, **changes):
    """A HolderFake whose descriptors 3 and 4 hold the deployment lock
    shared and the host-command lock exclusively, as a host command's
    holder inherits them, over lock files (``files``) a run made on
    ``fs``; and the store that reads those files. ``changes`` replaces a
    descriptor's answer."""
    tool = run(fs, files)
    held = tool.locks.for_command(BACKUP)
    store = durable.Durable(fs, Tokens(), Clock())
    fake = HolderFake()
    expected = (
        (syscalls.HELD, files.deployment, False),
        (syscalls.HELD + 1, files.command, True),
    )
    for fd, path, exclusive in expected:
        kind = "exclusive" if exclusive else "shared"
        fake.inherited[fd] = (store.lstat(path), frozenset({kind}))
    fake.inherited.update(changes)
    tool.locks.release(*held)
    return fake, store


def test_a_holder_with_its_tools_locks_passes(fs):
    fake, store = holding(fs)
    locks.check_inherited(fake, store, EXPECTED)
    assert fake.events == [("inherited_lock", 3), ("inherited_lock", 4)]


def stat_like(found, **fields):
    """A stat result like ``found`` with ``fields`` changed."""
    names = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid")
    values = [fields.get(name, getattr(found, name)) for name in names]
    return os.stat_result((*values, found.st_size, 0, 0, 0))


def changed(fs, fd, **fields):
    """A descriptor's answer with its stat changed (``fields``) or its
    locks (``kinds``)."""
    found, kinds = holding(fs)[0].inherited[fd]
    kinds = fields.pop("kinds", kinds)
    return {fd: (stat_like(found, **fields), frozenset(kinds))}


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        # Started directly, through sudo: nothing at 3 or 4.
        (lambda fs: {3: None}, "descriptor 3 is not an open lock (Bad file"),
        (lambda fs: {4: None}, "descriptor 4 is not an open lock (Bad file"),
        # Another file: another inode, or another device.
        (lambda fs: changed(fs, 3, st_ino=999), "descriptor 3 is not /run/"),
        (lambda fs: changed(fs, 4, st_dev=7), "descriptor 4 is not /run/"),
        # The right file, but not a lock file as the tools make one.
        (lambda fs: changed(fs, 3, st_mode=0o100644), "is not a lock file"),
        (lambda fs: changed(fs, 3, st_uid=1000), "is not a lock file"),
        (lambda fs: changed(fs, 3, st_gid=1000), "is not a lock file"),
        (lambda fs: changed(fs, 3, st_nlink=2), "is not a lock file"),
        (lambda fs: changed(fs, 3, st_mode=0o010600), "is not a lock file"),
        # Open, but not locked through this descriptor (another process may
        # hold it), or in another mode, or both.
        (lambda fs: changed(fs, 3, kinds=()), "does not hold /run/"),
        (lambda fs: changed(fs, 4, kinds=()), "does not hold /run/"),
        (lambda fs: changed(fs, 3, kinds=("exclusive",)), "(shared)"),
        (lambda fs: changed(fs, 4, kinds=("shared",)), "(exclusive)"),
        (lambda fs: changed(fs, 3, kinds=("shared", "exclusive")), "(shared)"),
    ],
)
def test_a_holder_without_its_tools_locks_is_refused(fs, answer, said):
    fake, store = holding(fs)
    for fd, value in answer(fs).items():
        if value is None:
            del fake.inherited[fd]
        else:
            fake.inherited[fd] = value
    with pytest.raises(locks.NotHeld, match=re.escape(said)):
        locks.check_inherited(fake, store, EXPECTED)


def test_a_holder_whose_lock_file_is_gone_is_refused(fs):
    fake, _ = holding(fs)
    empty = FakeFilesystem()
    empty.plant_dir(RUN)
    store = durable.Durable(empty, Tokens(), Clock())
    with pytest.raises(locks.NotHeld, match="could not be read"):
        locks.check_inherited(fake, store, EXPECTED)


@pytest.mark.parametrize(
    ("fdinfo", "kinds"),
    [
        (b"pos:\t0\nflags:\t02100002\nmnt_id:\t30\nino:\t42\n", set()),
        (b"lock:\t1: FLOCK  ADVISORY  WRITE 812 00:1a:42 0 EOF\n", {"exclusive"}),
        (b"pos:\t0\nlock:\t1: FLOCK  ADVISORY  WRITE 1 00:1a:4 0 EOF\n", {"exclusive"}),
        (b"lock:\t1: FLOCK  ADVISORY  READ 812 00:1a:42 0 EOF\n", {"shared"}),
        # Record locks are not flock's; a lone "lock:" is nothing.
        (b"lock:\t1: POSIX  ADVISORY  WRITE 812 00:1a:42 0 EOF\n", set()),
        (b"lock:\t1: OFDLCK ADVISORY  READ -1 00:1a:42 0 EOF\n", set()),
        (b"lock:\n", set()),
        (b"lock:\t1: FLOCK  ADVISORY\n", set()),
        (b"lock:\t1: FLOCK  ADVISORY  UNLCK 812 00:1a:42 0 EOF\n", set()),
    ],
)
def test_an_fdinfos_lock_lines_name_its_flocks(fdinfo, kinds):
    assert syscalls.flocks(fdinfo) == kinds


def test_the_holder_ends_only_once_nothing_the_program_started_runs():
    fake = HolderFake(program=Process(runs_for=1), members=[Process(runs_for=30)])
    status, reports, _ = hold(fake)
    assert status == 0
    # Its program is reaped at once; the holder, and so the lock, stays
    # until the member has ended, seen within a poll, and says why, once.
    assert fake.events[-1] == ("reap", START + 1)
    assert START + 30 <= fake.clock <= START + 30 + supervise.POLL
    assert reports == [
        "podman run, or something it started, still runs; its lock holder "
        "keeps the lock until nothing does"
    ]


def test_a_failure_to_look_at_the_group_counts_as_something_running():
    fake = HolderFake(fail_others=[OSError("/proc")] * 3)
    status, reports, _ = hold(fake)
    assert status == 0
    # Three failed looks, a poll apart, then a look that finds nothing.
    assert fake.clock == pytest.approx(START + 1 + 3 * supervise.POLL)
    assert reports == [
        "its lock holder could not see whether anything podman run started "
        "still runs (/proc); it keeps the lock and looks again"
    ]


def test_a_look_that_cannot_tell_is_taken_again_saying_nothing():
    # A process ended while the holder looked, so the look may have missed
    # one its member had just started: it looks again a poll later.
    fake = HolderFake(unsure=3)
    status, reports, _ = hold(fake)
    assert status == 0
    assert fake.clock == pytest.approx(START + 1 + 3 * supervise.POLL)
    assert reports == []


def test_a_wait_that_fails_is_said_once_and_the_holder_looks_again():
    fake = HolderFake(
        members=[Process(runs_for=2)], fail_wait=[OSError("selector")] * 3
    )
    status, reports, _ = hold(fake)
    assert status == 0
    assert fake.clock >= START + 2
    waits = [text for text in reports if "could not wait" in text]
    assert waits == [
        "its lock holder could not wait to look again at what podman run "
        "started (selector); it keeps the lock"
    ]


def test_a_program_it_cannot_signal_keeps_the_lock_until_it_ends():
    fake = HolderFake(program=Process(runs_for=100), pidfd=False)
    status, reports, _ = hold(fake)
    assert status == 0
    assert fake.clock == START + 100
    assert fake.sent() == [(TERM, START + 5)]
    assert reports[-1] == (
        "podman run could not be stopped (no pidfd); the lock is kept until it ends"
    )


# The real look at the holder's group, over /proc as a test gives it: a
# scan lists /proc, then reads each process, so a member can make a
# process after the listing and end before it is read (R-LCK-8).

HOLDER_PID, GROUP, OTHER = 50, 50, 7


def scanned(processes, ended=(), threads=None, threads_ended=()):
    """``group_scan`` of GROUP over a /proc that lists ``processes``
    ({pid: (state, pgid)}), those in ``ended`` gone by the time they are
    read. ``threads`` gives a process's threads' states ({pid: [state,
    ...]}; its own state alone if not given), and ``threads_ended`` the
    processes whose threads have gone by the time they are read."""
    threads = threads or {}

    def listdir(path):
        if path == "/proc":
            return [str(pid) for pid in processes] + ["self", "stat"]
        pid = int(path.split("/")[2])
        if pid in threads_ended:
            raise FileNotFoundError(errno.ENOENT, "No such file", path)
        found = threads.get(pid, [processes[pid][0]])
        return [str(pid + index) for index in range(len(found))]

    def read(name):
        pid, *task = name.split("/")
        if int(pid) in ended:
            raise FileNotFoundError(errno.ENOENT, "No such file", name)
        state, pgid = processes[int(pid)]
        if task:
            found = threads.get(int(pid), [state])
            state = found[int(task[1]) - int(pid)]
        return [state.encode(), b"1", str(pgid).encode()]

    return syscalls.group_scan(GROUP, listdir=listdir, read=read)


def test_a_look_that_finds_a_member_running_says_so():
    scan = scanned({HOLDER_PID: ("S", GROUP), 51: ("R", GROUP), OTHER: ("S", 1)})
    assert scan == ([(HOLDER_PID, "S"), (51, "R")], True)
    assert syscalls.look_at_group(scan, HOLDER_PID, frozenset())[0] is True


def test_an_empty_look_is_only_an_answer_when_it_can_tell():
    # Nothing else in the group, nothing ended while read: empty.
    scan = scanned({HOLDER_PID: ("S", GROUP), OTHER: ("S", 1)})
    assert syscalls.look_at_group(scan, HOLDER_PID, frozenset()) == (
        False,
        frozenset(),
    )


@pytest.mark.parametrize(
    "ended",
    [
        # The member made a process after the listing, then ended and was
        # reaped before it was read: its stat is gone.
        {51: ("S", GROUP)},
        # Or it is a zombie its parent has yet to reap.
        {51: ("Z", GROUP)},
    ],
    ids=["reaped", "zombie"],
)
def test_a_member_that_ended_while_looked_at_makes_the_look_unsure(ended):
    pid, (state, _) = next(iter(ended.items()))
    gone = (pid,) if state != "Z" else ()
    scan = scanned({HOLDER_PID: ("S", GROUP), **ended}, ended=gone)
    # Its child, made after the listing, is in no scan: only the look
    # after, a poll later, finds it, so this one may not say "empty".
    answer, zombies = syscalls.look_at_group(scan, HOLDER_PID, frozenset())
    assert answer is None
    # The child, alive, is in the next listing: running.
    later = scanned({HOLDER_PID: ("S", GROUP), **ended, 52: ("S", GROUP)}, gone)
    assert syscalls.look_at_group(later, HOLDER_PID, zombies)[0] is True


def test_a_member_whose_main_thread_ended_runs_while_another_thread_does():
    # Its main thread gone, a process shows as a zombie while its other
    # threads still run, and act: it is running, given a live thread's
    # state, so the holder keeps the lock (R-LCK-8) and the group is not
    # empty (R-PROC-6).
    processes = {HOLDER_PID: ("S", GROUP), 51: ("Z", GROUP)}
    scan = scanned(processes, threads={51: ["Z", "S"]})
    assert scan == ([(HOLDER_PID, "S"), (51, "S")], True)
    assert syscalls.look_at_group(scan, HOLDER_PID, frozenset())[0] is True
    # Once every thread has ended it is a zombie like any other.
    gone = scanned(processes, threads={51: ["Z", "Z"]})
    assert gone == ([(HOLDER_PID, "S"), (51, "Z")], True)


def test_a_member_whose_threads_end_while_read_makes_the_look_unsure():
    # Its last thread may have made a process after the listing.
    processes = {HOLDER_PID: ("S", GROUP), 51: ("Z", GROUP)}
    scan = scanned(processes, threads_ended=(51,))
    assert scan == ([(HOLDER_PID, "S")], False)
    assert syscalls.look_at_group(scan, HOLDER_PID, frozenset())[0] is None


def test_any_process_that_ends_while_looked_at_makes_the_look_unsure():
    # Its group can't be read once it has gone, so any counts.
    scan = scanned({HOLDER_PID: ("S", GROUP), OTHER: ("S", 1)}, ended=(OTHER,))
    assert scan[1] is False
    assert syscalls.look_at_group(scan, HOLDER_PID, frozenset())[0] is None


def test_a_zombie_that_stays_holds_the_answer_back_one_look_only():
    # A program its holder could not reap stays a zombie: once it was one
    # at the look before, anything it made is in this look's listing.
    scan = scanned({HOLDER_PID: ("S", GROUP), 51: ("Z", GROUP)})
    first, zombies = syscalls.look_at_group(scan, HOLDER_PID, frozenset())
    assert (first, zombies) == (None, frozenset({51}))
    assert syscalls.look_at_group(scan, HOLDER_PID, zombies) == (False, zombies)
    # A new zombie beside it holds it back again.
    more = scanned({HOLDER_PID: ("S", GROUP), 51: ("Z", GROUP), 53: ("Z", GROUP)})
    assert syscalls.look_at_group(more, HOLDER_PID, zombies)[0] is None


def test_the_real_look_keeps_the_zombies_it_saw_for_the_next(monkeypatch):
    # Syscalls.others_running carries each look's zombies to the next; a
    # zombie that stays is then no reason to look again.
    me = os.getpid()
    scans = [([(me, "S"), (51, "Z")], True)] * 2
    monkeypatch.setattr(syscalls, "group_scan", lambda pgid: scans.pop(0))
    real = syscalls.Syscalls()
    assert [real.others_running(), real.others_running()] == [None, False]


@pytest.mark.parametrize(
    ("states", "running"),
    [([], False), (["Z", "X"], False), (["Z", "S"], True), (["R"], True)],
)
def test_the_unheld_group_check_counts_only_what_has_not_ended(
    monkeypatch, states, running
):
    # R-PROC-6's check reads the same scan: a zombie whose threads have all
    # ended is no reason to stop a group; one with a live thread shows as
    # running already (group_scan), as any live member does.
    monkeypatch.setattr(syscalls, "group_states", lambda pgid: states)
    child = Child(51, None, Call("podman run", ("/usr/bin/podman",), 5, 2), START)
    assert syscalls.Syscalls().running(child) is running


def test_a_stat_that_fails_otherwise_is_an_error():
    def read(name):
        raise PermissionError(errno.EACCES, "Permission denied", name)

    with pytest.raises(PermissionError):
        syscalls.group_scan(GROUP, listdir=lambda _: ["9"], read=read)


def test_signals_to_the_holder_are_only_counted():
    # The tool's TERM reaches the program too, through the group; the
    # holder itself acts on none (R-PROC-9).
    fake = HolderFake(
        program=Process(runs_for=3, status=4), signals_at=[(START + 1, TERM)]
    )
    status, _, holder = hold(fake)
    assert status == 4
    assert fake.sent() == []
    assert (holder.interrupts.first, holder.interrupts.count) == (TERM, 1)


def test_an_error_stops_the_program_before_the_holder_lets_go():
    fake = HolderFake(program=Process(), fail_ended_once=OSError("/proc"))
    with pytest.raises(OSError, match="/proc"):
        hold(fake)
    assert fake.sent() == [(KILL, START)]
    assert fake.clock == START


@pytest.mark.parametrize(
    ("setting", "said"),
    [
        (dict(pidfd=False), "no pidfd"),
        (dict(fail_kill=True), "[Errno 1] Operation not permitted"),
    ],
    ids=["no pidfd", "kill fails"],
)
def test_an_error_keeps_the_lock_until_a_program_it_cannot_stop_ends(setting, said):
    # R-LCK-8: the holder's own error ends it only once the program,
    # which it could not stop, has ended by itself.
    fake = HolderFake(
        program=Process(runs_for=50), fail_ended_once=OSError("/proc"), **setting
    )
    with pytest.raises(OSError, match="/proc"):
        hold(fake)
    assert fake.sent() == [(KILL, START)]
    assert START + 50 <= fake.clock <= START + 50 + supervise.POLL
    assert f"podman run could not be sent KILL ({said}); if it has not ended" in (
        fake_reports(fake)
    )


def test_an_error_waits_for_what_the_program_started():
    fake = HolderFake(
        program=Process(), members=[Process(runs_for=30)], fail_ended_once=OSError()
    )
    with pytest.raises(OSError):
        hold(fake)
    assert fake.sent() == [(KILL, START)]
    assert START + 30 <= fake.clock <= START + 30 + supervise.POLL


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP])
def test_a_program_ended_by_ctrl_c_or_a_hang_up_ends_its_holder_so(signum):
    # So the tool reads a held terminal call's end as an unheld one's
    # (R-PROC-2); the exit status is only if that did not end it.
    fake = HolderFake(program=Process(runs_for=1, status=-signum))
    assert hold(fake)[0] == 128 + signum
    assert fake.events[-1] == ("end_by", signum)


def test_a_program_ended_by_ctrl_c_is_passed_on_only_once_its_group_is_empty():
    # The holder's own end lets the lock go, so it waits for what the
    # program started first, as on every other way out (R-LCK-8).
    fake = HolderFake(
        program=Process(runs_for=1, status=-signal.SIGINT),
        members=[Process(runs_for=30)],
    )
    hold(fake)
    assert fake.events[-1] == ("end_by", signal.SIGINT)
    assert fake.ended_by_at >= START + 30


@pytest.mark.parametrize("signum", [signal.SIGQUIT, TERM, KILL])
def test_a_program_ended_by_another_signal_is_only_an_exit_status(signum):
    fake = HolderFake(program=Process(runs_for=1, status=-signum))
    assert hold(fake)[0] == 128 + signum
    assert "end_by" not in [event[0] for event in fake.events]


def test_a_report_that_fails_never_ends_the_holder():
    fake = HolderFake(program=Process())

    def failing(text):
        raise OSError(28, "No space left on device")

    holder = locks.Holder(fake, failing, HOLDER_ENVIRONMENT)
    assert holder.run(Call("x", ("/bin/x",), 5, 2)) == 128 + TERM


# The interruptible pause the lock waits use (R-PROC-2).


def test_a_pause_waits_until_its_end_or_a_signal():
    fake = Fake()
    tool = supervise.Supervisor(fake, lambda text: None, held=())
    with pytest.raises(RuntimeError, match="prepare"):
        tool.pause(START + 1)
    tool.prepare()
    tool.pause(START + 1)
    assert fake.clock == START + 1
    fake.signals_at = [(START + 2, signal.SIGHUP)]
    with pytest.raises(Interrupted):
        tool.pause(START + 5)
    assert fake.clock == START + 2
    # Once interrupted, a pause waits no more; in cleanup signals only count.
    with pytest.raises(Interrupted):
        tool.pause(START + 5)
    assert fake.clock == START + 2
    tool.cleanup([lambda: tool.pause(START + 4)])
    assert fake.clock == START + 4
