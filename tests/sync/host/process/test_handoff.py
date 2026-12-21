"""The hand-off's exec as a real process (tier P, #3584).

``Supervisor.replace`` over the real ``Syscalls``, in a tool the test
starts: the tool takes three locks, as a run does, and replaces itself by
exec (HT-R-050 step 6). The program it becomes says what it was given:
the same process (its PID and start time), the three descriptors still
open and their locks still held (another open of each file cannot take
it), every other descriptor closed, and HUP, INT and TERM still blocked,
at their defaults, for the new updater's own handlers. An exec that
fails undoes all of that. ``tests/hosttools/test_engine.py`` covers the
run's decisions around it over the fake host, and
``tests/hosttools/test_supervise.py`` the order of the supervisor's
steps.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import json  # noqa: E402
import os  # noqa: E402

from .test_syscalls import read, signals_in, status_mask, tool  # noqa: E402

# The tool: three locks taken and a fourth file open, as a run has them,
# then the exec into ``AFTER`` (or into a program that is not there),
# keeping the three. It says its own PID and descriptors first.
BEFORE = """
import fcntl, json, os, signal, sys
from parishkit.hosttools import supervise, syscalls
from parishkit.hosttools.host import Host

directory, after, program = sys.argv[1:4]
fds = []
for name in ("server", "intent", "deployment"):
    fd = os.open(os.path.join(directory, name), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fds.append(fd)
other = os.open(os.path.join(directory, "other"), os.O_RDWR | os.O_CREAT, 0o600)
sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: None, held=())
sup.prepare()
started = Host(lambda call: None, sup).start_time()
said = {"pid": os.getpid(), "start_time": started, "fds": fds, "other": other}
print(json.dumps(said), flush=True)
argv = (program, "-c", after, directory, *map(str, fds), str(other))
try:
    sup.replace(argv, {"PATH": "/usr/bin:/bin"}, fds)
except OSError as error:
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    print(json.dumps({
        "failed": error.errno,
        "handled": [signal.getsignal(s) == sup.interrupts.handle
                    for s in supervise.INTERRUPTS],
        "unblocked": not (set(supervise.INTERRUPTS) & blocked),
        "inheritable": [os.get_inheritable(fd) for fd in fds],
    }), flush=True)
"""

# What the tool becomes: what it was given, said as one line.
AFTER = """
import fcntl, json, os, sys
directory, *numbers = sys.argv[1:]
*fds, other = map(int, numbers)

def is_open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False

held = []
for name in ("server", "intent", "deployment"):
    fd = os.open(os.path.join(directory, name), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        held.append(False)
    except BlockingIOError:
        held.append(True)
    os.close(fd)
stat = open("/proc/self/stat", "rb").read()
print(json.dumps({
    "pid": os.getpid(),
    "start_time": int(stat.rpartition(b")")[2].split()[19]),
    "open": [is_open(fd) for fd in fds],
    "other_open": is_open(other),
    "held": held,
    "status": open("/proc/self/status").read(),
}), flush=True)
"""


def test_the_exec_keeps_the_process_its_locks_and_its_blocked_signals(
    machine, output, tmp_path
):
    supervisor, _ = machine
    call = tool(
        BEFORE, str(tmp_path), AFTER, "/usr/bin/python3", output=output.fileno()
    )
    ended = supervisor.run(call)
    assert ended.status == 0, read(output)
    before, after = (json.loads(line) for line in read(output).splitlines()[-2:])
    # The same process: its PID, and the start time the hand-off record
    # names it by (HT-R-051), as ``Host.start_time`` read it before.
    assert after["pid"] == before["pid"]
    assert after["start_time"] == before["start_time"] > 0
    assert after["open"] == [True, True, True] and after["held"] == [True] * 3
    assert after["other_open"] is False
    status = after["status"]
    interrupts = {1, 2, 15}
    assert interrupts <= signals_in(status_mask(status, "SigBlk"))
    assert not interrupts & signals_in(status_mask(status, "SigIgn"))


def test_an_exec_that_fails_puts_everything_back(machine, output, tmp_path):
    supervisor, _ = machine
    missing = str(tmp_path / "absent")
    call = tool(BEFORE, str(tmp_path), AFTER, missing, output=output.fileno())
    ended = supervisor.run(call)
    assert ended.status == 0, read(output)
    found = json.loads(read(output).splitlines()[-1])
    assert found == {
        "failed": 2,
        "handled": [True, True, True],
        "unblocked": True,
        "inheritable": [False, False, False],
    }
    assert sorted(os.listdir(tmp_path)) == ["deployment", "intent", "other", "server"]
