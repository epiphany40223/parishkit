"""syscalls and supervise against real children and real signals (tier P).

Besides the decisions in real processes, two facts the design rests on
are proved here on the job's Python (Ubuntu 24.04's 3.12.3): a child
starts with an empty signal mask and every signal at its default (glibc's
own two apart), even when the tool started with signals blocked, ignored
and ``SIGCHLD`` ignored (R-PROC-14, R-PROC-18). The third, the audit
events the tier L guard relies on, is proved by the guard's own tests in
the same job. Every tool a test starts runs the harness first.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import dataclasses  # noqa: E402
import fcntl  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import syscalls  # noqa: E402
from parishkit.hosttools.host import Host  # noqa: E402
from parishkit.hosttools.supervise import (  # noqa: E402
    Call,
    Child,
    Interrupted,
    Refused,
    Unfinished,
    Unwatched,
)
from parishkit.sync.host import oneoff, paths  # noqa: E402

from .harness import HARNESS  # noqa: E402

SH = "/bin/sh"
# The source tree: syscalls is in src/parishkit/hosttools.
SOURCE = str(Path(syscalls.__file__).resolve().parents[2])
TOOL_ENV = (("PYTHONPATH", SOURCE),)


def read(file):
    """Return everything written to an output file, as text."""
    file.seek(0)
    return file.read().decode()


def sh(script, limit=10, grace=1, output=None, what="sh"):
    """A call of ``sh -c script``."""
    return Call(what, (SH, "-c", script), limit, grace, output=output)


def tool(code, *arguments, limit=30, output=None, wrapper=None):
    """A call of a Python tool running the harness, then ``code``.

    With ``wrapper``, that code runs first and execs the tool, passing on
    what it set up (signals ignored or blocked, descriptors left open).
    """
    script = HARNESS + code
    if wrapper is None:
        argv = (sys.executable, "-c", script, *arguments)
    else:
        argv = (sys.executable, "-c", wrapper, script, *arguments)
    return Call("tool", argv, limit, 2, TOOL_ENV, output=output)


def status_mask(text, field):
    """Return a /proc status field's mask (SigBlk, SigIgn) as an integer."""
    for line in text.splitlines():
        if line.startswith(f"{field}:"):
            return int(line.split()[1], 16)
    raise AssertionError(f"no {field} in {text!r}")


def signals_in(mask):
    """Return the signal numbers a /proc mask holds (bit n-1 is signal n)."""
    return {bit + 1 for bit in range(mask.bit_length()) if mask >> bit & 1}


# glibc's own signals (SIGCANCEL and SIGSETXID, 32 and 33 on Linux): Python
# can't name them, so setsigdef can't reset them, and glibc's posix_spawn
# leaves them ignored in the child, so a stray one can't end it before its
# exec. No program the tools start uses them. Every other signal must be
# at its default.
GLIBC_INTERNAL = set(range(1, signal.SIGRTMIN)) - signal.valid_signals()


def test_glibcs_internal_signals_are_the_two_python_cannot_name():
    assert {32, 33} == GLIBC_INTERNAL


def group_empty(pgid):
    """Whether nothing is left in a group, zombie or not."""
    return syscalls.group_states(pgid) == []


def group_gone(pgid, seconds=20):
    """Whether nothing of a stopped group is left: at once nothing that runs, and soon
    no zombie either. A program whose parent ended before it stays one until the
    container's init reaps it, which may take a moment; for the product it has ended."""
    deadline = time.monotonic() + seconds
    while states := syscalls.group_states(pgid):
        runs = [state for state in states if state not in syscalls.ENDED]
        assert not runs, f"group {pgid} still runs: {states}"
        assert time.monotonic() < deadline, f"nobody reaped group {pgid}: {states}"
        time.sleep(0.02)
    return True


