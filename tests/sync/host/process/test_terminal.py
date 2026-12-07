"""Terminal calls against a real pty (tier P; R-PROC-7, R-PROC-2).

Each tool here runs as under an interactive shell: a launcher, the
session leader of a fresh pty (its controlling terminal), starts the tool
in a group of its own, makes that the foreground group and waits for it,
noting if it stops. The tool's group then has a parent in the session in
another group, so it is not orphaned, and a tool that changed the terminal
from the background without blocking ``SIGTTOU`` would be stopped by it,
as under a real shell (an orphaned group would get EIO instead). The test
is the user at the keyboard: it reads what the terminal shows and types.
The launcher and the tool run the harness first, so their own signals
are held to it.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import contextlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import select  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.sync.host import syscalls  # noqa: E402
from parishkit.sync.host.supervise import Call, NoTerminal  # noqa: E402

from .harness import HARNESS  # noqa: E402

SOURCE = str(Path(syscalls.__file__).resolve().parents[3])

# Every tool's start, after the harness: a prepared Supervisor whose
# reports, and the tool's results, reach the terminal as RESULT lines.
PRELUDE = """
import json, os, signal, sys, time
from parishkit.sync.host import supervise, syscalls


def say(**fields):
    os.write(1, ("RESULT " + json.dumps(fields) + "\\n").encode())


def foreground():
    return os.tcgetpgrp(0) == os.getpgrp()


sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: say(report=text))
sup.prepare()
"""
# A tool the launcher hands the terminal waits, bounded, until it has it,
# as a shell's job does: the launcher can hand it over only once the
# tool's group exists.
AWAIT_THE_TERMINAL = """
waited = time.monotonic() + 10
while not foreground() and time.monotonic() < waited:
    time.sleep(0.01)
"""
# The launcher, as an interactive shell: it ignores the terminal's job
# control signals, starts the tool (argv[1]) in a group of its own with
# every signal at its default, makes that group the foreground one unless
# argv[2] is "0", and waits. A tool that stops is reported and the
# launcher ends (the kernel then resumes the tool's orphaned group).
LAUNCHER = """
import json, os, signal, sys


def say(**fields):
    os.write(1, ("RESULT " + json.dumps(fields) + "\\n").encode())


for signum in (signal.SIGTTOU, signal.SIGTTIN, signal.SIGTSTP, signal.SIGINT):
    signal.signal(signum, signal.SIG_IGN)
pid = os.posix_spawn(
    sys.executable,
    [sys.executable, "-c", sys.argv[1]],
    dict(os.environ),
    setpgroup=0,
    setsigmask=(),
    setsigdef=signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP},
)
if sys.argv[2] == "1":
    os.tcsetpgrp(0, pid)
_, status = os.waitpid(pid, os.WUNTRACED)
if os.WIFSTOPPED(status):
    say(tool_stopped=os.WSTOPSIG(status))
    sys.exit(99)
