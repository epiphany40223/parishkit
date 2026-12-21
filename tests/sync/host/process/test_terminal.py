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
import re  # noqa: E402
import select  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import syscalls  # noqa: E402
from parishkit.hosttools.supervise import Call, NoTerminal  # noqa: E402

from .harness import HARNESS  # noqa: E402

# The source tree: syscalls is in src/parishkit/hosttools.
SOURCE = str(Path(syscalls.__file__).resolve().parents[2])

# Every tool's start, after the harness: a prepared Supervisor whose
# reports, and the tool's results, reach the terminal as RESULT lines.
PRELUDE = """
import json, os, signal, sys, time
from parishkit.hosttools import supervise, syscalls


def say(**fields):
    os.write(1, ("RESULT " + json.dumps(fields) + "\\n").encode())


def foreground():
    return os.tcgetpgrp(0) == os.getpgrp()


sup = supervise.Supervisor(syscalls.Syscalls(), lambda text: say(report=text), held=())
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
                fields = json.loads(self.shown[start + len(b"RESULT ") : end])
                assert "harness" not in fields, fields["harness"]
                return fields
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


# An answer at the terminal (B-13, B-14; task 7.1d): the host's
# ``answer``, through standard input's terminal opened again.
ASK = """
import fcntl, struct, termios
from parishkit.hosttools import host
from parishkit.sync.host import oneoff


def asked(limit=20):
    # Ask through the real host; how it ended, as a result's fields.
    try:
        got = host.Host(oneoff.check, sup).answer("the confirmation", "go on? ", limit)
        return {"answer": got}
    except supervise.Interrupted as error:
        return {"interrupted": error.signum}
    except (supervise.Unanswered, supervise.BadAnswer, NoTerminal) as error:
        return {"refused": type(error).__name__, "said": str(error)}


def ask(limit=20):
    # Ask, and say how it ended.
    say(**asked(limit))


def left():
    # The bytes a read of the terminal still finds.
    fd = host.terminal_input("what is left")
    try:
        return len(os.read(fd, 4096))
    except BlockingIOError:
        return 0


def queued(fd):
    # The bytes the terminal holds, typed and not read (TIOCINQ).
    return struct.unpack("i", fcntl.ioctl(fd, termios.TIOCINQ, bytes(4)))[0]


def typed(fd, count):
    # Wait until the terminal holds ``count`` typed bytes. The deadline
    # guards against a stuck harness only (#2225): it is no assertion
    # about latency, and passing it fails the test, saying so.
    waited = time.monotonic() + 10
    while queued(fd) < count:
        if time.monotonic() >= waited:
            say(
                harness="the typed bytes were not queued within 10 s: "
                "harness timing, not the tool"
            )
            sys.exit(98)
        time.sleep(0.01)


NoTerminal = supervise.NoTerminal
"""
END = "\nsys.exit(sup.exit_status())\n"
TOOL_OPENS_ITS_TERMINAL_AGAIN = (
    ASK
    + """
