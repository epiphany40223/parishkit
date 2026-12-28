"""The installer's questions in a terminal that sudo made (#3215, #4080).

sudo starts a command in the background of a terminal of its own if one of its
standard descriptors is a pipe: ``curl … | sudo bash``, ``sudo INSTALLER |
tee``. It brings the command forward once that is stopped for touching the
terminal. The installer's real code (``Host.answer``) asks here, below a
``MONITOR`` that does what sudo's own does, in both its forms: Ubuntu 24.04's
sudo wakes the whole process group (sudo 1.9.15, ``exec_monitor.c``), Ubuntu
26.04's sudo-rs only the command itself (0.2.13, ``use_pty/monitor.rs``). The
real sudo is the "Stewardship install" workflow's. The server and its programs
are ``test_install_script``'s stand-ins.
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

import json
import select
import signal
import subprocess
import time

import pytest

from .test_install_script import BASH, ROOT, Server, script  # noqa: F401 (a fixture)

pytestmark = pytest.mark.container_only

STUCK, EARLY = 99, 0.1
QUESTION = b"A word: "
# The stand-in for the installer: the very process that the script started
# runs the real code, which asks one question.
PYTHON = f"""\
#!{sys.executable} -IS
import os, sys
python, asks = sys.executable, os.path.dirname(sys.argv[0]) + "/../asks.py"
os.execve(python, [python, asks, *sys.argv[1:]], {{"PYTHONPATH": "{ROOT}/src"}})
"""
ASKS = """\
import json, os, sys
from parishkit.hosttools import host, supervise, syscalls
sup = supervise.Supervisor(syscalls.Syscalls(), print, held=())
sup.prepare()
if "--at-once" in sys.argv:
    syscalls.SETTLE = 0
note = {"given": sys.argv[1:]}
try:
    note["answer"] = host.Host(lambda *a: None, sup).answer("a word", "A word: ", 30)
except (supervise.Interrupted, supervise.NoTerminal) as error:
    note["ended"] = f"{type(error).__name__}: {error}"
with open(os.path.dirname(__file__) + "/asked.json", "w") as asked:
    json.dump(note, asked)
print("the end", flush=True)
sys.exit(3)
"""
# Runs a command as sudo's monitor does: the leader of a session with the
# terminal, and the command in a group of its own, in the background. It
# signals only that child, or its group while it is unreaped. ``wakes`` is what
# it does once the command is stopped: "group" and "command" as the two sudos;
# "shell" as one whose own line editing had the terminal until "fg"; "term" as
# a person who ends it instead. With "orphan" nobody could wake the command:
# it is the session's leader itself, and another group has the foreground. With
# "ignored" nothing stops the command, since it ignores the signal.
MONITOR = """\
import os, signal, subprocess, sys, termios, time
wakes, terminal, limit, given, log, *command = sys.argv[1:]
terminal = os.open(terminal, os.O_RDWR)
modes = termios.tcgetattr(terminal)
if wakes == "shell":
    by_key = termios.tcgetattr(terminal)
    by_key[3] &= ~(termios.ICANON | termios.ECHO)
    termios.tcsetattr(terminal, termios.TCSANOW, by_key)
stdin, stdout = terminal, terminal
if given:
    with open(given) as piped:
        stdin = subprocess.Popen(
            ["/bin/cat"], stdin=piped, stdout=subprocess.PIPE
        ).stdout
if log:
    # In a session of its own, so that only its input's end ends it.
    tee = subprocess.Popen(
        ["/usr/bin/tee", log], stdin=subprocess.PIPE, stdout=terminal,
        start_new_session=True,
    )
    stdout = tee.stdin
if wakes == "orphan":
    ends, held = os.pipe()
    other = subprocess.Popen(["/bin/cat"], stdin=ends, process_group=0)
    signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    os.tcsetpgrp(terminal, other.pid)
    signal.signal(signal.SIGTTOU, signal.SIG_DFL)
    os.set_inheritable(held, True)  # the other ends when the command does
    os.dup2(terminal, 0)
    os.dup2(stdout if stdout == terminal else stdout.fileno(), 1)
    os.execv(command[0], command)
if wakes == "ignored":
    signal.signal(signal.SIGTTOU, signal.SIG_IGN)
child = subprocess.Popen(
    command, stdin=stdin, stdout=stdout, stderr=terminal, process_group=0
)
if log:
    tee.stdin.close()
# Only now, or every child would ignore it too.
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
end = time.monotonic() + float(limit)
while time.monotonic() < end:
    pid, status = os.waitpid(child.pid, os.WNOHANG | os.WUNTRACED)
    if pid and os.WIFSTOPPED(status):
        print(signal.Signals(os.WSTOPSIG(status)).name, flush=True)
        if wakes == "term":
            os.kill(child.pid, signal.SIGTERM)
        else:
            termios.tcsetattr(terminal, termios.TCSANOW, modes)
            os.tcsetpgrp(terminal, child.pid)
        if wakes in ("group", "shell"):
            os.killpg(child.pid, signal.SIGCONT)
        else:
            os.kill(child.pid, signal.SIGCONT)
    elif pid:
        if log:
            tee.wait(10)
        os._exit(os.waitstatus_to_exitcode(status))
    time.sleep(0.02)
# Its end hangs up the terminal, which ends the child's group.
os._exit(STUCK)
"""


@pytest.fixture
def server(tmp_path, script):  # noqa: F811
    """A server whose terminal is the test's own, and whose Python asks."""
    server = Server(tmp_path, script, terminal=True)
    server.program(server.bin / "python3", PYTHON)
    (tmp_path / "asks.py").write_text(ASKS)
    return server


