"""The CI quality runner's child stop helper (#2671 I1-I5).

Every signal here is stubbed (PS-R-017): ``os.kill`` and ``os.killpg`` are
recorders, and the stand-in children's PIDs lie above every system's PID
limit, so nothing escaped could reach a real process.
"""

import signal
import subprocess
from unittest.mock import Mock

import pytest

from parishkit.stewardship import quality_process as qp

PID = 999_999_999


class Child:
    """A stand-in ``Popen``: records waits; ``stuck`` never reaps."""

    def __init__(self, events, *, pid=PID, returncode=None, stuck=False):
        self.pid, self.returncode, self.events, self.stuck = (
            pid,
            returncode,
            events,
            stuck,
        )
        self.stdout = self.stderr = None

    def wait(self, timeout=None):
        """Record the reap; a stuck child times out."""
        self.events.append(("wait", self.pid, timeout))
        if self.stuck:
            raise subprocess.TimeoutExpired("child", timeout)
        self.returncode = -9
        return -9


@pytest.fixture
def events(monkeypatch):
    """Record kill, killpg and graces (whole seconds left of the shared
    grace) instead of signalling or waiting."""
    recorded = []
    monkeypatch.setattr(
        qp.os, "kill", lambda pid, number: recorded.append(("kill", pid, number))
    )
    monkeypatch.setattr(
        qp.os, "killpg", lambda pid, number: recorded.append(("killpg", pid, number))
    )
    monkeypatch.setattr(
        qp,
        "leader_exited",
        lambda process, seconds: recorded.append(
            ("grace", process.pid, round(seconds))
        ),
    )
    return recorded


@pytest.mark.parametrize("returncode", [0, -9])
def test_a_reaped_child_is_never_signalled(events, returncode):
    """Once reaped, a child's PID and group may be another process's
    (PS-R-009)."""
    child = Child(events, returncode=returncode)
    assert not qp.signal_leader(child, signal.SIGUSR1)
    assert not qp.signal_group(child, signal.SIGKILL)
    assert events == []


@pytest.mark.parametrize("pid", [-1, 0, 1, "self", "group"])
def test_forbidden_targets_are_refused(events, pid):
    """No signal ever goes to PID or group 1 or less, nor to the runner's own
    PID or group (PS-R-008)."""
    leader_refused = pid != "group"
    pid = {"self": qp.os.getpid(), "group": qp.os.getpgrp()}.get(pid, pid)
    child = Child(events, pid=pid)
    assert not qp.signal_group(child, signal.SIGKILL)
    if leader_refused:
        assert not qp.signal_leader(child, signal.SIGUSR1)
    assert events == []


@pytest.mark.parametrize("error", [ProcessLookupError, PermissionError])
def test_a_group_already_gone_is_no_error(monkeypatch, error):
    """A group that ended (or, on macOS, holds only its unreaped leader) is
    not an error."""
    monkeypatch.setattr(qp.os, "killpg", Mock(side_effect=error))
    assert not qp.signal_group(Child([]), signal.SIGKILL)


def test_stop_sends_first_signal_grace_kill_then_reaps(events):
    """TERM to each group, one shared grace, KILL to each group while still
    unreaped, then a bounded reap (PS-R-013, PS-R-015); a reaped child is
    left alone."""
    children = [Child(events, pid=PID), Child(events, pid=PID - 1)]
    done = Child(events, pid=PID - 2, returncode=0)
    assert qp.stop_groups([*children, done], grace=7)
    assert events[:2] == [
        ("killpg", PID, signal.SIGTERM),
        ("killpg", PID - 1, signal.SIGTERM),
    ]
    assert events[2][:2] == ("grace", PID) and events[2][2] <= 7
    assert events[3][:2] == ("grace", PID - 1)
    assert events[4:] == [
        ("killpg", PID, signal.SIGKILL),
        ("killpg", PID - 1, signal.SIGKILL),
        ("wait", PID, qp.KILL_WAIT_SECONDS),
        ("wait", PID - 1, qp.KILL_WAIT_SECONDS),
    ]


def test_a_child_stuck_after_kill_is_reported_and_left(events, capsys):
    """A leader KILL cannot reap within its wait is reported and left
    unreaped, never signalled by bare PID (PS-R-015's exception)."""
    assert not qp.stop_groups([Child(events, stuck=True)], first=signal.SIGINT)
    assert [event[0] for event in events] == ["killpg", "grace", "killpg", "wait"]
    assert events[0][2] == signal.SIGINT
    assert not any(event[0] == "kill" for event in events)
    assert f"process {PID} did not end" in capsys.readouterr().err