def test_only_what_has_ended_is_waited_for(monkeypatch):
    looks = [["Z", "Z"], ["Z"], []]
    monkeypatch.setattr(syscalls, "group_states", lambda _: looks.pop(0))
    assert group_gone(7) and looks == []
    for states in (["S"], ["Z", "R"]):
        looks = [states, []]
        with pytest.raises(AssertionError, match="still runs"):
            group_gone(7)
        assert looks == [[]]  # It did not look again.
    monkeypatch.setattr(syscalls, "group_states", lambda _: ["Z"])
    with pytest.raises(AssertionError, match="nobody reaped"):
        group_gone(7, seconds=0.1)


def wait_for_end(real, child, seconds=20):
    """Wait, bounded, for a child's leader to end (not reaping it)."""
    deadline = real.now() + seconds
    while real.ended(child) is None:
        assert real.now() < deadline, f"{child.call.what} did not end"
        real.wait([child], deadline)


# Starting: the call's status, output, standard input and environment.


def test_a_call_ends_with_its_own_status(machine, output):
    supervisor, _ = machine
    ended = supervisor.run(sh("echo out; echo err >&2; exit 3", output=output.fileno()))
    assert (ended.status, ended.timed_out) == (3, False)
    # Standard output and error both go to the call's file, never a pipe.
    assert read(output) == "out\nerr\n"


def test_standard_input_is_dev_null_not_the_tools(machine, output):
    supervisor, _ = machine
    # The tool's own standard input holds data for the call's duration;
    # the child must read none of it.
    read_end, write_end = os.pipe()
    os.write(write_end, b"leak\n")
    os.close(write_end)
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        ended = supervisor.run(Call("cat", ("/bin/cat",), 5, 1, output=output.fileno()))
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read_end)
    assert ended.status == 0
    assert read(output) == ""


def test_the_environment_is_built_not_inherited(machine, output, monkeypatch):
    supervisor, _ = machine
    monkeypatch.setenv("PARISHKIT_HOSTILE", "inherited")
    monkeypatch.setenv("LD_PRELOAD", "/tmp/evil.so")
    call = Call(
        "env", ("/usr/bin/env",), 5, 1, (("HOME", "/root"),), output=output.fileno()
    )
    supervisor.run(call)
    assert sorted(read(output).splitlines()) == [
        "HOME=/root",
        "LC_ALL=C.UTF-8",
        f"PATH={paths.PROGRAM_PATH}",
    ]


def test_a_relative_program_is_refused_before_anything_starts(machine):
    supervisor, _ = machine
    with pytest.raises(ValueError, match="absolute"):
        supervisor.run(Call("sh", ("sh", "-c", "true"), 5, 1))
    assert supervisor.children == []


# A tool that is passed descriptors it did not open, as a careless launcher
# might: they are left inheritable across its exec.
LEAVES_DESCRIPTORS_OPEN = """
import os, sys
for descriptor in os.pipe():
    os.set_inheritable(descriptor, True)
os.execv(sys.executable, [sys.executable, "-c", *sys.argv[1:]])
"""

TOOL_LISTS_A_CHILDS_DESCRIPTORS = """
import sys, tempfile
from parishkit.hosttools import supervise, syscalls
sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: None, held=())
sup.prepare()
with tempfile.TemporaryFile() as out:
    sup.run(supervise.Call("ls", ("/bin/ls", "-1", "/proc/self/fd"), 5, 1,
                           output=out.fileno()))
    out.seek(0)
    print(out.read().decode(), end="")
"""


def test_a_child_gets_only_the_descriptors_its_spawn_names(machine, output):
    supervisor, _ = machine
    call = tool(
        TOOL_LISTS_A_CHILDS_DESCRIPTORS,
        output=output.fileno(),
        wrapper=LEAVES_DESCRIPTORS_OPEN,
    )
    assert supervisor.run(call).status == 0, read(output)
    extra = set(read(output).split()) - {"0", "1", "2"}
    # Only the directory ls itself opened to list them, never the two the
    # tool was left.
    assert len(extra) <= 1, read(output)


# Quiet calls and calls run through a held descriptor (cosign's checks,
# task 7.2e). The 30 s and 10 s limits below are the hang guards every
# Call must have for a real child, not claims about how long one takes.
# Every held program is a copy of dash, a binary of its own whatever
# argv[0] says (unlike a multi-call coreutils, which picks its utility
# by argv[0]); argv[0] is cosign's path, the one name a held call may
# give (paths.LAYOUT.held_programs, the machine fixture's supervisor's),
# and only a name: the file held runs.

