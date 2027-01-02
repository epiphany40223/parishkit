"""locks and the lock holder against real locks, processes and signals
(tier P).

Real ``flock`` locks on real lock files (made root's, so these run as
root, as their CI job's container does), the installer's and a host
command's takes, and the lock holder proved by killing its tool outright
mid-call: the lock stays held, through the holder, until the program has
ended (R-LCK-8, R-LCK-9), and neither the program nor any other child
ever gets a lock (R-LCK-11). Every tool and holder a test starts runs the
harness first, so their own signals are held to it too.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import contextlib  # noqa: E402
import errno  # noqa: E402
import faulthandler  # noqa: E402
import fcntl  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import durable, locks, syscalls  # noqa: E402
from parishkit.hosttools.host import Disk, Host  # noqa: E402
from parishkit.hosttools.supervise import (  # noqa: E402
    OUTPUT_LIMIT,
    Call,
    Child,
    Interrupted,
)
from parishkit.sync.host import paths  # noqa: E402

from .harness import HARNESS  # noqa: E402
from .test_syscalls import (  # noqa: E402
    SOURCE,
    TOOL_ENV,
    group_empty,
    read,
    tool,
    wait_for_end,
)

BACKUP = "parishkit-sync backup"


@pytest.fixture
def files(tmp_path):
    """The three locks, in a scratch directory."""
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    where = PurePosixPath(tmp_path)
    return locks.Files(
        where / "install.lock", where / "install.intent", where / "command.lock"
    )


def lockset(machine, files, **settings):
    """Locks over the real adapter, the machine's Supervisor and ``files``."""
    supervisor, reports = machine
    disk = durable.Durable(Disk(), lambda: "0" * 16, time.monotonic)
    return locks.Locks(disk, supervisor, reports.append, files=files, **settings)