fd = host.terminal_input("the question")
say(
    terminal=os.isatty(fd),
    same=os.fstat(fd).st_rdev == os.fstat(0).st_rdev,
    own=fd > 2,
    blocking=os.get_blocking(fd),
    writes=fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDWR,
    inheritable=os.get_inheritable(fd),
    standard_input_blocking=os.get_blocking(0),
    left=-1 if os.get_blocking(fd) else left(),
)
"""
    + END
)


def test_standard_inputs_terminal_opens_again_without_blocking(terminal):
    # /proc/self/fd/0 of a pty's slave: the same terminal, in an open
    # file description of the tool's own, whose read never waits and
    # which the question is written to; standard input itself stays as
    # it was.
    tool = terminal(TOOL_OPENS_ITS_TERMINAL_AGAIN)
    assert tool.result() == {
        "terminal": True,
        "same": True,
        "own": True,
        "blocking": False,
        "writes": True,
        "inheritable": False,
        "standard_input_blocking": True,
        "left": 0,
    }
    assert tool.finish() == 0


# What the shell the tool returns to would find: the bytes the terminal
# still holds (TIOCINQ), then what a read of it gives.
NOTHING_LEFT = "say(queued=queued(0), left=left())"


@pytest.mark.parametrize(
    ("typed", "result", "status", "queued"),
    [
        (b"yes\n", {"answer": "yes"}, 0, 4),
        (b" \xc3\xa9t\xc3\xa9\n", {"answer": " été"}, 0, 6),
        (b"\n", {"answer": ""}, 0, 1),
        # A second line pasted with the answer must not stay queued.
        (b"yes\necho boo\n", {"answer": "yes"}, 0, 13),
        # Ctrl-D is the end of input; Ctrl-C ends the wait at once.
        (b"\x04", {"answer": None}, 0, 0),
        # Ctrl-D ends one read: the line pasted after it (9 bytes; the
        # terminal does not count Ctrl-D itself) must not stay queued.
        (b"\x04echo boo\n", {"answer": None}, 0, 9),
        (b"\x03", {"interrupted": signal.SIGINT}, 128 + signal.SIGINT, 0),
    ],
    ids=[
        *("a-line", "utf-8", "an-empty-line", "a-line-then-another"),
        *("ctrl-d", "ctrl-d-then-a-line", "ctrl-c"),
    ],
)
def test_an_answer_is_read_at_the_terminal(terminal, typed, result, status, queued):
    held = READ_ONCE_TYPED.format(typed=queued)
    tool = terminal(ASK + held + "ask()\n" + NOTHING_LEFT + END)
    tool.expect(b"go on? ")
    tool.type(typed)
    assert tool.result() == result
    assert tool.result() == {"queued": 0, "left": 0}
    assert tool.finish() == status


# The question's write (task 7.1e1): to the terminal the answer comes
# from, once, never waiting. Standard output is made a pipe for the
# question, as under "| tee", and put back for the result.
TOOL_ASKS_WITH_ITS_OUTPUT_PIPED = """
reader, writer = os.pipe()
kept = os.dup(1)
os.dup2(writer, 1)
found = asked()
os.dup2(kept, 1)
os.close(writer)
say(piped=os.read(reader, 4096).decode(), **found)
"""


def test_the_question_goes_to_the_terminal_and_not_to_a_piped_standard_output(
    terminal,
):
    tool = terminal(ASK + TOOL_ASKS_WITH_ITS_OUTPUT_PIPED + END)
    tool.expect(b"go on? ")
    tool.type(b"yes\n")
    # The pipe's writers are closed, so its read ends: it held nothing.
    assert tool.result() == {"piped": "", "answer": "yes"}
    assert tool.finish() == 0


NO_OUTPUT = (
    "the confirmation could not be asked: the terminal took no output within "
    "its limit (2.0 s; stopped with Ctrl-S, which Ctrl-Q undoes, or full)"
)
# Output stopped as Ctrl-S stops it (TCOOFF), then started again so
# that the result can be said. The 2 s limit here and in the full
# node is waited out, the write tried again meanwhile (#2225): short,
# to stay well inside the tier P job's step, yet several tries long.
TOOL_ASKS_WITH_ITS_OUTPUT_STOPPED = """
termios.tcflow(0, termios.TCOOFF)
began = time.monotonic()
found = asked(2)
termios.tcflow(0, termios.TCOON)
say(waited=time.monotonic() - began >= 2, **found)
"""


def test_a_terminal_whose_output_is_stopped_refuses_the_question_at_its_limit(
    terminal,
):
    # The write is tried again until the limit, never shown, then
    # refused; a question counted as shown would end Unanswered.
    tool = terminal(ASK + TOOL_ASKS_WITH_ITS_OUTPUT_STOPPED + NOTHING_LEFT + END)
    assert tool.result() == {"waited": True, "refused": "NoTerminal", "said": NO_OUTPUT}
    assert tool.result() == {"queued": 0, "left": 0}
    assert tool.finish() == 0 and b"go on?" not in tool.shown


# Nobody reads the terminal until the tool has asked (it makes MARKER
# then), so it fills. The kernel moves what it holds on toward its
# reader for a while, freeing room, so it is filled again a tenth of a
# second apart until a round takes nothing. Both bounds guard a stuck
# harness only (#2225), and passing one fails the node, saying so.
TOOL_ASKS_WITH_ITS_TERMINAL_FULL = """
fd = host.terminal_input("filling the terminal")