# Writes 5 MiB, past OUTPUT_LIMIT, to standard output, then a line to
# standard error.
LOUD = (
    "import sys; sys.stdout.buffer.write(bytes(5 << 20)); "
    "sys.stdout.flush(); sys.stderr.write('said\\n')"
)
COSIGN = str(paths.COSIGN)
DASH = "/usr/bin/dash"
# dash's arguments that end with 0 (as true does), and those that list
# its own descriptors, the ones it was given, through ls.
EXIT_0 = ("-c", "exit 0")
LIST = ("-c", "ls -l /proc/$$/fd")
# What takes a held program's name, run by name: a script that ends
# with 1 whatever its arguments (its interpreter, not argv[0], says what
# runs it).
EXIT_1 = "#!/bin/sh\nexit 1\n"


def test_a_quiet_calls_file_holds_its_standard_error_alone(machine):
    # P1: what a quiet call writes to standard output never reaches its
    # file in /run, so it cannot overflow; without quiet it does.
    supervisor, reports = machine
    loud = Call("loud", (sys.executable, "-c", LOUD), 30, 1, quiet=True)
    result = Host(oneoff.check, supervisor).run(loud)
    assert (result.ended.status, result.ended.overflowed) == (0, False)
    assert (result.output, reports) == (b"said\n", [])
    control = Host(oneoff.check, supervisor).run(dataclasses.replace(loud, quiet=False))
    assert control.ended.overflowed


def held(path):
    """``path`` opened read-only and non-inheritable, as the installer
    holds cosign, at a descriptor above ``syscalls.PROGRAM``."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        return fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10)
    finally:
        os.close(fd)


def listed(text):
    """``ls -l``'s lines of a descriptor directory, as {fd: target}."""
    lines = [line.split(" -> ") for line in text.splitlines()[1:]]
    return {line[0].split()[-1]: line[1] for line in lines}


def test_a_call_through_a_held_descriptor_runs_the_file_held(machine, trusted, output):
    # P2: the file open at the descriptor runs, though another took its
    # name since; by its name, the other runs. The child gets that one
    # descriptor more, at 3, and no other.
    supervisor, _ = machine
    program = trusted / "prog"
    shutil.copy2(DASH, program)
    fd = held(program)
    try:
        Path(trusted / "other").write_text(EXIT_1)
        os.chmod(trusted / "other", 0o755)
        os.rename(trusted / "other", program)
        call = Call("prog", (COSIGN, *EXIT_0), 10, 1, program_fd=fd)
        assert supervisor.run(call).status == 0
        by_name = Call("prog", (str(program), *EXIT_0), 10, 1)
        assert supervisor.run(by_name).status == 1
    finally:
        os.close(fd)
    lister = trusted / "dash"
    shutil.copy2(DASH, lister)
    fd = held(lister)
    try:
        call = Call(
            "dash", (COSIGN, *LIST), 10, 1, output=output.fileno(), program_fd=fd
        )
        assert supervisor.run(call).status == 0, read(output)
    finally:
        os.close(fd)
    # 0, 1, 2, the held file at 3, and at most the directory ls opened
    # to list them (dash may exec ls in its own place).
    found = listed(read(output))
    assert found["3"] == str(lister), read(output)
    extra = set(found) - {"0", "1", "2", "3"}
    assert len(extra) <= 1 and all("/fd" in found[fd] for fd in extra), read(output)