def at_a_terminal(server, wakes, *given, tee=False, limit=60):
    """Run the script (``curl | sudo bash``), or with ``tee`` the installer
    alone with its output piped there, below the monitor; answer its question
    if it comes. Its status, each signal that stopped it, and what the
    terminal showed.

    A line typed too early arrives ``EARLY`` seconds after the command was
    woken, since sudo passes it on only then."""
    server.ready()
    piped, log, command = server.folder / "script.sh", "", [BASH, "-s", "--"]
    piped.write_text(server.script)
    if tee:
        piped, log = "", server.folder / "install.log"
        command = [str(server.bin / "python3")]
    monitor = server.folder / "monitor.py"
    monitor.write_text(MONITOR.replace("STUCK", str(STUCK)))
    ours, theirs = os.openpty()
    shown, stopped, typed, end = b"", b"", False, time.monotonic() + limit + 30
    try:
        run = subprocess.Popen(
            [sys.executable, "-IS", str(monitor), wakes, os.ttyname(theirs)]
            + [str(limit), str(piped), str(log), *command, *given],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
        said = run.stdout.fileno()
        # The monitor ends by itself, at its limit at the latest.
        while run.poll() is None:
            assert time.monotonic() < end, shown
            ready = select.select([ours, said], [], [], 0.05)[0]
            if said in ready and (signals := os.read(said, 4096)):
                stopped += signals
                time.sleep(EARLY)
                os.write(ours, b"early\n")
            if ours in ready:
                shown += os.read(ours, 4096)
            if QUESTION in shown and not typed:
                typed = True
                os.write(ours, b"typed\n")
        while select.select([ours], [], [], 0)[0]:
            shown += os.read(ours, 4096)
        stopped += run.stdout.read()
        run.stdout.close()
    finally:
        os.close(ours)
        os.close(theirs)
    return run.returncode, stopped.decode().split(), shown


def asked(server):
    """What the stand-in for the installer noted."""
    return json.loads((server.folder / "asked.json").read_text())


@pytest.mark.parametrize("wakes", ["group", "command", "shell"])
@pytest.mark.parametrize("tee", [False, True], ids=["curl", "tee"])
def test_it_comes_to_the_foreground_and_asks(server, wakes, tee):
    """Whichever way it is woken, stopped once, with its status its own. A
    shell's own modes from before "fg" are never put back, and what was typed
    before the question does not answer it."""
    status, stopped, shown = at_a_terminal(server, wakes, "--answers", "/a b", tee=tee)
    assert (status, stopped) == (3, ["SIGTTOU"]), shown
    found = asked(server)
    assert found["answer"] == "typed", shown
    assert found["given"][-2:] == ["--answers", "/a b"]
    assert shown.count(QUESTION) == 1


@pytest.mark.parametrize("wakes", ["group", "command"])
def test_without_the_short_wait_early_typing_would_answer(server, wakes):
    """What ``syscalls.SETTLE`` is for, and that the test above can fail."""
    _, _, shown = at_a_terminal(server, wakes, "--at-once", tee=True)
    assert asked(server)["answer"] == "early", shown


def test_the_log_has_neither_the_question_nor_the_answer(server):
    """The question goes to the terminal alone, so ``tee`` can neither hold it
    back nor keep what was typed."""
    _, _, shown = at_a_terminal(server, "group", tee=True)
    assert QUESTION + b"typed" in shown and b"the end" in shown
    assert (server.folder / "install.log").read_text() == "the end\n"


@pytest.mark.parametrize(
    ("wakes", "stopped", "ended"),
    [
        # A signal while it is stopped ends it as any (128 and its number is
        # the real installer's status).
        ("term", ["SIGTTOU"], "Interrupted: "),
        # The system gives an error, and the refusal is the old one.
        ("orphan", [], "NoTerminal: a word needs the terminal; run it in the fore"),
        ("ignored", [], "NoTerminal: a word needs the terminal; run it in the fore"),
    ],
)
def test_without_the_foreground_it_ends_and_never_asks(server, wakes, stopped, ended):
    status, signals, shown = at_a_terminal(server, wakes, tee=True)
    assert (status, signals) == (3, stopped), shown
    assert asked(server)["ended"].startswith(ended)
    assert QUESTION not in shown


@pytest.mark.parametrize(("wakes", "ends"), [("group", 3), ("command", STUCK)])
def test_the_script_must_become_the_installer(server, wakes, ends):
    """Why it ends with ``exec``: one form of sudo wakes no child."""
    last = f'exec {server.bin}/python3 -IS "$folder/$installer" "$@"'
    assert server.script.count(last) == 1
    # Not the shell's last command, or bash would become it by itself; and
    # without the clean-up, whose stand-in for rm would read the terminal.
    child = last.removeprefix("exec ") + "; trap - EXIT; exit 3"
    server.script = server.script.replace(last, child)
    status, stopped, shown = at_a_terminal(server, wakes, limit=10)
    assert (status, stopped) == (ends, ["SIGTTOU"]), shown


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_leaves_nothing(server, how):
    """The downloads go too when it is ended half-way."""
    server.world["slow"] = ["curl"]
    server.ready()
    child = subprocess.Popen(
        [BASH, "-s", "--"], stdin=subprocess.PIPE, env={}, process_group=0
    )
    with child:
        child.stdin.write(server.script.encode())
        child.stdin.close()
        end = time.monotonic() + 60
        while not (server.folder / "slow").exists():
            assert time.monotonic() < end and child.poll() is None
            time.sleep(0.02)
        assert len(server.left) == 1
        # As a terminal does: the whole group, whose leader is not yet reaped.
        os.killpg(child.pid, how)
        assert child.wait(60) != 0
    assert "python3" not in server.names
    assert server.left == []