os.tcsetpgrp(0, os.getpgrp())  # SIGTTOU ignored, as a shell's is
sys.exit(os.waitstatus_to_exitcode(status))
"""


class Terminal:
    """A tool on a pty of its own, under a launcher that acts as its
    interactive shell: the launcher is the session leader, so the pty is
    its controlling terminal, and the tool runs in a group of its own,
    the foreground one unless ``foreground`` is False."""

    def __init__(self, code, foreground=True):
        self.master, slave = os.openpty()
        path = os.ttyname(slave)
        os.close(slave)
        # Opened without O_NOCTTY after setsid, the pty becomes the
        # launcher's controlling terminal, and so the tool's.
        actions = [
            (os.POSIX_SPAWN_OPEN, 0, path, os.O_RDWR, 0),
            (os.POSIX_SPAWN_DUP2, 0, 1),
            (os.POSIX_SPAWN_DUP2, 0, 2),
        ]
        tool = HARNESS + PRELUDE + (AWAIT_THE_TERMINAL if foreground else "") + code
        argv = [
            sys.executable,
            "-c",
            HARNESS + LAUNCHER,
            tool,
            "1" if foreground else "0",
        ]
        self.pid = os.posix_spawn(
            sys.executable,
            argv,
            {"PATH": "/usr/bin:/bin", "PYTHONPATH": SOURCE},
            file_actions=actions,
            setsid=True,
            setsigmask=(),
            setsigdef=syscalls.catchable_signals(),
        )
        self.shown = b""
        self.taken = 0  # how much of what was shown result() has used
        self.status = None

    def _read(self, timeout):
        """Read what the terminal shows, for at most ``timeout`` seconds;
        return False once nothing more can come."""
        ready, _, _ = select.select([self.master], [], [], timeout)
        if not ready:
            return True
        try:
            data = os.read(self.master, 4096)
        except OSError:  # EIO: every process holding the pty has gone
            return False
        self.shown += data
        return bool(data)

    def expect(self, text, seconds=20):
        """Wait, bounded, until the terminal has shown ``text``."""
        deadline = time.monotonic() + seconds
        while text not in self.shown:
            assert time.monotonic() < deadline, f"no {text!r} in {self.shown!r}"
            assert self._read(0.1), f"the tool ended before {text!r}: {self.shown!r}"

    def type(self, data):
        """Type ``data`` at the terminal's keyboard."""
        os.write(self.master, data)

    def result(self, seconds=20):
        """Wait for the tool's next RESULT line and return its fields."""
        deadline = time.monotonic() + seconds
        while True:
            start = self.shown.find(b"RESULT ", self.taken)
            end = self.shown.find(b"\n", start) if start >= 0 else -1
            if end >= 0:
                self.taken = end + 1
                return json.loads(self.shown[start + len(b"RESULT ") : end])
            assert time.monotonic() < deadline, f"no result in {self.shown!r}"
            assert self._read(0.1), f"the tool ended without one: {self.shown!r}"

    def finish(self, seconds=20):
        """Wait, bounded, for the launcher to end; return its exit status,
        the tool's."""
        deadline = time.monotonic() + seconds
        while True:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = os.waitstatus_to_exitcode(status)
                return self.status
            assert time.monotonic() < deadline, f"the tool did not end: {self.shown!r}"
            self._read(0.05)

    def close(self):
        """Stop a launcher a failed test left running, and close the pty.
        The tool, the launcher's child, is not this process's to signal:
        once the session leader is gone, the kernel sends the session's
        groups a hang-up, which the tool's run takes as an interrupt."""
        if self.status is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.master)


@pytest.fixture
def terminal():
    """Start tools on ptys of their own; each is stopped and closed after."""
    started = []

    def start(code, foreground=True):
        started.append(Terminal(code, foreground))
        return started[-1]

    yield start
    for each in started:
        each.close()


# A prompt the call reads at once: the hand-over is held back a second, so
# the call's read comes first and stops it (SIGTTIN); the SIGCONT after the
# hand-over resumes it.
TOOL_ASKS_A_QUESTION = """
real = sup.syscalls
hand_over = real.hand_over
states = []


def late(child):
    time.sleep(1)
    states.extend(syscalls.group_states(child.pid))
    hand_over(child)


real.hand_over = late
question = 'printf "name? "; read answer; printf "got [%s]\\n" "$answer"'
ask = supervise.Call("ask", ("/bin/sh", "-c", question), 20, 2, terminal=True)
ended = sup.run(ask)
say(status=ended.status, stopped_before="T" in states, foreground=foreground())
sys.exit(sup.exit_status())
"""


def test_a_terminal_call_reads_its_prompt_as_the_foreground_group(terminal):
    tool = terminal(TOOL_ASKS_A_QUESTION)
    tool.expect(b"name? ")
    tool.type(b"yes\n")
    tool.expect(b"got [yes]")
    assert tool.result() == {"status": 0, "stopped_before": True, "foreground": True}
    assert tool.finish() == 0


# The call says when it holds the terminal, then waits; the tool notes any
# SIGINT it gets itself, which a Ctrl-C at the call must not send it.
CALL_WAITS_AT_THE_TERMINAL = (
    "import os, time\n"
    "while os.tcgetpgrp(0) != os.getpgrp():\n"
    "    time.sleep(0.01)\n"
    "os.write(1, b'HOLDS THE TERMINAL\\n')\n"
    "time.sleep(60)\n"
)
TOOL_WAITS_ON_A_TERMINAL_CALL = f"""
got = []


def noting(signum, frame):
    got.append(signum)
    sup.interrupts.handle(signum)


signal.signal(signal.SIGINT, noting)
call = supervise.Call(
    "wait", (sys.executable, "-c", {CALL_WAITS_AT_THE_TERMINAL!r}), 30, 2, terminal=True
)
try:
    sup.run(call)
except supervise.Interrupted as interrupted:
    say(
        interrupted=interrupted.signum,
        tool_got=got,
        foreground=foreground(),
        left=syscalls.group_states(sup.children[0].pid),
    )
sys.exit(sup.exit_status())
"""


