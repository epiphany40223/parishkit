"""Process-safety tests for pk-cron-runner's job stop sequence.

Every test here drives the runner against fake processes. No real process
is started on a kill path and no real signal is sent (PS-R-017): the
autouse guard fails any ``os.kill`` or ``os.killpg`` a test did not stub,
and the recording ``killpg`` accepts only fake PIDs above every system's
PID limit.
"""

import errno
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from parishkit import pk_cron_runner as runner
from parishkit.pk_cron_runner import (
    EXIT_TIMEOUT,
    JobConfig,
    RunnerConfig,
    run_job,
    run_jobs,
)

# Above every system's PID limit (Linux 2**22, macOS 99999), so no real
# process can have it.
FAKE_PID = 999_999_901
TERM = signal.SIGTERM
KILL = signal.SIGKILL
# What the harness replaces, for the tests that drive the real ones.
REAL = {name: getattr(runner, name) for name in ("_members_visible", "_group_members")}


@pytest.fixture(autouse=True)
def no_real_signals(monkeypatch):
    """Fail any real signal this module's tests did not stub (PS-R-017)."""

    def refuse(*args):
        raise AssertionError(f"unexpected real signal: {args}")

    monkeypatch.setattr(os, "kill", refuse)
    monkeypatch.setattr(os, "killpg", refuse)
    # No test's stuck job is kept for the rest of the run.
    monkeypatch.setattr(runner, "_UNFINISHED", [])


class FakeJob:
    """A stand-in for a job leader that leads its own process group.

    No process exists. ``leader_exits_on`` and ``members_exit_on`` name the
    signals that end the leader and the rest of its group; ``stuck`` keeps
    the leader from ever being reaped (a process stuck in the kernel).
    ``events`` records each group signal and reap attempt, in order, with
    the fake clock's time.
    """

    def __init__(
        self,
        harness,
        *,
        leader_exits_on,
        members_exit_on,
        stuck=False,
        members_cleanup=0.0,
    ):
        """Register with ``harness`` as a running leader and group.

        ``members_cleanup`` makes the members take that many seconds to end
        after TERM, like a program that cleans up first.
        """
        self.harness = harness
        self.pid = FAKE_PID
        self.returncode = None
        self.leader_exits_on = leader_exits_on
        self.members_exit_on = members_exit_on
        self.stuck = stuck
        self.leader_running = True
        self.members_running = True
        self.status = None
        self.events = []
        self.members_cleanup = members_cleanup
        self.members_done_at = None
        self.members_ended_by = None

    def deliver(self, signum):
        """Apply a signal sent to this job's group."""
        self.events.append((signal.Signals(signum).name, self.harness.clock))
        # A signal to an exited (zombie) leader changes nothing.
        if self.leader_running and signum in self.leader_exits_on and not self.stuck:
            self.leader_running = False
            self.status = -signum
        if not self.members_running or signum not in self.members_exit_on:
            return
        if signum == TERM and self.members_cleanup:
            self.members_done_at = self.harness.clock + self.members_cleanup
        else:
            self.members_running = False
            self.members_ended_by = signal.Signals(signum).name

    def wait(self, timeout=None):
        """Reap the leader if it has exited; otherwise time out like Popen."""
        assert timeout is not None, "an unbounded wait (PS-R-012)"
        self.events.append(("reap", self.harness.clock))
        if self.leader_running:
            self.harness.clock += timeout
            raise subprocess.TimeoutExpired("fake", timeout)
        self.returncode = self.status
        return self.returncode

    def poll(self):
        """Reap the leader if it has exited, like Popen.poll."""
        if not self.leader_running:
            self.returncode = self.status
        return self.returncode


