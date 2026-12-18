"""Tests for the time-limited runner (parishkit.statements.processes),
against the process-safety rules it cites. Its signals and its program
starts are stubbed (PS-R-017) except where a test says otherwise."""

import signal
import subprocess
import sys

import pytest

from parishkit.statements import processes

PID = 4_999_999_999  # Above every system's PID limit (PS-R-017).


class FakePopen:
    """A stand-in for subprocess.Popen: communicate() raises each of
    ``raises`` in turn, then returns ``output``."""

    def __init__(self, raises=(), output=b"out", returncode=0):
        self.pid = PID
        self.raises = list(raises)
        self.output = output
        self.exit = returncode
        self.returncode = None
        self.argv = self.options = None
        self.killed = False

    def __call__(self, argv, **options):
        self.argv, self.options = argv, options
        return self

    def communicate(self, timeout=None):
        if self.raises:
            raise self.raises.pop(0)
        self.returncode = self.exit
        return self.output, None

    def kill(self):
        self.killed = True


@pytest.fixture
def signals(monkeypatch):
    """The signals sent to groups, recorded; and no grace to wait out."""
    sent = []
    monkeypatch.setattr(
        processes.os, "killpg", lambda group, number: sent.append((group, number))
    )
    monkeypatch.setattr(processes.time, "sleep", lambda seconds: None)
    return sent


@pytest.fixture
def popen(monkeypatch):
    """Install a FakePopen; return a function that makes one."""

    def install(**kwargs):
        fake = FakePopen(**kwargs)
        monkeypatch.setattr(processes.subprocess, "Popen", fake)
        return fake

    return install


@pytest.fixture
def posix(monkeypatch):
    monkeypatch.setattr(processes.sys, "platform", "darwin")


def test_a_program_runs_from_an_argument_vector_in_its_own_group(popen, posix):
    """PS-R-001, PS-R-004, PS-R-005."""
    fake = popen(output=b"made\n")
    assert processes.run(["ditto", "a b"], 30) == (0, "made\n")
    assert fake.argv == ["ditto", "a b"]
    assert "shell" not in fake.options
    assert fake.options["start_new_session"] is True
    assert fake.options["stdin"] is subprocess.DEVNULL
    assert fake.options["stdout"] is subprocess.PIPE
    assert fake.options["stderr"] is subprocess.STDOUT


def test_a_real_program_runs_and_its_status_and_output_come_back():
    """A real child, which ends in time: the guard fails the test if it is
    ever signalled."""
    status, output = processes.run(
        [sys.executable, "-c", "print('hello'); raise SystemExit(3)"], 60
    )
    assert (status, output) == (3, "hello\n")


def test_a_program_past_its_limit_gets_term_then_kill(popen, signals, posix, capsys):
    """PS-R-012, PS-R-013, PS-R-014: TERM and KILL to the group, the leader
    reaped only after, and the timeout reported."""
    fake = popen(raises=[subprocess.TimeoutExpired("x", 30)], output=b"partial")
    with pytest.raises(processes.TimedOut, match="limit of 30s") as raised:
        processes.run(["pyinstaller"], 30)
    assert signals == [(PID, signal.SIGTERM), (PID, signal.SIGKILL)]
    assert fake.returncode == 0  # Reaped, by the last communicate().
    assert raised.value.args[1] == "partial"
    assert "Stopped pyinstaller at its limit of 30s" in capsys.readouterr().err


def test_an_interrupt_stops_the_program_and_is_raised_again(popen, signals, posix):
    """PS-R-016."""
    popen(raises=[KeyboardInterrupt()])
    with pytest.raises(KeyboardInterrupt):
        processes.run(["git", "log"], 30)
    assert signals == [(PID, signal.SIGTERM), (PID, signal.SIGKILL)]


def test_a_reaped_program_is_never_signalled(signals, posix):
    """PS-R-009."""
    fake = FakePopen()
    fake.returncode = 0
    processes.stop(fake)
    assert signals == []