def test_a_ctrl_c_at_a_terminal_call_reaches_the_call_and_stops_the_run(terminal):
    tool = terminal(TOOL_WAITS_ON_A_TERMINAL_CALL)
    tool.expect(b"HOLDS THE TERMINAL")
    tool.type(b"\x03")
    assert tool.result() == {
        "interrupted": signal.SIGINT,
        "tool_got": [],
        "foreground": True,
        "left": [],
    }
    assert tool.finish() == 128 + signal.SIGINT


# Ctrl-Z at a terminal call stops the call's group, which the tool does
# not see. The call catches TERM to clean up, as a real program may: a
# stopped process runs no handler, so only the CONT that follows the
# stop's TERM lets it end in the grace rather than by KILL after it. (A
# TERM left at its default would end even a stopped process at once.)
CALL_CLEANS_UP_ON_TERM = (
    "import os, signal, time\n"
    "signal.signal(signal.SIGTERM, lambda signum, frame: os._exit(143))\n"
    "while os.tcgetpgrp(0) != os.getpgrp():\n"
    "    time.sleep(0.01)\n"
    "os.write(1, b'HOLDS THE TERMINAL\\n')\n"
    "time.sleep(60)\n"
)
TOOL_HAS_ITS_CALL_STOPPED = f"""
real = sup.syscalls
hand_over = real.hand_over


def noted(child):
    hand_over(child)
    say(call=child.pid)


real.hand_over = noted
call = supervise.Call(
    "wait", (sys.executable, "-c", {CALL_CLEANS_UP_ON_TERM!r}), 5, 20, terminal=True
)
ended = sup.run(call)
say(
    timed_out=ended.timed_out,
    status=ended.status,
    elapsed=ended.elapsed,
    foreground=foreground(),
)
sys.exit(sup.exit_status())
"""


def state_of(pid):
    """Return a process's state letter, from /proc."""
    stat = Path("/proc", str(pid), "stat").read_bytes()
    return stat.rsplit(b")", 1)[1].split()[0].decode()


def test_a_call_stopped_by_ctrl_z_is_resumed_by_its_stop(terminal):
    tool = terminal(TOOL_HAS_ITS_CALL_STOPPED)
    call = tool.result()["call"]
    tool.expect(b"HOLDS THE TERMINAL")
    tool.type(b"\x1a")  # Ctrl-Z
    deadline = time.monotonic() + 4
    while state_of(call) != "T":
        assert time.monotonic() < deadline, "Ctrl-Z did not stop the call"
        time.sleep(0.05)
    assert tool.result()["report"].startswith("wait did not finish within its limit")
    result = tool.result()
    # Ended by its own TERM handler, well inside the 20 s grace.
    assert result.pop("elapsed") < 5 + 10
    assert result == {"timed_out": True, "status": 143, "foreground": True}
    assert tool.finish() == 0


TOOL_TIMES_OUT_A_TERMINAL_CALL = """
ended = sup.run(supervise.Call("sleep", ("/bin/sleep", "60"), 1, 1, terminal=True))
say(timed_out=ended.timed_out, status=ended.status, foreground=foreground())
sys.exit(sup.exit_status())
"""


def test_a_terminal_call_keeps_its_limit_and_the_terminal_comes_back(terminal):
    tool = terminal(TOOL_TIMES_OUT_A_TERMINAL_CALL)
    result = tool.result()
    assert result.pop("report").startswith("sleep did not finish within its limit")
    assert tool.result() == {
        "timed_out": True,
        "status": -signal.SIGTERM,
        "foreground": True,
    }
    assert tool.finish() == 0


# A call that has ended before the hand-over: its leader is unreaped, so
# its group still exists and takes the terminal.
TOOL_RUNS_A_CALL_THAT_ENDS_AT_ONCE = """
real = sup.syscalls
hand_over = real.hand_over


def late(child):
    while real.ended(child) is None:
        time.sleep(0.01)
    hand_over(child)


real.hand_over = late
ended = sup.run(supervise.Call("true", ("/bin/true",), 10, 1, terminal=True))
say(status=ended.status, foreground=foreground())
sys.exit(sup.exit_status())
"""