class Harness:
    """Fake clock, recording ``killpg`` and leader probe for one test."""

    def __init__(self, monkeypatch):
        """Install the fakes into the runner module."""
        self.clock = 0.0
        self.job = None
        self.spawned = []
        # False stands for a system without /proc (macOS).
        self.visible = True
        monkeypatch.setattr(os, "killpg", self.killpg)
        monkeypatch.setattr(runner, "_now", lambda: self.clock)
        monkeypatch.setattr(runner, "_sleep", self.sleep)
        monkeypatch.setattr(runner, "_leader_exited", self.leader_exited)
        monkeypatch.setattr(runner, "_members_visible", lambda: self.visible)
        monkeypatch.setattr(runner, "_group_members", self.group_members)

    def make_job(
        self,
        *,
        leader_exits_on=(TERM, KILL),
        members_exit_on=(TERM, KILL),
        stuck=False,
        members_cleanup=0.0,
    ):
        """Create the fake job this harness signals."""
        self.job = FakeJob(
            self,
            leader_exits_on=leader_exits_on,
            members_exit_on=members_exit_on,
            stuck=stuck,
            members_cleanup=members_cleanup,
        )
        return self.job

    def killpg(self, pgid, signum):
        """Record a group signal; refuse any target this test did not create."""
        if self.job is None or pgid != self.job.pid:
            raise AssertionError(f"signal to a group the test did not start: {pgid}")
        self.job.deliver(signum)

    def sleep(self, seconds):
        """Advance the fake clock instead of sleeping."""
        assert seconds > 0
        self.clock += seconds

    def leader_exited(self, pid):
        """Report the fake leader's state without reaping it."""
        assert pid == self.job.pid
        return not self.job.leader_running

    def group_members(self, pgid):
        """List the fake member while it is still running (read-only)."""
        assert pgid == self.job.pid
        job = self.job
        if job.members_done_at is not None and self.clock >= job.members_done_at:
            job.members_running = False
            job.members_ended_by = "SIGTERM"
        return [pgid + 1] if job.members_running else []

    def popen(self, argv, **kwargs):
        """Stand in for subprocess.Popen: hand back the fake job."""
        self.spawned.append((argv, kwargs))
        return self.job


@pytest.fixture
def harness(monkeypatch):
    """A fresh fake-process harness for one test."""
    return Harness(monkeypatch)


def _signals_in(events):
    """Return just the signal names in a list of fake-job events."""
    return [event for event, _when in events if event != "reap"]


def _signals(job):
    """Return just the signal names the job's group received, in order."""
    return _signals_in(job.events)


def test_term_then_kill_after_grace_when_group_ignores_term(harness):
    """PS-R-013: a job that ignores TERM gets KILL after the grace, not
    before, and is then reaped."""
    job = harness.make_job(leader_exits_on=(KILL,), members_exit_on=(KILL,))

    assert runner._terminate_process(job) is True

    assert job.events[0] == ("SIGTERM", 0.0)
    kill_time = dict(job.events)["SIGKILL"]
    assert kill_time >= runner.STOP_GRACE_SECONDS
    assert _signals(job) == ["SIGTERM", "SIGKILL"]
    assert job.returncode == -KILL


def test_member_ignoring_term_gets_kill_before_leader_is_reaped(harness):
    """PS-R-013, PS-R-009: when the leader ends on TERM but a member ignores
    it, KILL still reaches the group after the grace, because the leader is
    not reaped until after KILL."""
    job = harness.make_job(leader_exits_on=(TERM, KILL), members_exit_on=(KILL,))

    assert runner._terminate_process(job) is True

    names = [event for event, _when in job.events]
    assert names == ["SIGTERM", "SIGKILL", "reap"]
    assert job.members_ended_by == "SIGKILL"
    assert dict(job.events)["SIGKILL"] == pytest.approx(runner.STOP_GRACE_SECONDS)


def test_member_cleaning_up_after_term_gets_the_grace(harness):
    """PS-R-013: a member that handles TERM slowly (rsync, pg_dump) is not
    killed mid-cleanup just because the leader exited at once; KILL comes
    only once the group has emptied or the grace has ended."""
    job = harness.make_job(members_cleanup=2.0)

    assert runner._terminate_process(job) is True

    assert job.members_ended_by == "SIGTERM"
    assert 2.0 <= dict(job.events)["SIGKILL"] < runner.STOP_GRACE_SECONDS


def test_group_that_ends_on_term_is_reaped(harness):
    """PS-R-013: a job that ends on TERM leaving nothing behind is reaped at
    once; the KILL to its emptied (zombie-led) group reaches nothing."""
    job = harness.make_job()

    assert runner._terminate_process(job) is True

    assert job.returncode == -TERM
    assert job.members_ended_by == "SIGTERM"
    assert dict(job.events)["SIGKILL"] == 0.0


def test_real_leader_probe_does_not_reap(tmp_path):
    """PS-R-009, PS-R-013: the real ``_leader_exited`` sees a real child exit
    without reaping it, so ``wait()`` still collects its status; and, where
    ``/proc`` exists, ``_group_has_members`` sees the group live, then empty
    with only the zombie leader left. No kill path: the child ends itself."""
    if not hasattr(os, "waitid"):
        pytest.skip("this Python has no os.waitid; the grace is waited out")
    has_proc = Path("/proc/self/stat").exists()
    go = tmp_path / "go"
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import os, sys, time\n"
            "while not os.path.exists(sys.argv[1]): time.sleep(0.01)\n"
            "sys.exit(3)",
            str(go),
        ],
        start_new_session=True,
    )
    try:
        assert runner._leader_exited(child.pid) is False
        if has_proc:
            assert runner._group_has_members(child.pid) is True
        go.touch()
        deadline = time.monotonic() + 30
        while not runner._leader_exited(child.pid):
            assert time.monotonic() < deadline, "child did not exit"
            time.sleep(0.01)
        assert runner._leader_exited(child.pid) is True
        assert child.returncode is None
        if has_proc:
            assert runner._group_has_members(child.pid) is False
    finally:
        go.touch()
        assert child.wait(timeout=30) == 3