# A tool whose held descriptor is exactly 3 already, so the spawn copies
# it onto itself: glibc (2.29 on, its bug 23640) then clears close-on-exec,
# and the program runs through it with 3 still open. Its own process, so
# the test process's descriptors are never moved; 3 must be free there,
# so the open takes it, and nothing of the tool's is overwritten.
TOOL_HOLDS_ITS_PROGRAM_AT_3 = r"""
import os, sys, tempfile
from parishkit.hosttools import supervise, syscalls
from parishkit.sync.host import paths
assert not os.path.exists("/proc/self/fd/3"), "descriptor 3 is taken"
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_CLOEXEC)
assert fd == syscalls.PROGRAM == 3 and not os.get_inheritable(fd)
sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: None,
                           held=paths.LAYOUT.held_programs)
sup.prepare()
with tempfile.TemporaryFile() as out:
    argv = (str(paths.COSIGN), "-c", "ls -l /proc/$$/fd")
    call = supervise.Call("dash", argv, 10, 1, output=out.fileno(),
                          program_fd=fd)
    status = sup.run(call).status
    out.seek(0)
    print(status, out.read().decode(), sep="\n", end="")
"""


def test_a_program_held_at_3_already_runs_through_it_left_open(
    machine, trusted, output
):
    # P3: the held descriptor at exactly 3 in the tool, copied onto
    # itself by the spawn, reaches the child open (not close-on-exec).
    supervisor, _ = machine
    lister = trusted / "dash"
    shutil.copy2(DASH, lister)
    call = tool(TOOL_HOLDS_ITS_PROGRAM_AT_3, str(lister), output=output.fileno())
    assert supervisor.run(call).status == 0, read(output)
    status, _, listing = read(output).partition("\n")
    assert status == "0", read(output)
    assert listed(listing)["3"] == str(lister), read(output)


# The facts: a child's mask and dispositions (R-PROC-14, R-PROC-18).


def test_a_child_starts_with_an_empty_mask_and_default_dispositions(machine, output):
    supervisor, _ = machine
    blocked = {signal.SIGUSR1, signal.SIGHUP}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
    ignored = signal.signal(signal.SIGUSR2, signal.SIG_IGN)
    try:
        call = Call(
            "status", ("/bin/cat", "/proc/self/status"), 5, 1, output=output.fileno()
        )
        supervisor.run(call)
    finally:
        signal.signal(signal.SIGUSR2, ignored)
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
    text = read(output)
    assert status_mask(text, "SigBlk") == 0
    assert signals_in(status_mask(text, "SigIgn")) <= GLIBC_INTERNAL


# A tool that starts with HUP, INT, TERM and CHLD ignored and blocked, as
# under nohup or another script's background job: it ignores and blocks
# them, then becomes the tool by exec, keeping both.
STARTED_IGNORING = """
import os, signal, sys
for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGCHLD):
    signal.signal(signum, signal.SIG_IGN)
signal.pthread_sigmask(
    signal.SIG_BLOCK, {signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGCHLD}
)
os.execv(sys.executable, [sys.executable, "-c", *sys.argv[1:]])
"""

TOOL_REPORTS_ITS_SIGNALS = """
import json, signal, sys, tempfile
from parishkit.hosttools import supervise, syscalls

def signals(text, field):
    line = [l for l in text.splitlines() if l.startswith(field + ":")][0]
    mask = int(line.split()[1], 16)
    return sorted(bit + 1 for bit in range(mask.bit_length()) if mask >> bit & 1)

before = open("/proc/self/status").read()
real = syscalls.Syscalls()
sup = supervise.Supervisor(real, lambda text: None, held=())
sup.prepare()
blocked = signal.pthread_sigmask(signal.SIG_BLOCK, [])
with tempfile.TemporaryFile() as out:
    ended = sup.run(
        supervise.Call("status", ("/bin/cat", "/proc/self/status"), 5, 1,
                       output=out.fileno())
    )
    out.seek(0)
    child = out.read().decode()
print(json.dumps({
    "ignored_at_start": signals(before, "SigIgn"),
    "blocked_at_start": signals(before, "SigBlk"),
    "sigchld": signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL,
    "handled": [signal.getsignal(s) == sup.interrupts.handle
                for s in supervise.INTERRUPTS],
    "unblocked": not (set(supervise.INTERRUPTS) & blocked),
    "status": ended.status,
    "child_blocked": signals(child, "SigBlk"),
    "child_ignored": signals(child, "SigIgn"),
}))
"""