def test_a_call_that_ended_before_the_hand_over_still_gets_and_gives_back(
    terminal,
):
    tool = terminal(TOOL_RUNS_A_CALL_THAT_ENDS_AT_ONCE)
    assert tool.result() == {"status": 0, "foreground": True}
    assert tool.finish() == 0


# A tool in the background of its terminal: the launcher keeps the
# foreground group its own, as a shell does for a job started with "&".
TOOL_IN_THE_BACKGROUND = """
try:
    sup.run(supervise.Call("true", ("/bin/true",), 10, 1, terminal=True))
except supervise.NoTerminal as refusal:
    say(refused=str(refusal), started=len(sup.children), foreground=foreground())
    sys.exit(3)
"""


def test_a_tool_in_the_background_refuses_a_terminal_call(terminal):
    tool = terminal(TOOL_IN_THE_BACKGROUND, foreground=False)
    assert tool.result() == {
        "foreground": False,
        "refused": "true needs the terminal; run it in the foreground",
        "started": 0,
    }
    assert tool.finish() == 3


TOOL_WITHOUT_A_TERMINAL = """
try:
    sup.run(supervise.Call("true", ("/bin/true",), 10, 1, terminal=True))
except supervise.NoTerminal as refusal:
    say(refused=str(refusal), started=len(sup.children))
"""


def test_a_tool_without_a_terminal_refuses_a_terminal_call(machine, output):
    # Started as any call, so its standard input is /dev/null; the refusal
    # comes before anything starts.
    supervisor, _ = machine
    code = HARNESS + PRELUDE + TOOL_WITHOUT_A_TERMINAL
    call = Call(
        "tool",
        (sys.executable, "-c", code),
        30,
        2,
        (("PYTHONPATH", SOURCE),),
        output=output.fileno(),
    )
    assert supervisor.run(call).status == 0
    output.seek(0)
    text = output.read().decode()
    assert text.startswith("RESULT "), text
    assert json.loads(text[len("RESULT ") :]) == {
        "refused": "true needs a terminal, and the tool's standard input is "
        "not one (piped or redirected?): run it directly in a terminal",
        "started": 0,
    }


@pytest.mark.parametrize(
    ("descriptor", "name"),
    [(0, "standard input"), (1, "standard output"), (2, "standard error")],
)
def test_a_terminal_call_needs_all_three_standard_descriptors_on_a_terminal(
    monkeypatch, descriptor, name
):
    # The call keeps the tool's standard input, output and error, so all
    # three must be the terminal (under "| tee", standard output is not).
    call = Call("true", ("/bin/true",), 1, 1, terminal=True)
    monkeypatch.setattr(os, "tcgetpgrp", lambda fd: os.getpgrp())
    monkeypatch.setattr(os, "isatty", lambda fd: True)
    syscalls.check_foreground(call)  # the control: all three are
    monkeypatch.setattr(os, "isatty", lambda fd: fd != descriptor)
    with pytest.raises(NoTerminal, match=f"the tool's {name} is not one"):
        syscalls.check_foreground(call)


# A call that turns echo off for a password prompt and dies there: the
# terminal's modes are put back with the terminal, so the user's shell is
# not left without echo.
TOOL_LOSES_ECHO_AT_A_PROMPT = """
import termios


def echo():
    return bool(termios.tcgetattr(0)[3] & termios.ECHO)


before = echo()
prompt = "stty -echo; echo ECHO OFF; exec /bin/sleep 60"
call = supervise.Call("ask", ("/bin/sh", "-c", prompt), 30, 2, terminal=True)
try:
    sup.run(call)
except supervise.Interrupted as interrupted:
    say(
        interrupted=interrupted.signum,
        before=before,
        after=echo(),
        foreground=foreground(),
    )
sys.exit(sup.exit_status())
"""


def test_a_call_killed_at_a_password_prompt_leaves_echo_on(terminal):
    tool = terminal(TOOL_LOSES_ECHO_AT_A_PROMPT)
    tool.expect(b"ECHO OFF")
    tool.type(b"\x03")
    assert tool.result() == {
        "interrupted": signal.SIGINT,
        "before": True,
        "after": True,
        "foreground": True,
    }
    assert tool.finish() == 128 + signal.SIGINT