def test_group_that_survives_kill_is_reported_and_left_unreaped(harness, caplog):
    """PS-R-015: a group KILL and a grace cannot empty is reported, its
    leader left unreaped, the wait is bounded, and no bare-PID signal is
    ever sent (the guard fails any os.kill)."""
    job = harness.make_job(stuck=True)
    problems = []

    with caplog.at_level(logging.ERROR, logger="parishkit.pk_cron_runner"):
        assert runner._terminate_process(job, problems) is False

    assert job.returncode is None
    assert _signals(job) == ["SIGTERM", "SIGKILL"]
    assert "did not finish" in caplog.text
    assert str(FAKE_PID) in caplog.text
    [problem] = problems
    assert problem in caplog.text


@pytest.mark.parametrize("error", [PermissionError, OSError, ProcessLookupError])
def test_failed_killpg_never_falls_back_to_bare_pid(harness, monkeypatch, error):
    """PS-R-015 (#2671 G2): when killpg fails, nothing is sent to the
    leader's bare PID. The group is not empty at the limit, so its leader is
    not reaped."""
    job = harness.make_job(stuck=True)
    attempts = []

    def failing_killpg(pgid, signum):
        attempts.append((pgid, signum))
        raise error("refused")

    monkeypatch.setattr(os, "killpg", failing_killpg)

    assert runner._terminate_process(job) is False

    assert attempts == [(FAKE_PID, TERM), (FAKE_PID, KILL)]
    assert job.events == []
    assert harness.clock == pytest.approx(
        runner.STOP_GRACE_SECONDS + runner.REAP_LIMIT_SECONDS
    )


def test_reaped_job_is_never_signalled(harness):
    """PS-R-009: once the leader has been reaped, its group gets nothing."""
    job = harness.make_job()
    job.returncode = 0

    assert runner._terminate_process(job) is True

    assert job.events == []


def _reaped_elsewhere(_pid):
    """Stand in for a leader probe whose leader was reaped elsewhere."""
    raise ChildProcessError("no child")


def test_leader_reaped_elsewhere_gets_no_kill(harness, monkeypatch):
    """PS-R-009, PS-R-015: if the leader turns out to have been reaped
    outside the runner, its group number may be reused, so no KILL follows;
    a member may still run, so the stop does not report the job finished."""
    job = harness.make_job(leader_exits_on=(), members_exit_on=())
    monkeypatch.setattr(runner, "_leader_exited", _reaped_elsewhere)
    job.poll = lambda: 0
    problems = []

    assert runner._terminate_process(job, problems) is False

    assert _signals(job) == ["SIGTERM"]
    [problem] = problems
    assert f"job process {FAKE_PID} was reaped outside the runner" in problem


@pytest.mark.parametrize("pid", [1, 0, -1, "own-pid", "own-group", True])
def test_forbidden_groups_are_refused_before_any_signal(harness, caplog, pid):
    """PS-R-008: group 1 or less, the runner's own PID or group, or a value
    that is not an int is refused before any call, and reported."""
    job = harness.make_job(stuck=True)
    job.pid = {"own-pid": os.getpid(), "own-group": os.getpgrp()}.get(pid, pid)

    with caplog.at_level(logging.ERROR, logger="parishkit.pk_cron_runner"):
        assert runner._terminate_process(job) is False

    assert _signals(job) == []
    assert "refusing to send SIGTERM" in caplog.text


def test_run_job_timeout_stops_group_and_reports_timeout(harness, monkeypatch):
    """PS-R-012, PS-R-013: a job past its limit is stopped through its group
    and reported as a timeout with the timeout exit code."""
    job = harness.make_job(leader_exits_on=(KILL,), members_exit_on=(KILL,))
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)

    result = run_job(JobConfig("slow", ["slow-job"], timeout=30), base_env={})

    assert result.timed_out
    assert result.finished
    assert result.returncode == EXIT_TIMEOUT
    assert _signals(job) == ["SIGTERM", "SIGKILL"]
    assert runner._ACTIVE_PROCESSES == []
    assert harness.spawned[0][1]["start_new_session"] is True