def test_a_tool_started_with_signals_ignored_and_blocked_still_handles_them(
    machine, output
):
    supervisor, _ = machine
    call = tool(
        TOOL_REPORTS_ITS_SIGNALS, output=output.fileno(), wrapper=STARTED_IGNORING
    )
    ended = supervisor.run(call)
    assert ended.status == 0, read(output)
    seen = json.loads(read(output).splitlines()[-1])
    # The case is what it says: all four both ignored and blocked at start.
    started_with = {signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGCHLD}
    assert started_with <= set(seen.pop("ignored_at_start"))
    assert started_with <= set(seen.pop("blocked_at_start"))
    assert set(seen.pop("child_ignored")) <= GLIBC_INTERNAL
    assert seen == {
        "sigchld": True,
        "handled": [True, True, True],
        "unblocked": True,
        # Reaped by the tool, not by the kernel: SIGCHLD was put back.
        "status": 0,
        "child_blocked": [],
    }


# Stopping: TERM, the grace, KILL to the group, the reap (R-PROC-3, 6).


def test_a_call_past_its_limit_is_stopped_by_term(machine):
    supervisor, reports = machine
    started = time.monotonic()
    ended = supervisor.run(Call("sleep", ("/bin/sleep", "60"), 0.5, 2))
    assert (ended.status, ended.timed_out) == (-signal.SIGTERM, True)
    assert time.monotonic() - started < 2
    assert group_gone(supervisor.children[0].pid)
    assert "did not finish within its limit" in reports[0]


def test_a_call_that_ignores_term_gets_kill_after_the_grace(machine):
    supervisor, _ = machine
    started = time.monotonic()
    ended = supervisor.run(sh('trap "" TERM; /bin/sleep 60', limit=0.5, grace=1))
    assert (ended.status, ended.timed_out) == (-signal.SIGKILL, True)
    assert time.monotonic() - started >= 1.5
    assert group_gone(supervisor.children[0].pid)


def test_a_member_that_ignores_term_gets_kill_though_its_leader_ended(machine):
    supervisor, _ = machine
    script = '(trap "" TERM; /bin/sleep 60) & exec /bin/sleep 60'
    started = time.monotonic()
    ended = supervisor.run(sh(script, limit=0.5, grace=1))
    # The leader ended on TERM; the member lived to KILL, a grace later.
    assert ended.status == -signal.SIGTERM
    assert time.monotonic() - started >= 1.5
    assert group_gone(supervisor.children[0].pid)


def test_members_a_leader_left_running_are_stopped_at_once(machine):
    supervisor, reports = machine
    started = time.monotonic()
    ended = supervisor.run(sh("/bin/sleep 60 & exit 0", limit=30, grace=2))
    assert (ended.status, ended.timed_out) == (0, False)
    assert time.monotonic() - started < 2
    assert group_gone(supervisor.children[0].pid)
    assert reports == ["sh ended, but left processes running; stopping them"]


def test_a_child_whose_pidfd_cannot_be_opened_is_stopped_by_its_group(
    machine, monkeypatch
):
    supervisor, reports = machine

    def no_pidfd(pid):
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(os, "pidfd_open", no_pidfd)
    with pytest.raises(Unwatched):
        supervisor.run(Call("sleep", ("/bin/sleep", "60"), 30, 1))
    assert group_gone(supervisor.children[0].pid)
    assert reports == ["sleep started but could not be watched; stopping it"]


def test_a_group_left_as_it_was_is_reported_and_never_signalled_again(
    machine, monkeypatch
):
    # R-PROC-19 in real processes. No container can hold a process stuck in
    # the kernel, so the group is made to look as if KILL did not empty it.
    supervisor, reports = machine
    real = supervisor.syscalls
    sent = []
    killpg = real.killpg

    def recording_killpg(pgid, signum):
        sent.append(signum)
        killpg(pgid, signum)

    monkeypatch.setattr(real, "killpg", recording_killpg)
    monkeypatch.setattr(real, "running", lambda child: True)
    with pytest.raises(Unfinished):
        supervisor.run(Call("sleep", ("/bin/sleep", "60"), 0.5, 0.5))
    child = supervisor.children[0]
    assert sent == [signal.SIGTERM, signal.SIGCONT, signal.SIGKILL]
    assert child.state == "abandoned"
    assert supervisor.exit_status() == 1
    assert "could not be stopped: it did not end after KILL" in reports[-1]
    # Left unreaped: still a zombie of this process until reaped here.
    assert syscalls.group_states(child.pid) == ["Z"]
    with pytest.raises(Refused):
        supervisor.signal_group(child, signal.SIGKILL)
    os.waitid(os.P_PID, child.pid, os.WEXITED)