def stuck(why):
    # A stuck harness: say so once the test reads (MARKER), and fail.
    open(MARKER, "w").close()
    say(harness=why)
    sys.exit(98)


def fill():
    # Write until the terminal takes no more: how much it took.
    taken = 0
    try:
        while taken < 64 * 1024 * 1024:
            taken += os.write(fd, b"x" * 4096)
    except BlockingIOError:
        return taken
    stuck("the terminal took 64 MiB and was not full")


fill()
settling = time.monotonic() + 10
while fill():
    if time.monotonic() >= settling:
        stuck("the terminal did not settle full within 10 s")
    time.sleep(0.1)
os.close(fd)
found = asked(2)
with open(MARKER, "w"):
    pass
say(**found)
"""


def test_a_terminal_that_is_full_refuses_the_question_at_its_limit(terminal, tmp_path):
    """A terminal filled until it takes nothing either stays full for the
    whole limit, and the question is refused with nothing of it shown, or
    frees room within it and shows the question whole, which then ends
    unanswered. Both are real: even settled, the kernel's flush_to_ldisc
    work can move what the terminal holds on toward its reader, freeing
    room, at any moment (seen on CI, #2225). Either way the question is
    shown once and whole or not at all: a part, a second try, or the
    question after a part fails the node. The newline after a question
    left unanswered is best effort, so it may be missing if the
    terminal is full again by then. A part written (CutShort)
    cannot be made on a real terminal, whose room frees in chunks, so
    tier L proves it."""
    marker = tmp_path / "asked"
    setting = f"MARKER = {str(marker)!r}\n"
    tool = terminal(ASK + setting + TOOL_ASKS_WITH_ITS_TERMINAL_FULL + END)
    appears(marker)
    found = tool.result()
    assert tool.finish() == 0
    # What the terminal showed after the filler and before the result.
    filler, _, _ = tool.shown.partition(b"RESULT ")
    tail = filler.lstrip(b"x")
    assert len(tail) < len(filler), filler[-16:]
    if found["refused"] == "NoTerminal":
        assert found["said"] == NO_OUTPUT
        assert tail == b"", tail
    else:
        unanswered(found, "2.0")
        assert tail in (b"go on? \r\n", b"go on? "), tail


# The real write, marked: at the question's first EAGAIN the tool makes
# MARKER, waits (bounded, in ``typed``) until BLIND bytes typed blind
# are queued, then makes MARKER.queued.
MARKED = """
show = host.show


def marked(what, fd, data):
    taken = show(what, fd, data)
    if not taken and not os.path.exists(MARKER):
        open(MARKER, "w").close()
        typed(fd, BLIND)
        open(MARKER + ".queued", "w").close()
    return taken


host.show = marked
"""


def appears(path):
    """Wait until ``path`` exists. The 20 s deadline guards against a
    stuck harness only (#2225): it is no assertion about latency, and
    passing it fails the test, saying so."""
    deadline = time.monotonic() + 20
    while not path.exists():
        assert time.monotonic() < deadline, f"no {path.name} within 20 s"
        time.sleep(0.01)


# Ctrl-S as the administrator types it (IXON): written to until the
# write is refused, so the question's first try finds output stopped.
TOOL_ASKS_AFTER_CTRL_S = """
say(ixon=bool(termios.tcgetattr(0)[0] & termios.IXON))
# Ctrl-S takes hold in milliseconds: 10 s guards a stuck harness only
# (#2225), and a question shown at once then fails the node.
probe, until = host.terminal_input("the probe"), time.monotonic() + 10
try:
    while time.monotonic() < until:
        os.write(probe, b"\\r")
        time.sleep(0.01)
except BlockingIOError:
    pass
ask()
"""


def test_ctrl_q_shows_the_question_and_a_line_typed_blind_never_answers(
    terminal, tmp_path
):
    # 7.1e1's review, S-1: the question waits for Ctrl-Q, within its
    # limit, and what was typed before it shows is discarded.
    marker = tmp_path / "blocked"
    setting = f"MARKER = {str(marker)!r}\nBLIND = 3\n"
    code = ASK + setting + MARKED + TOOL_ASKS_AFTER_CTRL_S + NOTHING_LEFT
    tool = terminal(code + END)
    assert tool.result() == {"ixon": True}
    tool.type(b"\x13")  # Ctrl-S
    appears(marker)
    tool.type(b"no\n\x11")  # typed blind, then Ctrl-Q
    tool.expect(b"go on? ")
    tool.type(b"yes\n")
    assert tool.result() == {"answer": "yes"}
    assert tool.result() == {"queued": 0, "left": 0}
    assert tool.finish() == 0
    # A write the stopped terminal refused showed nothing: shown once.
    assert tool.shown.count(b"go on? ") == 1


# Ctrl-C with NOFLSH set: INT reaches the tool's group and the kernel
# flushes nothing, so only the tool's own discard empties what was
# typed. The poll is made longer than the 20 s limit, so no discard
# between tries can empty it first: only the signal ends that wait,
# well before the limit (#2225).
TOOL_IS_STOPPED_ASKING = """
modes = termios.tcgetattr(0)
modes[3] |= termios.NOFLSH
termios.tcsetattr(0, termios.TCSANOW, modes)
supervise.SHOW_POLL = 30
termios.tcflow(0, termios.TCOOFF)
found = asked(20)
termios.tcflow(0, termios.TCOON)
say(**found)
"""


def test_a_ctrl_c_ends_the_wait_to_show_the_question_and_leaves_nothing_typed(
    terminal, tmp_path
):
    marker = tmp_path / "blocked"
    setting = f"MARKER = {str(marker)!r}\nBLIND = 9\n"
    code = ASK + setting + MARKED + TOOL_IS_STOPPED_ASKING + NOTHING_LEFT
    tool = terminal(code + END)
    appears(marker)
    tool.type(b"echo boo\n")  # typed blind
    appears(tmp_path / "blocked.queued")
    tool.type(b"\x03")  # Ctrl-C, while the tool waits to show the question
    assert tool.result() == {"interrupted": signal.SIGINT}
    assert tool.result() == {"queued": 0, "left": 0}
    assert tool.finish() == 128 + signal.SIGINT


def unanswered(found, limit):
    """Check a tool's result is ``Unanswered`` at ``limit``, as said, and
    that the time it says it spent is no less; it may be more on a busy
    machine, so nothing bounds it from above."""
    assert found["refused"] == "Unanswered"
    said = re.fullmatch(
        r"No answer to the confirmation came within its limit \((.*) s\); "
        r"gave up after (\d+\.\d) s\.",
        found["said"],
    )
    assert said and said[1] == limit and float(said[2]) >= float(limit)


def test_no_answer_ends_at_the_limit_saying_what_the_limit_and_the_time(terminal):
    tool = terminal(ASK + "ask(1)" + END)
    tool.expect(b"go on? ")
    unanswered(tool.result(), "1.0")
    # The question's line was ended (CR LF, as a terminal writes it).
    assert b"go on? \r\nRESULT " in tool.shown
    assert tool.finish() == 0


# The read is held back until the terminal has taken everything typed
# (``typed``, in ASK: bounded, and failing the test at its deadline), so
# the flush that follows the line finds what was typed after it.
READ_ONCE_TYPED = """
read_line = sup.syscalls.read_line


def once_typed(fd):
    # The real read, once everything typed is in the terminal.
    typed(fd, {typed})
    return read_line(fd)


sup.syscalls.read_line = once_typed
"""


@pytest.mark.parametrize(
    ("typed", "wrong"),
    [
        (b"y" * 256 + b"\necho boo\n", "longer than 255 bytes"),
        (b"y" * 3000 + b"\nreboot\n", "longer than 255 bytes"),
        (b"y\xff\nreboot\n", "not UTF-8 text"),
    ],
    ids=["256-bytes", "3000-bytes", "not-utf-8"],
)
def test_a_bad_answer_is_refused_and_nothing_typed_is_left(terminal, typed, wrong):
    # The whole line is read, and what was typed after it discarded: the
    # shell the tool returns to finds nothing.
    held = READ_ONCE_TYPED.format(typed=len(typed))
    tool = terminal(ASK + held + "ask()\n" + NOTHING_LEFT + END)
    tool.expect(b"go on? ")
    tool.type(typed)
    assert tool.result() == {
        "refused": "BadAnswer",
        "said": f"The answer to the confirmation was {wrong}.",
    }
    assert tool.result() == {"queued": 0, "left": 0}
    assert tool.finish() == 0


ASKS_ONCE_TYPED_AHEAD = """
say(ready=True)
early = host.terminal_input("the wait")
typed(early, 2)
os.close(early)
ask()
"""


def test_what_was_typed_before_the_question_is_not_its_answer(terminal):
    # The tool asks only once the terminal holds the line typed early.
    tool = terminal(ASK + ASKS_ONCE_TYPED_AHEAD + END)
    assert tool.result() == {"ready": True}
    tool.type(b"y\n")
    tool.expect(b"go on? ")
    tool.type(b"no\n")
    assert tool.result() == {"answer": "no"}
    assert tool.finish() == 0


TOOL_HAS_ITS_LINE_TAKEN = (
    ASK
    + """
await_input = sup.syscalls.await_input


def taken(fd, deadline):
    # The real wait, after which another reader takes the line.
    ready = await_input(fd, deadline)
    if ready:
        os.read(0, 4096)  # another reader of the terminal takes the line
    return ready


sup.syscalls.await_input = taken
ask(2)
"""
    + END
)


def test_a_line_another_reader_took_leaves_the_wait_bounded(terminal):
    tool = terminal(TOOL_HAS_ITS_LINE_TAKEN)
    tool.expect(b"go on? ")
    tool.type(b"yes\n")
    unanswered(tool.result(), "2.0")
    assert tool.finish() == 0


OTHER = "the confirmation needs an answer at a terminal, and the tool's standard"
BY_KEY = (
    "modes = termios.tcgetattr(0)\nmodes[3] &= ~termios.ICANON\n"
    "termios.tcsetattr(0, termios.TCSANOW, modes)"
)


@pytest.mark.parametrize(
    ("before", "said"),
    [
        ("os.dup2(os.open('/dev/null', os.O_RDONLY), 0)", OTHER),
        ("host.STANDARD_INPUT = os.ttyname(os.openpty()[1])", OTHER),
        ("host.STANDARD_INPUT = '/proc/self/fd/none'", OTHER),
        (BY_KEY, "the confirmation needs a terminal that gives its input a line at"),
        # A terminal as standard input that is not the controlling one.
        ("os.dup2(os.openpty()[1], 0)", "the confirmation needs the tool's own term"),
    ],
    ids=[
        *("not-a-terminal", "another-terminal", "cannot-be-opened"),
        *("a-key-at-a-time", "not-its-own-terminal"),
    ],
)
def test_a_terminal_that_cannot_be_asked_refuses_before_the_prompt(
    terminal, before, said
):
    # Standard input is not a terminal; what opens is another one, or
    # nothing; or it gives its input a key at a time.
    tool = terminal(ASK + before + "\nask(2)" + END)
    found = tool.result()
    assert found["refused"] == "NoTerminal" and found["said"].startswith(said)
    assert tool.finish() == 0 and b"go on?" not in tool.shown


def test_a_tool_in_the_background_refuses_an_answer_and_is_not_stopped(terminal):
    tool = terminal(ASK + "ask(2)" + END, foreground=False)
    assert tool.result() == {
        "refused": "NoTerminal",
        "said": "the confirmation needs the terminal; run it in the foreground",
    }
    # 99 would be a tool the terminal stopped (SIGTTIN, SIGTTOU).
    assert tool.finish() == 0 and b"go on?" not in tool.shown


def test_a_terminal_that_hung_up_reads_as_the_end_of_input():
    # In this process, on a pty of its own: the tools' results come
    # through their pty, so one whose other end closed could say nothing.
    # Closing a pty's master hangs its slave up, which on Linux then
    # reads 0 bytes; EIO, the other way a terminal that is gone reads,
    # is tier L's to prove (test_fakehost.py).
    master, slave = os.openpty()
    try:
        os.set_blocking(slave, False)
        real = syscalls.Syscalls()
        assert real.read_line(slave) is None  # nothing typed yet
        os.write(master, b"yes\n")
        assert select.select([slave], [], [], 10)[0]  # the terminal has it
        assert real.read_line(slave) == b"yes\n"
        os.close(master)
        master = None
        assert real.read_line(slave) == b""  # hung up: the end of input
    finally:
        os.close(slave)
        if master is not None:
            os.close(master)