def test_run_job_reports_a_group_that_did_not_finish(harness, monkeypatch):
    """PS-R-015: a timed-out job whose group survives KILL is reported as
    not finished, in the result and the failure summary."""
    harness.make_job(stuck=True)
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)

    result = run_job(JobConfig("stuck", ["stuck-job"], timeout=30), base_env={})

    assert result.timed_out
    assert not result.finished
    [problem] = result.problems
    assert f"process group {FAKE_PID} is still running" in problem
    summary = runner._failure_summary(EXIT_TIMEOUT, [result], RunnerConfig())
    assert "stuck: timeout; did not finish" in summary
    assert problem in summary


def test_run_job_leader_reaped_elsewhere_is_not_finished(harness, monkeypatch):
    """PS-R-015: a timed-out job whose leader was reaped elsewhere is not
    reported as finished, and the result and summary carry the report."""
    harness.make_job(leader_exits_on=(), members_exit_on=())
    monkeypatch.setattr(runner, "_leader_exited", _reaped_elsewhere)
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    harness.job.poll = lambda: 0

    result = run_job(JobConfig("lost", ["lost-job"], timeout=30), base_env={})

    assert result.timed_out
    assert not result.finished
    [problem] = result.problems
    assert "was reaped outside the runner" in problem
    summary = runner._failure_summary(EXIT_TIMEOUT, [result], RunnerConfig())
    assert "lost: timeout; did not finish" in summary
    assert problem in summary


def test_run_job_result_carries_refused_signals(harness, monkeypatch, caplog):
    """PS-R-008, PS-R-015: a refused group signal reaches the caller in the
    result, not only in the module logger."""
    job = harness.make_job(stuck=True)
    job.pid = 1
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)

    with caplog.at_level(logging.ERROR, logger="parishkit.pk_cron_runner"):
        result = run_job(JobConfig("odd", ["odd-job"], timeout=30), base_env={})

    assert not result.finished
    assert result.problems[0].startswith("refusing to send SIGTERM to process group 1")
    assert result.problems[1].startswith("refusing to send SIGKILL to process group 1")
    assert "is still running" in result.problems[2]
    assert all(problem in caplog.text for problem in result.problems)
    assert _signals(job) == []


@pytest.mark.parametrize(
    "error", [KeyboardInterrupt, SystemExit, MemoryError, OSError("wait failed")]
)
def test_exception_out_of_the_wait_stops_and_reaps_the_group(
    harness, monkeypatch, error
):
    """PS-R-013: any other exception leaving the wait first stops the
    group (TERM, grace, KILL) and reaps the leader, then propagates, so the
    job does not outlive its supervisor."""
    job = harness.make_job(leader_exits_on=(KILL,), members_exit_on=(KILL,))
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    fake_wait = job.wait
    calls = []

    def interrupted_wait(timeout=None):
        calls.append(timeout)
        if len(calls) == 1:
            raise error
        return fake_wait(timeout)

    job.wait = interrupted_wait
    expected = error if isinstance(error, type) else type(error)

    with pytest.raises(expected):
        run_job(JobConfig("busy", ["busy-job"], timeout=30), base_env={})

    assert [event for event, _when in job.events] == ["SIGTERM", "SIGKILL", "reap"]
    assert job.events[1][1] == pytest.approx(runner.STOP_GRACE_SECONDS)
    assert job.returncode == -KILL
    assert runner._ACTIVE_PROCESSES == []


@pytest.mark.parametrize("disposition", [signal.SIG_IGN, lambda *_args: None])
def test_run_job_refuses_unless_sigchld_is_default(
    harness, monkeypatch, caplog, disposition
):
    """PS-R-003, PS-R-009: with SIGCHLD ignored the kernel reaps the job and
    Popen reports exit 0 for a failure, so run_job refuses to start a job
    unless SIGCHLD is at its default. Only getsignal is patched; the real
    disposition is untouched."""
    real_getsignal = signal.getsignal

    def getsignal(signum):
        return disposition if signum == signal.SIGCHLD else real_getsignal(signum)

    monkeypatch.setattr(runner.signal, "getsignal", getsignal)
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    config = RunnerConfig(jobs=[JobConfig("job", ["some-job"])])
    logger = logging.getLogger("test.runner.sigchld")

    with caplog.at_level(logging.ERROR, logger=logger.name):
        exit_code, [result] = run_jobs(config, base_env={}, logger=logger)

    assert harness.spawned == []
    assert not result.started
    assert not result.ok
    assert result.returncode == runner.EXIT_JOB_FAILED
    assert exit_code == runner.EXIT_JOB_FAILED
    [problem] = result.problems
    assert "SIGCHLD is not at its default" in problem
    assert "job job did not start: SIGCHLD" in caplog.text
    summary = runner._failure_summary(exit_code, [result], config)
    assert "- job: did not start" in summary