# Interrupts (R-PROC-2, R-PROC-8): a tool, Ctrl-C at its group, its call
# stopped; a signal while a child is being started.

TOOL_RUNS_A_LONG_CALL = """
import sys
from parishkit.hosttools import supervise, syscalls
sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: None, held=())
sup.prepare()
try:
    sup.run(supervise.Call("sleep", ("/bin/sleep", "60"), 60, 2))
except supervise.Interrupted:
    pass
sys.exit(sup.exit_status())
"""


def children_of(pid):
    """Return the PIDs whose parent is ``pid``, from /proc."""
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                stat = Path("/proc", name, "stat").read_bytes()
            except OSError:
                continue
            if int(stat.rsplit(b")", 1)[1].split()[1]) == pid:
                found.append(int(name))
    return found


def test_an_interrupt_stops_the_call_in_hand_and_exits_128_plus_it(machine):
    supervisor, _ = machine
    real = supervisor.syscalls
    call = tool(TOOL_RUNS_A_LONG_CALL)
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    deadline = real.now() + 20
    while not children_of(pid):
        assert real.now() < deadline, "the tool never started its call"
        time.sleep(0.05)
    (sleep,) = children_of(pid)
    # As a terminal's Ctrl-C: to the tool's group, which its call is not in.
    real.killpg(pid, signal.SIGINT)
    wait_for_end(real, child)
    assert real.reap(child) == 128 + signal.SIGINT
    assert group_gone(sleep)


def test_a_signal_during_a_start_stops_that_child(machine, monkeypatch):
    supervisor, _ = machine
    spawn = os.posix_spawn

    def interrupted_spawn(*args, **kwargs):
        pid = spawn(*args, **kwargs)
        signal.raise_signal(signal.SIGINT)  # arrives as the start returns
        return pid

    monkeypatch.setattr(os, "posix_spawn", interrupted_spawn)
    with pytest.raises(Interrupted):
        supervisor.run(Call("sleep", ("/bin/sleep", "60"), 30, 1))
    assert group_gone(supervisor.children[0].pid)
    assert supervisor.exit_status() == 130
    monkeypatch.setattr(os, "posix_spawn", spawn)
    with pytest.raises(Interrupted):
        supervisor.run(Call("sleep", ("/bin/sleep", "60"), 30, 1))
    assert len(supervisor.children) == 1


def test_a_signal_wakes_one_wait_not_every_one_after(machine, monkeypatch):
    # The wakeup descriptor is drained: a signal during cleanup wakes one
    # wait, and later waits block again rather than spin.
    supervisor, _ = machine
    real = supervisor.syscalls
    calls = []
    wait = real.wait

    def counting_wait(children, deadline):
        calls.append(deadline)
        if len(calls) == 1:
            signal.raise_signal(signal.SIGINT)
        wait(children, deadline)

    monkeypatch.setattr(real, "wait", counting_wait)
    results = []
    supervisor.cleanup([lambda: results.append(supervisor.run(sh("/bin/sleep 1")))])
    assert results[0].status == 0
    assert len(calls) < 50