def conflicts(path, exclusive=True):
    """Whether another open file would find ``path`` locked now."""
    fd = os.open(path, os.O_RDONLY)
    kind = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    try:
        fcntl.flock(fd, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


# How long a test waits for something a child does (#2225, task 5.5):
# a failure guard only, since every wait polls for its condition and
# returns as soon as it holds. The slowest is a holder's grace of 1 s
# after its limit, once the test lets the limit pass; 20 s leaves room
# for a loaded CI runner, and is only reached when the test fails.
EVENTUALLY = 20


def eventually(check, seconds=EVENTUALLY, what="the condition"):
    """Wait, bounded, until ``check()`` is true."""
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, f"{what} never came"
        time.sleep(0.05)


@contextlib.contextmanager
def within(seconds, what):
    """End the test run, with every thread's stack, if the block takes
    ``seconds`` (#2225, task 5.5): a failure guard only.

    A ``flock`` that waits (no ``LOCK_NB``) blocks in the kernel, where no
    deadline of the test's can reach it, and would hang the job until its
    own timeout. So this ends the whole pytest process on purpose, the
    tier P job with it, at once and with the stack that shows where:
    nothing else can interrupt that call. ``seconds`` is generous: the
    block makes a few system calls that never wait, so a slow runner
    takes milliseconds, not seconds.
    """
    faulthandler.dump_traceback_later(seconds, exit=True)
    try:
        yield
    finally:
        faulthandler.cancel_dump_traceback_later()


def no_pause(machine, monkeypatch):
    """Make any pause of the machine's Supervisor fail: a take that must
    not wait (R-LCK-5) shows it by never pausing, whatever the clock."""

    def pause(until):
        raise AssertionError("a lock take waited where it must refuse at once")

    monkeypatch.setattr(machine[0], "pause", pause)


def gone(pid):
    """Whether process ``pid`` no longer runs (a zombie, which its new
    parent, the container's init, has yet to reap, does not run)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        # The second is ESRCH: it was reaped between the open and the read.
        return True
    return stat.rsplit(b")", 1)[1].split()[0] in (b"Z", b"X")


def described(path):
    """(mode, uid, gid) of what is at ``path``, links not followed."""
    found = os.lstat(path)
    return (found.st_mode & 0o7777, found.st_uid, found.st_gid)


# Lock files and answers (R-LCK-6, R-LCK-7).


def test_lock_files_are_made_roots_0600_and_kept(machine, files):
    mine = lockset(machine, files)
    with within(10, "the installer's takes"):
        held = mine.for_installer()
    for path in (files.intent, files.deployment):
        assert described(path) == (0o600, 0, 0)
        assert conflicts(path, exclusive=False)
    mine.release(*held)
    for path in (files.intent, files.deployment):
        assert os.path.isfile(path) and not conflicts(path)


@pytest.mark.parametrize(
    "kind",
    [
        "link",
        "link to a lock file",
        "fifo",
        "mode",
        "owner",
        "half made, not root's",
        "second name",
    ],
)
def test_a_lock_file_not_roots_plain_0600_is_refused_as_unknown(machine, files, kind):
    path = Path(files.intent)
    if kind == "link":
        os.symlink(path.with_name("elsewhere"), path)
    elif kind == "link to a lock file":
        # A link to a file that passes every other check, so only
        # O_NOFOLLOW refuses it; a dangling link fails without it too.
        target = path.with_name("elsewhere")
        target.touch(0o600)
        os.chmod(target, 0o600)
        os.symlink(target, path)
    elif kind == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.touch(0o600)
        modes = {"mode": 0o644, "half made, not root's": 0}
        os.chmod(path, modes.get(kind, 0o600))
        # A mode-0 file is finished only when it is root's (another run's,
        # half made); anyone else's is refused, as any other owner's is.
        if kind in ("owner", "half made, not root's"):
            os.chown(path, 1000, 0)
        if kind == "second name":
            os.link(path, path.with_name("second"))
    with pytest.raises(locks.Unknown), within(10, "opening a planted lock file"):
        lockset(machine, files).for_installer()
    # Nothing is removed or followed: what was there is still there.
    assert os.path.lexists(path)
    if kind == "link to a lock file":
        assert os.path.islink(path)
    else:
        assert not os.path.lexists(path.with_name("elsewhere"))


def test_another_runs_half_made_lock_file_is_finished(machine, files):
    # Root's, one name, mode 0: a run killed between its create and its
    # fchmod left it (or one is making it now). It is given its mode, not
    # refused, so it neither blocks every later run nor refuses this one.
    path = Path(files.intent)
    path.touch(0o600)
    os.chmod(path, 0)
    mine = lockset(machine, files)
    with within(10, "the installer's takes"):
        held = mine.for_installer()
    assert described(path) == (0o600, 0, 0)
    mine.release(*held)


def test_a_conflict_is_ewouldblock_and_a_failed_conversion_leaves_no_lock(files):
    disk = Disk()
    one, two, three = (disk.fs_open_lock(files.intent, 0o600, 0, 0) for _ in "123")
    still_open = [one, two, three]
    try:
        with within(10, "flock tries that never wait"):
            disk.fs_flock(one, False)
            disk.fs_flock(two, False)
            with pytest.raises(BlockingIOError) as raised:
                disk.fs_flock(two, True)
            assert raised.value.errno == errno.EWOULDBLOCK
            # The failed conversion dropped two's shared lock, as the fake
            # filesystem models it (test_fakefs): with one gone, three
            # takes the file exclusively.
            disk.fs_close(still_open.pop(0))
            disk.fs_flock(three, True)
    finally:
        for fd in still_open:
            disk.fs_close(fd)


# The installer and the host command (R-LCK-1 to 5, 16).


def test_a_host_command_is_refused_at_once_while_the_installer_runs(
    machine, files, monkeypatch
):
    installer = lockset(machine, files)
    held = installer.for_installer()
    no_pause(machine, monkeypatch)
    refused = pytest.raises(locks.LockRefused, match="installer or an update")
    with refused, within(10, "a host command's takes"):
        lockset(machine, files).for_command(BACKUP)
    assert not conflicts(files.command)
    installer.release(*held)


def test_a_second_host_command_is_refused_at_once_naming_the_first(
    machine, files, monkeypatch
):
    first = lockset(machine, files)
    held = first.for_command(BACKUP)
    no_pause(machine, monkeypatch)
    named = f"running \\({BACKUP}, process {os.getpid()}\\); only one runs at a time"
    refused = pytest.raises(locks.LockRefused, match=named)
    with refused, within(10, "a host command's takes"):
        lockset(machine, files).for_command("parishkit-sync setup")
    first.release(*held)


def test_the_installer_waits_bounded_for_a_host_command_then_refuses(machine, files):
    command = lockset(machine, files)
    held = command.for_command(BACKUP)
    started = time.monotonic()
    with pytest.raises(locks.LockRefused, match="nothing was changed"):
        lockset(machine, files, command_wait=1.0).for_installer()
    # It waited its whole bound (a lower bound, which load only makes
    # longer), and ended: a wait without a bound would never return.
    assert time.monotonic() - started >= 1.0
    assert not conflicts(files.intent)
    command.release(*held)


def test_a_wait_for_a_lock_ends_at_once_on_a_signal(machine, files, monkeypatch):
    supervisor, _ = machine
    command = lockset(machine, files)
    held = command.for_command(BACKUP)
    real = supervisor.syscalls
    wait = real.wait
    waits = []

    def interrupted_wait(children, deadline):
        waits.append(deadline)
        signal.raise_signal(signal.SIGINT)
        wait(children, deadline)

    monkeypatch.setattr(real, "wait", interrupted_wait)
    with pytest.raises(Interrupted):
        lockset(machine, files, command_wait=30.0).for_installer()
    # The one wait the signal came in ended the take: no other followed.
    assert len(waits) == 1
    assert not conflicts(files.intent)
    command.release(*held)


# The lock holder (R-LCK-8, R-LCK-9, R-LCK-11).

# A holder, as a zipapp in holder mode would run: the harness, then the
# holder over the real Syscalls, reading its call from its arguments, with
# the environment it was started with (the program's) and its messages
# written to REPORT, the tool's standard error.
HOLDER = (
    HARNESS
    + """
import os, sys
from parishkit.hosttools import locks, syscalls

def report(text):
    os.write(syscalls.REPORT, (text + "\\n").encode())

holder = locks.Holder(syscalls.Syscalls(), report, dict(os.environ))
sys.exit(holder.run(locks.holder_call(sys.argv[1:])))
"""
)

# The program a holder runs. It says who it is, which descriptors it and
# its parent (the holder) have and its environment, then, by ``how``:
# ends at once ("now"), ends by its own SIGINT ("int"), or waits until
# the file ``release`` exists ("until"), at most PROGRAM_MOST seconds, so
# a failed test never leaves it running long. With "member" or "threads"
# it first starts ``MEMBER`` in its own group (the holder's), then ends
# once the test has killed the tool (the file ``report``.killed, at most
# PROGRAM_MOST seconds), so it always ends after the tool, as a killed
# run's program would; the member runs on until the release. With
# ``on_term`` "record" it ignores TERM, writing when TERM came and whether
# the deployment lock was then still held (it has no lock descriptor: it
# tries the file). With "write" it waits until the test has killed the
# tool, then writes zeros to its standard output (the call's output), 64
# KiB every 0.01 s, about 6 MiB a second, until PROGRAM_MOST seconds.
PROGRAM_MOST = 60
PROGRAM = """
import fcntl, json, os, signal, sys, time
report, how, release, on_term, lock = sys.argv[1:6]

def links(pid):
    found = {}
    for name in os.listdir(f"/proc/{pid}/fd"):
        try:
            found[name] = os.readlink(f"/proc/{pid}/fd/{name}")
        except OSError:
            pass
    return found

def held():
    fd = os.open(lock, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False

def on_signal(signum, frame):
    with open(report + ".term", "w") as file:
        json.dump({"at": time.monotonic(), "held": held()}, file)

if on_term == "record":
    signal.signal(signal.SIGTERM, on_signal)

member = None
if how in ("member", "threads"):
    import subprocess
    member = subprocess.Popen(
        [sys.executable, "-c", sys.argv[7], how, release, sys.argv[6]]
    ).pid
seen = {"pid": os.getpid(), "pgid": os.getpgrp(), "ppid": os.getppid(),
        "fds": links("self"), "holder_fds": links(os.getppid()),
        "env": dict(os.environ), "member": member}
with open(report + ".tmp", "w") as file:
    json.dump(seen, file)
os.rename(report + ".tmp", report)
if how == "int":
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.raise_signal(signal.SIGINT)
end = time.monotonic() + float(sys.argv[6])
if how == "write":
    while not os.path.exists(report + ".killed") and time.monotonic() < end:
        time.sleep(0.05)
    while time.monotonic() < end:
        os.write(1, bytes(65536))
        time.sleep(0.01)
until = report + ".killed" if member else release
while how != "now" and not os.path.exists(until) and time.monotonic() < end:
    time.sleep(0.05)
"""


# What a program started with "member" or "threads" runs, in the
# program's group: it waits for the program's release, at most
# PROGRAM_MOST seconds, then ends. With "threads" that wait runs in a
# second thread and the main thread ends first (pthread_exit, through
# ctypes, which lets go of the GIL for the call, so the second thread runs
# on): Linux then shows the process as a zombie while that thread still
# runs, and acts.
MEMBER = """
import ctypes, os, sys, threading, time
how, release, most = sys.argv[1:4]
end = time.monotonic() + float(most)

def wait():
    while not os.path.exists(release) and time.monotonic() < end:
        time.sleep(0.05)
    os._exit(0)

if how == "threads":
    threading.Thread(target=wait).start()
    ctypes.CDLL(None).pthread_exit(None)
wait()
"""


def program(report, files, how="now", on_term="obey", limit=30, grace=2):
    """A call of ``PROGRAM``; its release file is beside its report."""
    argv = (
        sys.executable,
        "-c",
        PROGRAM,
        str(report),
        how,
        str(report) + ".release",
        on_term,
        str(files.deployment),
        str(PROGRAM_MOST),
        MEMBER,
    )
    return Call("program", argv, limit, grace, TOOL_ENV)


def release(call):
    """Let a program waiting ``until`` end, and a member its program left."""
    Path(call.argv[5]).touch()


def tool_killed(call):
    """Tell a "member" or "threads" program the tool has been killed, so
    it ends now, after the tool."""
    Path(call.argv[3] + ".killed").touch()


def seen_by(report):
    """What the program reported, once it has."""
    eventually(lambda: os.path.exists(report), what="the program's report")
    return json.loads(Path(report).read_text())


def check_descriptors(seen, *kept):
    """The holder has the locks ``kept`` from HELD up and no other lock;
    the program has none (R-LCK-11)."""
    lock_files = {
        path for path in seen["holder_fds"].values() if path.endswith(LOCKS)
    } | {path for path in seen["fds"].values() if path.endswith(LOCKS)}
    places = [str(syscalls.HELD + index) for index in range(len(kept))]
    assert [seen["holder_fds"].get(fd) for fd in places] == [str(p) for p in kept]
    assert lock_files == {str(p) for p in kept}
    assert not any(path.endswith(LOCKS) for path in seen["fds"].values())


# The lock files' names (see ``files``), as /proc shows them.
LOCKS = ("install.lock", "install.intent", "command.lock")


def test_a_held_call_runs_its_program_in_the_holders_group(machine, files, tmp_path):
    supervisor, _ = machine
    mine = lockset(machine, files)
    held = mine.for_command(BACKUP)
    report = tmp_path / "program.json"
    launcher = (sys.executable, "-c", HOLDER)
    ended = supervisor.run(mine.held(program(report, files), launcher, *held))
    assert (ended.status, ended.timed_out) == (0, False)
    seen = seen_by(report)
    holder = supervisor.children[0].pid
    # A member of the holder's group, never a group of its own (R-LCK-8).
    assert (seen["ppid"], seen["pgid"]) == (holder, holder)
    # A host command's holder keeps its command lock too (R-LCK-16).
    check_descriptors(seen, files.deployment, files.command)
    # The holder has the tool's standard error for its own messages, and
    # the program has none of it.
    report_fd = str(syscalls.REPORT)
    assert seen["holder_fds"].get(report_fd) == os.readlink("/proc/self/fd/2")
    assert report_fd not in seen["fds"]
    # The program gets the environment the tool built (R-PROC-21).
    assert seen["env"] == {
        "PATH": paths.PROGRAM_PATH,
        "LC_ALL": "C.UTF-8",
        "PYTHONPATH": SOURCE,
    }
    mine.release(*held)


def test_a_program_ended_by_ctrl_c_ends_its_holder_so(machine, files, tmp_path):
    # The tool sees a held call's SIGINT as an unheld one's (R-PROC-2).
    supervisor, _ = machine
    mine = lockset(machine, files)
    held = mine.for_installer()
    call = program(tmp_path / "program.json", files, how="int")
    ended = supervisor.run(mine.held(call, (sys.executable, "-c", HOLDER), held[1]))
    assert ended.status == -signal.SIGINT
    mine.release(*held)


def test_a_timeout_kills_the_holders_group_and_the_lock_goes(machine, files, tmp_path):
    supervisor, _ = machine
    mine = lockset(machine, files)
    held = mine.for_command(BACKUP)
    report = tmp_path / "program.json"
    # A limit of 5 s (#2225, task 5.5): the holder and then the program,
    # two interpreters, start well within it, so it is the limit, not a
    # slow start, that ends the call. Nothing below needs them to have
    # started in time: an empty group shows the program gone either way.
    slow = program(report, files, "until", on_term="record", limit=5, grace=1)
    call = mine.held(slow, (sys.executable, "-c", HOLDER), *held)
    try:
        ended = supervisor.run(call)
    finally:
        release(slow)
    # The holder counted TERM and the program ignored it: one KILL to the
    # group ended both (or, a moment later, the holder's own KILL to the
    # program, the holder then exiting 128 plus it).
    assert ended.timed_out
    assert ended.status in (-signal.SIGKILL, 128 + signal.SIGKILL)
    holder = supervisor.children[0].pid
    # The program, a member of the holder's group, orphaned, is reaped by
    # the container's init: once the group is empty it is gone.
    eventually(lambda: group_empty(holder), what="the holder's group to empty")
    mine.release(*held)
    assert not conflicts(files.deployment)


# A holder whose clock the test holds (#2225, task 5.5): the call's limit
# passes only when the test makes the file ``GATE`` names, once it has
# killed the tool, so no start that is slow on a loaded runner can let
# the limit pass first. Until then the clock stands at its first reading
# and a wait is at most 0.05 s, so the holder sees the gate at once; from
# the gate it runs on from the limit at the real clock's rate, so the
# holder sends TERM there and KILL a real grace later. All else is the
# real holder over the real Syscalls.
GATED_HOLDER = (
    HARNESS
    + """
import os, sys
from parishkit.hosttools import locks, syscalls

class Gated(syscalls.Syscalls):
    def __init__(self, gate, limit):
        super().__init__()
        self.gate, self.limit, self.start, self.opened = gate, limit, None, None

    def now(self):
        real = super().now()
        if self.start is None:
            self.start = real
        if self.opened is None:
            if not os.path.exists(self.gate):
                return self.start
            self.opened = real
        return self.start + self.limit + (real - self.opened)

    def wait(self, children, deadline):
        if self.opened is None:
            deadline = min(deadline, self.now() + 0.05)
        super().wait(children, deadline)

call = locks.holder_call(sys.argv[2:])
gated = Gated(sys.argv[1], call.limit)
def report(text):
    os.write(syscalls.REPORT, (text + "\\n").encode())

holder = locks.Holder(gated, report, dict(os.environ))
sys.exit(holder.run(call))
"""
)


# The tool, as a host command: it takes its locks and runs one held call,
# its holder keeping both, the call's output to the file ``output`` names.
TOOL_RUNS_A_HELD_CALL = """
import json, os, sys, time
from pathlib import PurePosixPath
from parishkit.hosttools import durable, locks, supervise, syscalls
from parishkit.hosttools.host import Disk
spec = json.loads(sys.argv[1])
sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: None, held=())
sup.prepare()
disk = durable.Durable(Disk(), lambda: "0" * 16, time.monotonic)
files = locks.Files(*(PurePosixPath(path) for path in spec["files"]))
mine = locks.Locks(disk, sup, lambda text: None, files=files)
held = mine.for_command("parishkit-sync backup")
output = os.open(spec["output"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
program = supervise.Call(
    "program",
    tuple(spec["argv"]),
    spec["limit"],
    spec["grace"],
    (("PYTHONPATH", spec["path"]),),
    output,
)
launcher = (sys.executable, "-c", spec["holder"], *spec["holder_arguments"])
sup.run(mine.held(program, launcher, *held))
"""


def killed_mid_call(machine, files, program_call, gate=None, errors=None):
    """Start a tool that runs ``program_call`` held, wait for the program to
    report, then kill the tool outright; return what the program saw.

    With ``gate``, the holder is ``GATED_HOLDER``, its limit held until the
    test makes that file; without, ``HOLDER``, and the call's limit (30 s)
    is far beyond what the test takes to kill the tool. The tool's
    standard output and error go to ``errors`` (an open file) if given,
    and the call's output to ``output`` beside the program's report.
    """
    supervisor, _ = machine
    real = supervisor.syscalls
    spec = {
        "files": [str(files.deployment), str(files.intent), str(files.command)],
        "argv": list(program_call.argv),
        "limit": program_call.limit,
        "grace": program_call.grace,
        "path": SOURCE,
        "holder": HOLDER if gate is None else GATED_HOLDER,
        "holder_arguments": [] if gate is None else [str(gate)],
        "output": program_call.argv[3] + ".output",
    }
    output = None if errors is None else errors.fileno()
    call = tool(TOOL_RUNS_A_HELD_CALL, json.dumps(spec), output=output)
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    seen = seen_by(program_call.argv[3])
    check_descriptors(seen, files.deployment, files.command)
    assert seen["pgid"] == seen["ppid"] != pid
    # Killed outright: no handler runs, nothing of the tool's is stopped.
    real.killpg(pid, signal.SIGKILL)
    wait_for_end(real, child)
    assert real.reap(child) == -signal.SIGKILL
    return seen


def test_a_killed_tools_call_keeps_the_lock_until_its_program_ends(
    machine, files, tmp_path
):
    waiting = program(tmp_path / "program.json", files, "until")
    try:
        seen = killed_mid_call(machine, files, waiting)
        # The program still runs (it waits for its release, which only the
        # test gives), and its holder keeps the deployment lock and the
        # host command's own, so no second host command starts (R-LCK-16).
        assert not gone(seen["pid"])
        assert conflicts(files.deployment)
        assert conflicts(files.command)
    finally:
        release(waiting)
    # The program ends; then the holder exits and the locks go, not
    # before (R-LCK-8).
    eventually(lambda: not conflicts(files.deployment), what="the lock's release")
    assert gone(seen["pid"])
    assert not conflicts(files.command)


def main_thread_gone(pid):
    """Whether process ``pid`` shows as a zombie, its main thread ended,
    while another of its threads still runs."""
    try:
        if not gone(pid):
            return False
        tasks = Path(f"/proc/{pid}/task")
        return any(not gone(f"{pid}/task/{task.name}") for task in tasks.iterdir())
    except (FileNotFoundError, ProcessLookupError):
        return False


# How long the test lets the holder look at its group once the member is
# in the state a test wants (#2225, task 5.5): the holder looks every
# supervise.POLL (0.1 s), and a holder that wrongly finds its group empty
# lets the locks go within two looks. 2 s is twenty looks; a correct
# holder keeps the locks however long this is.
LOOKS = 2.0


@pytest.mark.parametrize("member", ["member", "threads"])
def test_what_a_killed_tools_program_started_keeps_the_locks(
    machine, files, tmp_path, output, member
):
    # The program starts a member in its group (the holder's) and ends;
    # the tool is killed. The member keeps both locks, through the
    # holder, until it ends (R-LCK-8, R-LCK-16). With "threads" its main
    # thread has ended first, so it shows as a zombie while it runs.
    starting = program(tmp_path / "program.json", files, member)
    try:
        seen = killed_mid_call(machine, files, starting, errors=output)
        # Only now, with the tool gone, does the program end; so nothing of
        # the tool's (R-PROC-6) can stop the member, and only the holder's
        # wait for its group keeps the locks.
        tool_killed(starting)
        eventually(lambda: gone(seen["pid"]), what="the program's end")
        if member == "threads":
            eventually(
                lambda: main_thread_gone(seen["member"]),
                what="the member's main thread to end while another runs",
            )
        else:
            assert not gone(seen["member"])
        # The holder has reaped the program and looks at its group, again
        # and again, while the member runs: the locks stay.
        time.sleep(LOOKS)
        assert conflicts(files.deployment)
        assert conflicts(files.command)
    finally:
        tool_killed(starting)
        release(starting)
    eventually(lambda: not conflicts(files.deployment), what="the lock's release")
    assert not conflicts(files.command)
    # Why it kept them went to the tool's standard error (REPORT), never
    # to the call's output, which the tool reads as the program's.
    said = "program, or something it started, still runs"
    assert said in read(output)
    assert said not in Path(starting.argv[3] + ".output").read_text()


def test_a_killed_tools_holder_keeps_the_calls_limit_and_grace(
    machine, files, tmp_path
):
    report = tmp_path / "program.json"
    gate = tmp_path / "gate"
    # The tool's own limit (30 s) never passes in this test; the holder's
    # passes when the test makes the gate, after killing the tool.
    slow = program(report, files, "until", on_term="record", limit=30, grace=1)
    try:
        seen = killed_mid_call(machine, files, slow, gate=gate)
        assert conflicts(files.deployment)
        opened = time.monotonic()
        gate.touch()
        # The holder sends TERM at the limit, which the program ignores,
        # then KILL a grace later; only then does the lock go (R-LCK-9).
        eventually(lambda: not conflicts(files.deployment), what="the lock's release")
        let_go = time.monotonic()
    finally:
        release(slow)
    assert gone(seen["pid"])
    # In this order: the gate, then TERM, while the lock was still held,
    # then the lock's release. The program ignores TERM and was never
    # released, so the KILL after it ended it. (CLOCK_MONOTONIC is the
    # same clock in every process.)
    term = json.loads(Path(str(report) + ".term").read_text())
    assert term["held"]
    assert opened <= term["at"] < let_go


def test_a_killed_tools_holder_stops_a_call_past_the_output_limit(
    machine, files, tmp_path, output
):
    # The tool is killed outright; only then does the program start
    # writing, so the tool never sees it. Its holder watches its own
    # standard output, the call's output file, which the program shares,
    # and stops the program once it passes OUTPUT_LIMIT, long before the
    # call's limit (30 s, past EVENTUALLY): the lock goes then (R-PROC-22).
    writing = program(tmp_path / "program.json", files, "write")
    try:
        seen = killed_mid_call(machine, files, writing, errors=output)
        assert conflicts(files.deployment)
        tool_killed(writing)
        eventually(lambda: not conflicts(files.deployment), what="the lock's release")
    finally:
        tool_killed(writing)
        release(writing)
    assert gone(seen["pid"])
    # What it wrote is bounded by the limit and what it writes within a
    # poll or so (about 0.6 MiB at its rate; 2 MiB leaves room for a
    # loaded runner).
    written = Path(writing.argv[3] + ".output").stat().st_size
    assert OUTPUT_LIMIT < written <= OUTPUT_LIMIT + (2 << 20)
    # Said on the tool's standard error (REPORT), never in the output.
    assert "program wrote more than 4 MiB of output" in read(output)


# A program that writes ``sys.argv[2]`` MiB to its standard output, then
# writes where that output went to the file ``sys.argv[1]``, and ends 0.
SILENT = """
import os, sys
for _ in range(int(sys.argv[2])):
    os.write(1, bytes(1 << 20))
with open(sys.argv[1], "w") as file:
    file.write(os.readlink("/proc/self/fd/1"))
"""


def test_a_silent_held_call_writes_past_the_output_limit_to_nothing(
    machine, files, tmp_path
):
    # #3549: a program that keeps its own transcript (Stewardship's upgrade
    # host half, under its updater) is a silent call. Through the real
    # Host.run and the real holder its output goes to /dev/null, whose size
    # never passes OUTPUT_LIMIT, so nothing it writes ends it (R-PROC-22),
    # and the call gives back no output.
    supervisor, _ = machine
    mine = lockset(machine, files)
    held = mine.for_installer()
    went = tmp_path / "output-went-to"
    most = str(OUTPUT_LIMIT // (1 << 20) + 2)
    argv = (sys.executable, "-c", SILENT, str(went), most)
    call = Call("program", argv, 30, 2, TOOL_ENV, silent=True)
    launcher = (sys.executable, "-c", HOLDER)
    try:
        found = Host(lambda call: None, supervisor).run(
            mine.held(call, launcher, held[1])
        )
    finally:
        mine.release(*held)
    ended = found.ended
    assert (ended.status, ended.timed_out, ended.overflowed) == (0, False, False)
    assert found.output is None
    assert went.read_text() == "/dev/null"


def test_an_inherited_lock_is_read_for_its_own_open_file_description(files):
    # /proc/self/fdinfo names the flocks of the descriptor's own open file
    # description: never another's on the same file, and reading takes
    # nothing (holder mode's proof, locks.check_inherited).
    real = syscalls.Syscalls()
    path = str(files.deployment)
    first = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    second = os.open(path, os.O_RDWR)
    try:
        found, kinds = real.inherited_lock(first)
        assert (found.st_ino, kinds) == (os.fstat(first).st_ino, frozenset())
        fcntl.flock(first, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert real.inherited_lock(first)[1] == {"exclusive"}
        # Another open of the same file, while the first holds it: none.
        assert real.inherited_lock(second)[1] == frozenset()
        # A copy of the descriptor shares its open file description.
        copy = os.dup(first)
        assert real.inherited_lock(copy)[1] == {"exclusive"}
        os.close(copy)
        fcntl.flock(first, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert real.inherited_lock(first)[1] == {"shared"}
        assert real.inherited_lock(second)[1] == frozenset()
        # Reading took nothing: the second can still take it, shared.
        fcntl.flock(second, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert real.inherited_lock(second)[1] == {"shared"}
    finally:
        os.close(first)
        os.close(second)
    with pytest.raises(OSError) as raised:
        real.inherited_lock(first)
    assert raised.value.errno == errno.EBADF


# Locks already at the holder's descriptors, and calls without a lock
# (R-LCK-11), in a fresh tool whose first opens are the locks (descriptors
# 3 and 4).
TOOL_LOCKS_AT_THREE = """
import json, sys, tempfile, time
from pathlib import PurePosixPath
from parishkit.hosttools import durable, supervise, syscalls
from parishkit.hosttools.host import Disk
disk = durable.Durable(Disk(), lambda: "0" * 16, time.monotonic)
first = disk.open_lock(PurePosixPath(sys.argv[1]))
second = disk.open_lock(PurePosixPath(sys.argv[2]))
assert (first, second) == (syscalls.HELD, syscalls.HELD + 1), (first, second)
disk.lock(first, True)
disk.lock(second, True)
sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: None, held=())
sup.prepare()
LIST = (
    sys.executable,
    "-c",
    "import json, os; d = '/proc/self/fd/'; "
    "print(json.dumps({n: os.readlink(d + n) for n in os.listdir(d) "
    "if os.path.exists(d + n)}))",
)
seen = {}
for name, kept in (("held", (first,)), ("swapped", (second, first)), ("plain", ())):
    with tempfile.TemporaryFile() as out:
        sup.run(supervise.Call(name, LIST, 5, 1, output=out.fileno(), locks=kept))
        out.seek(0)
        seen[name] = json.loads(out.read().decode())
print(json.dumps(seen))
"""


def test_locks_at_the_holders_descriptors_reach_that_child_alone(
    machine, files, output
):
    supervisor, _ = machine
    ended = supervisor.run(
        tool(
            TOOL_LOCKS_AT_THREE,
            str(files.intent),
            str(files.command),
            output=output.fileno(),
        )
    )
    output.seek(0)
    text = output.read().decode()
    assert ended.status == 0, text
    seen = json.loads(text.splitlines()[-1])
    first, second = str(files.intent), str(files.command)
    held, swapped = str(syscalls.HELD), str(syscalls.HELD + 1)
    # The parking descriptors are closed: each lock is open once.
    assert seen["held"].get(held) == first
    assert sorted(seen["held"].values()).count(first) == 1
    assert second not in seen["held"].values()
    assert (seen["swapped"].get(held), seen["swapped"].get(swapped)) == (second, first)
    assert sorted(seen["swapped"].values()).count(first) == 1
    assert sorted(seen["swapped"].values()).count(second) == 1
    assert {first, second}.isdisjoint(seen["plain"].values())
    # Each held call has the tool's standard error at REPORT; a plain call
    # has nothing there.
    report = str(syscalls.REPORT)
    assert seen["held"].get(report) == seen["swapped"].get(report) is not None
    assert report not in seen["plain"]