def test_run_jobs_timeout_code_wins_when_continuing(harness, monkeypatch):
    """An earlier timeout's exit code wins over a later ordinary failure in
    the aggregate result when the run continues past failures."""
    harness.make_job(leader_exits_on=(TERM, KILL))
    real_popen = subprocess.Popen

    def popen(argv, **kwargs):
        if argv == ["slow-job"]:
            return harness.popen(argv, **kwargs)
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    config = RunnerConfig(
        jobs=[
            JobConfig("slow", ["slow-job"], timeout=1),
            JobConfig("bad", [runner.sys.executable, "-c", "raise SystemExit(7)"]),
        ],
        stop_on_first_failure=False,
    )

    exit_code, results = run_jobs(
        config, base_env={}, logger=logging.getLogger("test.runner")
    )

    assert exit_code == EXIT_TIMEOUT
    assert [result.name for result in results] == ["slow", "bad"]
    assert results[1].returncode == 7


def test_main_applies_lock_and_timeout_overrides_to_configured_run(
    harness, monkeypatch, tmp_path
):
    """CLI lock/stale/timeout flags override the YAML config: the override
    lock is used (the configured one untouched) and the 1s limit fires."""
    job = harness.make_job()
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    config_file = tmp_path / "runner.yaml"
    configured_lock = tmp_path / "configured.lock"
    override_lock = tmp_path / "override.lock"
    config_file.write_text(
        f"""
lock:
  path: {configured_lock}
jobs:
  - name: slow
    command: [slow-job]
    timeout: 1h
""",
        encoding="utf-8",
    )

    exit_code = runner.main(
        [
            "--config",
            str(config_file),
            "--lock-file",
            str(override_lock),
            "--stale-after",
            "1s",
            "--stale-action",
            "fail-closed",
            "--timeout",
            "1s",
        ]
    )

    assert exit_code == EXIT_TIMEOUT
    assert job.events[:2] == [("reap", 0.0), ("SIGTERM", 1.0)]
    assert not configured_lock.exists()
    assert not override_lock.exists()


def test_timeout_is_recorded_before_the_group_is_stopped(harness, monkeypatch):
    """PS-R-014 (#2671 G4): a job past its limit gives the caller's recorder
    what was stopped, the limit and the elapsed time, before any signal."""
    job = harness.make_job()
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    records = []

    def recorder(record):
        records.append((record, list(job.events)))

    result = run_job(
        JobConfig("slow", ["slow-job"], timeout=30), base_env={}, on_timeout=recorder
    )

    [(record, events_then)] = records
    assert record == runner.TimeoutRecord("slow", 30, 30.0, FAKE_PID)
    assert _signals_in(events_then) == []
    assert result.elapsed >= 30.0
    assert result.end_signal is None


def test_run_jobs_logs_the_timeout_record_and_failure(harness, monkeypatch, caplog):
    """PS-R-014: by default the record is an ERROR line on the run's logger,
    which the CLI writes to its persistent log; the failure line says
    "timed out", not just an exit code."""
    harness.make_job()
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    config = RunnerConfig(jobs=[JobConfig("slow", ["slow-job"], timeout=900)])
    logger = logging.getLogger("test.runner.timeout")

    with caplog.at_level(logging.ERROR, logger=logger.name):
        exit_code, _results = run_jobs(config, base_env={}, logger=logger)

    assert exit_code == EXIT_TIMEOUT
    assert (
        f"job slow timed out: limit 900s, elapsed 900.0s; stopping its process "
        f"group {FAKE_PID}"
    ) in caplog.text
    assert "job slow timed out: limit 900s, elapsed 900.0s\n" in caplog.text + "\n"
    assert "exit code" not in caplog.text


def test_failing_timeout_recorder_keeps_outcome_and_reports_on_stderr(
    harness, monkeypatch, capsys
):
    """PS-R-014: a recorder that fails does not change the outcome, and the
    timeout is still reported on standard error."""
    job = harness.make_job()
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)

    def broken(_record):
        raise OSError("log is not writable")

    result = run_job(
        JobConfig("slow", ["slow-job"], timeout=30), base_env={}, on_timeout=broken
    )

    assert result.timed_out
    assert result.returncode == EXIT_TIMEOUT
    assert _signals(job) == ["SIGTERM", "SIGKILL"]
    err = capsys.readouterr().err
    assert "job slow timed out: limit 30s, elapsed 30.0s" in err
    assert "log is not writable" in err