def test_leader_exited_does_not_reap(monkeypatch):
    """The grace polls ``waitid`` with WNOWAIT, so the leader stays unreaped
    and its group can still be killed (PS-R-009, PS-R-013)."""
    calls = []
    answers = iter([None, None, object()])

    def waitid(idtype, pid, options):
        """Answer "still running" twice, then "exited"."""
        calls.append((idtype, pid, options))
        return next(answers)

    monkeypatch.setattr(qp.os, "waitid", waitid, raising=False)
    monkeypatch.setattr(qp.time, "sleep", lambda seconds: None)
    assert qp.leader_exited(Child([]), 60)
    assert len(calls) == 3
    assert all(options & qp.os.WNOWAIT for _, _, options in calls)
    assert all(pid == PID for _, pid, _ in calls)


def test_leader_exited_waits_out_the_grace_without_waitid(monkeypatch):
    """Without ``os.waitid`` (macOS) the grace is waited out in full."""
    monkeypatch.delattr(qp.os, "waitid", raising=False)
    slept = []
    monkeypatch.setattr(qp.time, "sleep", slept.append)
    assert not qp.leader_exited(Child([]), 3)
    assert slept == [3]


class Started(Child):
    """A stand-in ``Popen`` for ``run``: ``communicate`` raises ``problem``."""

    def __init__(self, arguments, *, events, problem=None, **options):
        super().__init__(events)
        self.arguments, self.options, self.problem = arguments, options, problem

    def communicate(self, timeout=None):
        """Raise the problem, or finish with some output."""
        self.events.append(("communicate", timeout))
        if self.problem is not None:
            raise self.problem
        self.returncode = 0
        return "out", "err"


def launch(monkeypatch, events, problem=None):
    """Make ``subprocess.Popen`` hand back one ``Started``; return the list."""
    started = []

    def popen(arguments, **options):
        """Record the start; nothing is launched."""
        started.append(Started(arguments, events=events, problem=problem, **options))
        return started[-1]

    monkeypatch.setattr(qp.subprocess, "Popen", popen)
    return started


def test_run_isolates_the_child_and_returns_its_result(monkeypatch, events):
    """The child gets a session of its own (PS-R-004) and /dev/null as
    standard input (PS-R-005); a run that ends in time is not signalled."""
    started = launch(monkeypatch, events)
    result = qp.run(["git", "status"], timeout=9, capture_output=True, text=True)
    assert (result.returncode, result.stdout, result.stderr) == (0, "out", "err")
    options = started[0].options
    assert options["start_new_session"] is True
    assert options["stdin"] == subprocess.DEVNULL
    assert options["stdout"] == options["stderr"] == subprocess.PIPE
    assert events == [("communicate", 9)]


def test_run_hands_over_the_started_child(monkeypatch, events):
    """``on_start`` gets the child before the wait, and an error in it stops
    the child, as one while waiting does."""
    started = launch(monkeypatch, events)
    seen = []
    qp.run(["git"], timeout=9, on_start=lambda child: seen.append((child, *events)))
    assert seen == [(started[0],)]
    events.clear()

    def refuse(child):
        """The caller could not record the child."""
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        qp.run(["git"], timeout=9, on_start=refuse)
    assert events[-1] == ("wait", PID, qp.KILL_WAIT_SECONDS)
    assert ("communicate", 9) not in events


@pytest.mark.parametrize(
    "problem", [subprocess.TimeoutExpired("git", 9), KeyboardInterrupt()]
)
def test_run_stops_the_group_on_a_timeout_or_interrupt(monkeypatch, events, problem):
    """Past its limit, or on Ctrl-C, the child's group gets the first signal,
    a grace and KILL, is reaped, and the exception is raised again."""
    launch(monkeypatch, events, problem)
    with pytest.raises(type(problem)):
        qp.run(["git", "status"], timeout=9, grace=2, first=signal.SIGINT)
    assert events == [
        ("communicate", 9),
        ("killpg", PID, signal.SIGINT),
        ("grace", PID, 2),
        ("killpg", PID, signal.SIGKILL),
        ("wait", PID, qp.KILL_WAIT_SECONDS),
    ]