def test_on_windows_the_program_is_terminated(popen, signals, monkeypatch):
    monkeypatch.setattr(processes.sys, "platform", "win32")
    monkeypatch.setattr(
        processes.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False
    )
    fake = popen(raises=[subprocess.TimeoutExpired("x", 30)])
    with pytest.raises(processes.TimedOut):
        processes.run(["git"], 30)
    assert fake.killed
    assert signals == []


@pytest.mark.parametrize("group", [0, 1, -1])
def test_no_signal_goes_to_everything(signals, group):
    """PS-R-008."""
    processes.signal_group(group, signal.SIGTERM)
    assert signals == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_no_program_starts_while_a_signal_is_ignored(popen):
    """PS-R-003."""
    fake = popen()
    previous = signal.signal(signal.SIGUSR1, signal.SIG_IGN)
    try:
        with pytest.raises(processes.Refused, match="SIGUSR1"):
            processes.run(["open", "a.pdf"], 10)
    finally:
        signal.signal(signal.SIGUSR1, previous)
    assert fake.argv is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_no_program_starts_while_a_signal_is_blocked(popen):
    """PS-R-003."""
    fake = popen()
    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGUSR2])
    try:
        with pytest.raises(processes.Refused, match="SIGUSR2"):
            processes.run(["open", "a.pdf"], 10)
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGUSR2])
    assert fake.argv is None


@pytest.fixture
def caught(monkeypatch):
    monkeypatch.setattr(processes, "_caught", [])


def test_the_first_interrupt_is_raised_and_later_ones_counted(caught):
    """PS-R-016: a second signal does not cut the cleanup short."""
    with pytest.raises(processes.Interrupted) as raised:
        processes.on_interrupt(signal.SIGTERM, None)
    assert raised.value.args == (signal.SIGTERM,)
    processes.on_interrupt(signal.SIGINT, None)
    assert processes._caught == [signal.SIGTERM, signal.SIGINT]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_hup_int_and_term_are_caught(monkeypatch):
    """PS-R-016: caught, never ignored."""
    installed = {}
    monkeypatch.setattr(
        processes.signal,
        "signal",
        lambda number, handler: installed.update({number: handler}),
    )
    unblocked = []
    monkeypatch.setattr(
        processes.signal,
        "pthread_sigmask",
        lambda how, numbers: unblocked.append((how, list(numbers))),
    )
    processes.catch_interrupts()
    numbers = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    assert installed == dict.fromkeys(numbers, processes.on_interrupt)
    # Blocked when the process started, they are still handled.
    assert unblocked == [(signal.SIG_UNBLOCK, list(numbers))]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_the_window_takes_the_interrupts_with_its_own_handler(monkeypatch):
    installed = {}
    monkeypatch.setattr(
        processes.signal,
        "signal",
        lambda number, handler: installed.update({number: handler}),
    )
    monkeypatch.setattr(processes.signal, "pthread_sigmask", lambda *args: None)

    def handler(number, frame):
        """A stand-in for the window's."""

    processes.catch_interrupts(handler)
    assert set(installed.values()) == {handler}
    assert len(installed) == 3


def test_the_build_ends_by_the_interrupting_signal(monkeypatch):
    """PS-R-016: its handler reset, then the signal raised at itself."""
    calls = []
    monkeypatch.setattr(
        processes.signal, "signal", lambda *args: calls.append(("signal", *args))
    )
    monkeypatch.setattr(
        processes.signal, "raise_signal", lambda *args: calls.append(("raise", *args))
    )
    with pytest.raises(SystemExit) as exited:
        processes.end_by(signal.SIGTERM)
    assert calls == [
        ("signal", signal.SIGTERM, signal.SIG_DFL),
        ("raise", signal.SIGTERM),
    ]
    assert exited.value.code == 128 + signal.SIGTERM