# A reader that has gone (R-PROC-13): the tool's own output is a pipe whose
# reader has closed; its messages still reach the log, its call still runs
# and its cleanup still runs, and its status is its own.
TOOL_WHOSE_READER_HAS_GONE = """
import sys, time
from parishkit.hosttools import output, supervise, syscalls
from parishkit.sync.host import paths
with open(sys.argv[1], "a") as log:
    out = output.Output(
        time.time, log=log.write, log_name=sys.argv[1], secrets=paths.LAYOUT.secrets
    )
    sup = supervise.Supervisor(syscalls.Syscalls(), out.say, held=())
    sup.prepare()
    for number in range(2000):
        out.say(f"message {number}")
    ended = sup.run(supervise.Call("true", ("/bin/true",), 5, 1))
    sup.cleanup([lambda: out.say("cleanup ran")])
sys.exit(sup.exit_status(ended.status))
"""


def test_a_reader_that_has_gone_neither_ends_the_run_nor_its_cleanup(machine, tmp_path):
    supervisor, _ = machine
    log = tmp_path / "install.log"
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        call = tool(TOOL_WHOSE_READER_HAS_GONE, str(log), output=write_end)
        ended = supervisor.run(call)
    finally:
        os.close(write_end)
    assert ended.status == 0
    text = log.read_text()
    assert "message 1999" in text
    assert text.rstrip().endswith("cleanup ran")


# Who may be signalled, checked again in syscalls (R-PROC-4, R-PROC-5).


def test_syscalls_refuses_a_group_it_did_not_start(machine):
    supervisor, _ = machine
    with pytest.raises(Refused, match="not an unreaped child"):
        supervisor.syscalls.killpg(os.getpgrp(), 0)


def test_syscalls_refuses_a_reaped_child(machine):
    supervisor, _ = machine
    supervisor.run(sh("exit 0"))
    with pytest.raises(Refused, match="not an unreaped child"):
        supervisor.syscalls.killpg(supervisor.children[0].pid, 0)


@pytest.mark.parametrize("target", [0, 1, -1])
def test_syscalls_refuses_a_group_of_one_or_less(machine, target):
    real = machine[0].syscalls
    real._unreaped.add(target)
    with pytest.raises(Refused, match="not one to signal"):
        real.killpg(target, 0)


def test_syscalls_refuses_this_processs_own_pid_or_group(machine, monkeypatch):
    real = machine[0].syscalls
    real._unreaped.add(os.getpid())
    with pytest.raises(Refused, match="this process's own"):
        real.killpg(os.getpid(), 0)
    pid, handle = real.spawn(sh("exec /bin/sleep 60"))
    child = Child(pid, handle, sh("exec /bin/sleep 60"), real.now())
    monkeypatch.setattr(os, "getpgrp", lambda: pid)
    with pytest.raises(Refused, match="this process's own"):
        real.killpg(pid, signal.SIGKILL)
    monkeypatch.undo()
    real.killpg(pid, signal.SIGKILL)
    wait_for_end(real, child)
    real.reap(child)


MOVES_TO_ANOTHER_GROUP = """
import os, sys, time
os.setpgid(0, int(sys.argv[1]))
time.sleep(60)
"""


def test_syscalls_refuses_a_child_that_no_longer_leads_its_group(machine):
    real = machine[0].syscalls
    leader_call = sh("exec /bin/sleep 60")
    leader_pid, leader_handle = real.spawn(leader_call)
    leader = Child(leader_pid, leader_handle, leader_call, real.now())
    mover_call = Call(
        "mover", (sys.executable, "-c", MOVES_TO_ANOTHER_GROUP, str(leader_pid)), 30, 1
    )
    mover_pid, mover_handle = real.spawn(mover_call)
    mover = Child(mover_pid, mover_handle, mover_call, real.now())
    deadline = time.monotonic() + 20
    while os.getpgid(mover_pid) != leader_pid:
        assert time.monotonic() < deadline, "the child never changed group"
        time.sleep(0.05)
    with pytest.raises(Refused, match="no longer leads its group"):
        real.killpg(mover_pid, signal.SIGTERM)
    assert real.ended(mover) is None  # nothing was sent
    # Both are now in the leader's group, which one KILL ends.
    real.killpg(leader_pid, signal.SIGKILL)
    for child in (mover, leader):
        wait_for_end(real, child)
        real.reap(child)