@pytest.mark.parametrize(
    ("returncode", "end_signal"), [(-9, 9), (-15, 15), (0, None), (3, None)]
)
def test_job_result_tells_exit_status_from_signal(returncode, end_signal):
    """A result tells apart an exit status, the signal that ended the job,
    and (through ``timed_out``) a timeout."""
    result = runner.JobResult("job", returncode, "", "")

    assert result.end_signal == end_signal
    assert (
        runner.JobResult("job", EXIT_TIMEOUT, "", "", timed_out=True).end_signal is None
    )


class FakeLock:
    """A stand-in runner lock that records its release."""

    def __init__(self, fail=False):
        """Start held; ``fail`` makes release raise."""
        self.path = "fake.lock"
        self.released = False
        self.fail = fail

    def release(self):
        """Record the release, or fail like a broken filesystem."""
        if self.fail:
            raise OSError("cannot release")
        self.released = True


@pytest.fixture
def saved_signals():
    """Restore the stop signals' and SIGCHLD's handlers after a test."""
    managed = (*runner.STOP_SIGNALS, signal.SIGCHLD)
    saved = {signum: signal.getsignal(signum) for signum in managed}
    yield
    for signum, handler in saved.items():
        signal.signal(signum, handler)


def test_signal_handlers_cover_hup_and_reset_ignored_signals(saved_signals):
    """PS-R-016 (#2671 G5), PS-R-003: HUP, INT and TERM are handled even when
    ignored at start; SIGCHLD is at its default during the run; everything
    is restored afterwards, and nothing is installed before the run."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)

    with runner._signal_handlers():
        handlers = {signum: signal.getsignal(signum) for signum in runner.STOP_SIGNALS}
        assert signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL

    assert len(set(handlers.values())) == 1
    assert callable(handlers[signal.SIGHUP])
    assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    assert signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN


@pytest.mark.parametrize(
    ("signum", "status"),
    [(signal.SIGHUP, 129), (signal.SIGINT, 130), (signal.SIGTERM, 143)],
)
def test_stop_signal_stops_jobs_releases_locks_and_exits(
    harness, monkeypatch, saved_signals, signum, status
):
    """PS-R-016, PS-R-013: a stop signal stops the running job's group
    (TERM, grace, KILL, reap), releases the lock and exits 128 + signal."""
    job = harness.make_job(leader_exits_on=(KILL,), members_exit_on=(KILL,))
    lock = FakeLock()
    monkeypatch.setattr(runner, "_ACTIVE_PROCESSES", [job])
    monkeypatch.setattr(runner, "_ACTIVE_LOCKS", [lock])

    with runner._signal_handlers():
        handler = signal.getsignal(signum)
        with pytest.raises(SystemExit) as raised:
            handler(signum, None)

    assert raised.value.code == status
    assert _signals(job) == ["SIGTERM", "SIGKILL"]
    assert job.returncode == -KILL
    assert lock.released


def test_second_signal_does_not_cut_cleanup_short(monkeypatch, saved_signals):
    """PS-R-016: a signal that arrives during cleanup is caught and ignored,
    and a failing step does not stop the others."""
    first, second = SimpleNamespace(pid=FAKE_PID), SimpleNamespace(pid=FAKE_PID + 1)
    good_lock, bad_lock = FakeLock(), FakeLock(fail=True)
    stopped = []

    def fake_terminate(process):
        """Record each stop; the first meets a second signal and fails."""
        if process is first:
            # A second signal arrives mid-cleanup, then this stop fails.
            assert signal.getsignal(signal.SIGINT)(signal.SIGINT, None) is None
            stopped.append("first")
            raise RuntimeError("stop failed")
        stopped.append("second")
        return True

    monkeypatch.setattr(runner, "_terminate_process", fake_terminate)
    monkeypatch.setattr(runner, "_ACTIVE_PROCESSES", [first, second])
    monkeypatch.setattr(runner, "_ACTIVE_LOCKS", [bad_lock, good_lock])

    with runner._signal_handlers(), pytest.raises(SystemExit) as raised:
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    assert raised.value.code == 143
    assert stopped == ["first", "second"]
    assert good_lock.released


def test_child_env_is_exactly_base_env_plus_job_env(harness, monkeypatch):
    """PS-R-002 (#2671 G6), PS-R-005 (G7): the library passes the child
    exactly the caller's base environment plus the job's own variables,
    nothing inherited, with standard input from /dev/null."""
    job = harness.make_job()
    job.leader_running, job.status = False, 0
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    monkeypatch.setenv("PK_RUNNER_HOSTILE", "inherited")

    result = run_job(
        JobConfig("job", ["job"], env={"B": "job", "C": "3"}),
        base_env={"A": "1", "B": "base"},
    )

    assert result.ok
    [(_argv, kwargs)] = harness.spawned
    assert kwargs["env"] == {"A": "1", "B": "job", "C": "3"}
    assert kwargs["stdin"] is subprocess.DEVNULL


def test_cli_passes_its_own_environment_to_jobs(harness, monkeypatch, tmp_path):
    """PS-R-002: inheritance is the CLI's documented choice: a job started by
    pk-cron-runner sees the runner's environment (cron's) plus its env."""
    job = harness.make_job()
    job.leader_running, job.status = False, 0
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)
    monkeypatch.setenv("PK_RUNNER_FROM_CRON", "yes")

    exit_code = runner.main(
        ["--lock-file", str(tmp_path / "runner.lock"), "--command", "job"]
    )

    assert exit_code == 0
    [(_argv, kwargs)] = harness.spawned
    assert kwargs["env"]["PK_RUNNER_FROM_CRON"] == "yes"
    assert kwargs["env"] == dict(os.environ)


# --- A group is finished only when it is empty (#2723) ---


def test_dead_leader_with_a_stuck_member_is_not_finished(harness, monkeypatch):
    """PS-R-009, PS-R-015: a member that outlives KILL means the job did not
    finish, though its leader is dead: the leader is left unreaped, its
    handle is kept, and a later stop sends nothing."""
    job = harness.make_job(members_exit_on=())
    monkeypatch.setattr(runner.subprocess, "Popen", harness.popen)

    result = run_job(JobConfig("stuck", ["stuck-job"], timeout=30), base_env={})

    assert result.timed_out
    assert not result.finished
    [problem] = result.problems
    assert f"process group {FAKE_PID} is still running 5s after SIGKILL" in problem
    assert job.returncode is None
    assert [job] == runner._UNFINISHED
    # The one "reap" is the wait that ran into the time limit.
    assert [event for event, _when in job.events] == ["reap", "SIGTERM", "SIGKILL"]
    assert harness.clock == pytest.approx(30 + 5 + 5)

    assert runner._terminate_process(job) is False
    assert _signals(job) == ["SIGTERM", "SIGKILL"]


def test_member_that_ends_just_after_kill_is_waited_for(harness, monkeypatch):
    """PS-R-015: the leader is reaped only once the group has emptied."""
    job = harness.make_job(members_exit_on=())

    def sleep(seconds):
        harness.sleep(seconds)
        if harness.clock >= runner.STOP_GRACE_SECONDS + 2:
            job.members_running = False

    monkeypatch.setattr(runner, "_sleep", sleep)

    assert runner._terminate_process(job) is True
    assert job.events[-1] == ("reap", pytest.approx(7.0, abs=0.1))


def test_without_proc_only_the_leader_decides(harness):
    """Where /proc is missing (macOS) members cannot be seen, so the stop
    waits for the leader alone, as it always did."""
    harness.visible = False
    job = harness.make_job(members_exit_on=())

    assert runner._terminate_process(job) is True

    assert [event for event, _when in job.events] == ["SIGTERM", "SIGKILL", "reap"]
    assert dict(job.events)["SIGKILL"] == pytest.approx(runner.STOP_GRACE_SECONDS)


def test_group_members_reads_proc(monkeypatch, tmp_path):
    """PS-R-009: a zombie has ended, unless another thread of it still runs;
    a command name holding spaces and ")" does not shift the fields."""

    def process(pid, state, pgrp, threads=1, name="job"):
        fields = [state, 1, pgrp, *[0] * 14, threads, 0, 0]
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "stat").write_text(
            f"{pid} ({name}) {' '.join(map(str, fields))}\n"
        )

    process(700, "Z", 700)
    process(701, "S", 700, name="odd) R 1 (name")
    process(702, "Z", 700)
    process(703, "D", 700)
    process(704, "S", 701)
    process(705, "Z", 700, threads=2)
    (tmp_path / "706").mkdir()
    (tmp_path / "self").mkdir()
    monkeypatch.setattr(runner, "_PROC", tmp_path)

    assert runner._group_members(700) == [701, 703, 705]
    assert runner._group_members(702) == []
    # No self/stat: this is not a /proc, so nobody can tell.
    assert not runner._members_visible()
    assert runner._group_has_members(702) is True
    (tmp_path / "self" / "stat").write_text("")
    assert runner._group_has_members(702) is False


@pytest.fixture
def fake_proc(monkeypatch, tmp_path):
    """A made-up /proc with one live member, 701, of group 700 and one other
    process, 800; ``getpgid`` knows both."""
    for pid, pgrp in ((701, 700), (800, 800)):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "stat").write_text(
            f"{pid} (job) S 1 {pgrp} {'0 ' * 14}1 0 0\n"
        )
    (tmp_path / "self").mkdir()
    (tmp_path / "self" / "stat").write_text("")
    monkeypatch.setattr(runner, "_PROC", tmp_path)
    monkeypatch.setattr(os, "getpgid", {701: 700, 800: 800}.__getitem__)
    return tmp_path


@pytest.mark.parametrize(
    ("error", "members"),
    [
        (FileNotFoundError, []),
        (ProcessLookupError, []),
        (OSError(errno.EMFILE, "no descriptor left"), [701]),
        (PermissionError, [701]),
        (MemoryError, None),
    ],
)
def test_only_a_missing_process_has_ended(fake_proc, monkeypatch, error, members):
    """PS-R-009: a member that cannot be read still runs, and a process of
    another group that cannot be read (another user's) does not count."""

    def read_text(*_args, **_options):
        raise error

    monkeypatch.setattr(Path, "read_text", read_text)
    assert runner._group_members(700) == members
    assert runner._group_has_members(700) is (members != [])


def test_an_unreadable_member_that_ends_has_ended(fake_proc, monkeypatch):
    """PS-R-009: it can end between the failed read and ``getpgid``; any other
    failure there leaves the question open."""
    (fake_proc / "701" / "stat").write_text("garbled")

    def getpgid(_pid):
        raise error

    monkeypatch.setattr(os, "getpgid", getpgid)
    error = ProcessLookupError
    assert runner._group_members(700) == []
    error = PermissionError
    assert runner._group_members(700) is None


UNREADABLE = [OSError(errno.EMFILE, "no descriptor left"), PermissionError()]


@pytest.mark.parametrize("error", UNREADABLE, ids=["EMFILE", "EACCES"])
def test_an_unreadable_dead_leader_has_ended(fake_proc, monkeypatch, error):
    """PS-R-009: ``getpgid`` answers for a zombie too, so the leader's end is
    learned from ``waitid``; when it was reaped elsewhere, nobody can tell."""
    (fake_proc / "700").mkdir()
    monkeypatch.setattr(os, "getpgid", {700: 700, 701: 700, 800: 800}.__getitem__)

    def read_text(*_args, **_options):
        raise error

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(runner, "_leader_exited", lambda _pid: True)
    assert runner._group_members(700) == [701]
    monkeypatch.setattr(runner, "_leader_exited", lambda _pid: False)
    assert runner._group_members(700) == [700, 701]
    monkeypatch.setattr(runner, "_leader_exited", _reaped_elsewhere)
    assert runner._group_members(700) is None


@pytest.mark.parametrize("error", UNREADABLE, ids=["EMFILE", "EACCES"])
def test_a_stop_with_an_unreadable_leader_finishes_at_once(
    harness, monkeypatch, fake_proc, error
):
    """PS-R-013: a leader that ends on TERM and cannot be read (a setuid one
    under hidepid=1) neither uses up the limits nor counts as running."""
    job = harness.make_job()
    job.pid = 700
    (fake_proc / "701").rename(fake_proc / "700")
    monkeypatch.setattr(os, "getpgid", {700: 700, 800: 800}.__getitem__)
    for name in ("_members_visible", "_group_members"):
        monkeypatch.setattr(runner, name, REAL[name])

    def read_text(*_args, **_options):
        raise error

    monkeypatch.setattr(Path, "read_text", read_text)

    assert runner._terminate_process(job) is True
    assert job.events == [("SIGTERM", 0.0), ("SIGKILL", 0.0), ("reap", 0.0)]


@pytest.mark.parametrize("listed", [False, True])
def test_an_unreadable_proc_never_prevents_kill(
    harness, monkeypatch, fake_proc, listed
):
    """PS-R-013, PS-R-015: when /proc cannot be listed, or its entries cannot
    be read, the grace runs out, KILL is sent, and after the limit the job is
    reported as not finished."""
    job = harness.make_job()
    job.pid = 700
    for name in ("_members_visible", "_group_members"):
        monkeypatch.setattr(runner, name, REAL[name])

    def refuse(*_args, **_options):
        raise OSError(errno.EMFILE, "no descriptor left")

    monkeypatch.setattr(Path, "read_text" if listed else "iterdir", refuse)

    assert runner._terminate_process(job) is False

    assert job.events == [("SIGTERM", 0.0), ("SIGKILL", pytest.approx(5))]
    assert harness.clock == pytest.approx(10)
    assert job.returncode is None


def test_proc_that_cannot_be_looked_at_is_still_there(monkeypatch):
    """Only a missing /proc means that members can never be seen."""

    def stat(*_args, **_options):
        raise error

    monkeypatch.setattr(Path, "stat", stat)
    error = PermissionError
    assert runner._members_visible() is True
    error = FileNotFoundError
    assert runner._members_visible() is False
