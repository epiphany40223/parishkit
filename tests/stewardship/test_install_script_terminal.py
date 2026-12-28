"""The one-command script at a terminal that sudo made (HT-R-008, #3215).

``curl … | sudo bash`` runs the script in the background of a terminal of
sudo's own, where the installer refuses to ask. sudo brings a command forward
once it is stopped for touching that terminal. ``MONITOR`` does what sudo's
own monitor does, in both its forms: Ubuntu 24.04's sudo wakes the whole
process group (sudo 1.9.15, ``exec_monitor.c``), Ubuntu 26.04's sudo-rs only
the command itself (0.2.13, ``use_pty/monitor.rs``). The real sudo is the
"Stewardship install" workflow's. The server and its programs are
``test_install_script``'s stand-ins.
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

import re
import signal
import subprocess
import time

import pytest

from .test_install_script import BASH, Server, script  # noqa: F401 (a fixture)

pytestmark = pytest.mark.container_only

STUCK = 99
# Runs ``bash`` on the script as sudo's monitor runs a command: the leader of
# a session with the terminal, and the command in a group of its own, in the
# background. It signals only that child, or its group while it is unreaped.
MONITOR = """\
import os, signal, subprocess, sys, time
wakes, terminal, script, bash, limit, *given = sys.argv[1:]
terminal = os.open(terminal, os.O_RDWR)
with open(script) as piped:
    cat = subprocess.Popen(
        ["/bin/cat"], stdin=piped, stdout=subprocess.PIPE
    )
    child = subprocess.Popen(
        [bash, "-s", "--", *given],
        stdin=cat.stdout, stdout=terminal, stderr=terminal, process_group=0,
    )
# Only now, or the child would ignore it too.
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
end = time.monotonic() + float(limit)
while time.monotonic() < end:
    pid, status = os.waitpid(child.pid, os.WNOHANG | os.WUNTRACED)
    if pid and os.WIFSTOPPED(status):
        print(signal.Signals(os.WSTOPSIG(status)).name, flush=True)
        os.tcsetpgrp(terminal, child.pid)
        if wakes == "group":
            os.killpg(child.pid, signal.SIGCONT)
        else:
            os.kill(child.pid, signal.SIGCONT)
    elif pid:
        os._exit(os.waitstatus_to_exitcode(status))
    time.sleep(0.02)
# Its end hangs up the terminal, which ends the child's group.
os._exit(STUCK)
"""


@pytest.fixture
def server(tmp_path, script):  # noqa: F811
    """A server whose terminal is the test's own."""
    return Server(tmp_path, script, terminal=True)


def at_a_terminal(server, wakes, *given, limit=60):
    """Run the script under the monitor, with a line typed already: its
    status, and each signal that stopped it."""
    server.ready()
    (server.folder / "script.sh").write_text(server.script)
    monitor = server.folder / "monitor.py"
    monitor.write_text(MONITOR.replace("STUCK", str(STUCK)))
    ours, theirs = os.openpty()
    try:
        os.write(ours, b"typed\n")
        done = subprocess.run(
            [sys.executable, "-IS", str(monitor), wakes, os.ttyname(theirs)]
            + [str(server.folder / "script.sh"), BASH, str(limit), *given],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
            timeout=limit + 60,
        )
    finally:
        os.close(ours)
        os.close(theirs)
    return done.returncode, done.stdout.split()


@pytest.mark.parametrize("wakes", ["group", "command"])
def test_it_comes_to_the_front_before_the_installer_asks(server, wakes):
    """With its arguments and its status, whichever way sudo wakes it."""
    server.world["ends"] = 3
    assert at_a_terminal(server, wakes, "--answers", "/a b") == (3, ["SIGTTOU"])
    last = server.calls[-1]
    assert last["given"][0] == "-IS"
    assert last["given"][2:] == ["--answers", "/a b"]
    assert (last["foreground"], last["stdin"]) == (True, "typed\n")


def test_untouched_it_would_stay_in_the_background(server):
    """What this file is about: without those lines nobody could answer."""
    lines = re.compile(r"\n +exec \S+/python3 -ISc 'if True:.*?' [^\n]*", re.S)
    server.script, times = lines.subn("", server.script)
    assert times == 1
    assert at_a_terminal(server, "group") == (0, [])
    assert server.calls[-1]["foreground"] is False


@pytest.mark.parametrize(
    ("wakes", "ends"), [("group", (0, ["SIGTTOU"])), ("command", (STUCK, ["SIGTTOU"]))]
)
def test_a_child_that_touches_it_is_not_enough(server, wakes, ends):
    """Why it is no ``stty``: only one form of sudo wakes a child as well."""
    lines = re.compile(r"exec \S+/python3 -ISc 'if True:.*?' [^\n]*", re.S)
    touch = f'"{sys.executable}" -ISc "import termios as t; '
    touch += 't.tcsetattr(0, 0, t.tcgetattr(0))"'
    server.script, times = lines.subn(lambda _: touch, server.script)
    assert times == 1
    assert at_a_terminal(server, wakes, limit=10) == ends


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