def test_a_reap_that_fails_still_forgets_the_child(machine, monkeypatch):
    real = machine[0].syscalls
    call = sh("exit 0")
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    wait_for_end(real, child)
    waitid = os.waitid

    def failing_waitid(idtype, ident, options):
        if not options & os.WNOWAIT:
            raise ChildProcessError("waitid failed")
        return waitid(idtype, ident, options)

    monkeypatch.setattr(os, "waitid", failing_waitid)
    with pytest.raises(ChildProcessError):
        real.reap(child)
    with pytest.raises(Refused, match="not an unreaped child"):
        real.killpg(pid, 0)
    monkeypatch.undo()
    waitid(os.P_PID, pid, os.WEXITED)


# The harness itself (R-PROC-16): refusals before the call.


@pytest.mark.parametrize(
    "send",
    [
        lambda: os.kill(1, 0),
        lambda: os.kill(-1, 0),
        lambda: os.kill(0, 0),
        lambda: os.kill(os.getpid(), 0),
        lambda: os.kill(-os.getpgrp(), 0),
        lambda: os.killpg(0, 0),
        lambda: os.killpg(os.getpgrp(), 0),
        lambda: signal.pthread_kill(threading.get_ident(), 0),
        lambda: os.pidfd_open(1),
        lambda: signal.pidfd_send_signal(0, 0),
    ],
    ids=[
        "kill 1",
        "kill -1",
        "kill 0",
        "kill self",
        "kill own group",
        "killpg 0",
        "killpg own group",
        "pthread_kill",
        "pidfd_open 1",
        "pidfd_send_signal",
    ],
)
def test_the_harness_refuses_a_signal_to_a_target_not_started_here(send):
    with pytest.raises(RuntimeError, match="refused"):
        send()


def test_the_harness_refuses_a_pidfd_number_reused_for_another_process(machine):
    # A pidfd the harness opened is closed, and its number then holds a
    # pidfd it never opened (to a child of this run, so nothing outside
    # could be reached even if the check failed): the send is refused.
    real = machine[0].syscalls
    calls = [sh("exec /bin/sleep 60"), sh("exec /bin/sleep 60")]
    children = [Child(*real.spawn(call), call, real.now()) for call in calls]
    # The descriptors this test opened and has not closed: a failure
    # closes them too, so none stays in the session's PIDFDS.
    still_open = []
    try:
        number = os.pidfd_open(children[0].pid)
        still_open.append(number)
        signal.pidfd_send_signal(number, 0)
        os.close(still_open.pop())
        # The real pidfd_open, which the harness's replacement wraps (its
        # globals are the harness's namespace): this pidfd is not recorded.
        unrecorded = os.pidfd_open.__globals__["_pidfd_open"]
        foreign = unrecorded(children[1].pid)
        still_open.append(foreign)
        if foreign != number:
            os.dup2(foreign, number, inheritable=False)
            still_open.append(number)
            os.close(foreign)
            still_open.remove(foreign)
        with pytest.raises(RuntimeError, match="refused"):
            signal.pidfd_send_signal(number, 0)
    finally:
        for fd in still_open:
            os.close(fd)
        for child in children:
            real.killpg(child.pid, signal.SIGKILL)
            wait_for_end(real, child)
            real.reap(child)


def test_the_harness_refuses_a_pidfd_for_a_pid_already_reaped(machine):
    # Once reaped, a child's PID number may be given to another process:
    # the harness opens no pidfd for it (without the check, this raises
    # ProcessLookupError, the PID being free, not the harness's refusal).
    real = machine[0].syscalls
    call = sh("exit 0")
    child = Child(*real.spawn(call), call, real.now())
    wait_for_end(real, child)
    assert real.reap(child) == 0
    with pytest.raises(RuntimeError, match="refused"):
        os.pidfd_open(child.pid)


def test_the_harness_lets_a_signal_to_a_started_child_through(machine):
    real = machine[0].syscalls
    call = sh("exec /bin/sleep 60")
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    os.kill(pid, 0)
    real.killpg(pid, signal.SIGKILL)
    wait_for_end(real, child)
    assert real.reap(child) == -signal.SIGKILL
