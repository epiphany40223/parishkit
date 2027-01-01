"""``run_job`` against real processes: stops, leftovers and pipes (#2723).

The stop sequence's logic is tested with fakes in
``test_runner_process_safety.py``. These tests signal real process groups,
so the whole module runs only isolated (tests/conftest.py, PS-R-017,
PS-R-018).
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

import gc
import platform
import signal
import subprocess
import time
import tracemalloc

import pytest

from parishkit import pk_cron_runner as runner
from parishkit.pk_cron_runner import JobConfig, Stop, run_job

pytestmark = pytest.mark.container_only

# Every child ends by itself after this long, so none outlives a failed test
# for long; no test signals one except through run_job.
LIFETIME = 60
# What a result keeps of each stream, and how it says that it cut some.
KEPT = runner.MAX_CAPTURED_OUTPUT_BYTES
TRUNCATED = "... output truncated ...\n"
# The start of every child's script: it says when it is ready, and waits.
PRELUDE = f"""
import os, signal, subprocess, sys, threading, time
from pathlib import Path
HERE = Path(sys.argv[1])

def ready(name="ready"):
    (HERE / name).touch()

def wait_for(name, seconds={LIFETIME}):
    end = time.monotonic() + seconds
    while not (HERE / name).exists() and time.monotonic() < end:
        time.sleep(0.01)

def start(code, **options):
    script = (HERE / "prelude").read_text() + code
    return subprocess.Popen([sys.executable, "-c", script, str(HERE)], **options)
"""


@pytest.fixture(autouse=True)
def signals(monkeypatch):
    """Record each group signal, and refuse any to a group that this test's
    ``run_job`` did not start, before the call (PS-R-017)."""
    started, sent = set(), []
    real_start, real_killpg = runner.start_child, os.killpg

    def start(*args, **options):
        process = real_start(*args, **options)
        started.add(process.pid)
        return process

    def killpg(pgid, signum):
        if pgid not in started or pgid <= 1:
            raise AssertionError(f"signal to a group the test did not start: {pgid}")
        sent.append(signal.Signals(signum).name)
        real_killpg(pgid, signum)

    def kill(*args):
        raise AssertionError(f"unexpected bare kill: {args}")

    monkeypatch.setattr(runner, "start_child", start)
    monkeypatch.setattr(os, "killpg", killpg)
    monkeypatch.setattr(os, "kill", kill)
    return sent


@pytest.fixture
def run(tmp_path):
    """Run a script as a job; it finds its directory in its arguments."""
    (tmp_path / "prelude").write_text(PRELUDE)

    def call(code, timeout=LIFETIME / 2, **options):
        pids = []
        result = run_job(
            JobConfig(
                "real",
                [sys.executable, "-c", PRELUDE + code, str(tmp_path)],
                timeout=timeout,
            ),
            base_env=os.environ,
            on_start=pids.append,
            **options,
        )
        return result, pids[0]

    return call


def cancel_when(path, grace):
    """A ``watch`` that cancels once ``path`` exists."""
    return lambda: Stop("cancelled", grace) if path.exists() else None


def test_a_member_that_ignores_term_is_killed(run, signals, tmp_path):
    """PS-R-013, PS-R-015: the leader ends on TERM; its child ignores it and
    gets KILL after the grace, and the group is empty at the return."""
    result, pid = run(
        """
start('''
signal.signal(signal.SIGTERM, signal.SIG_IGN)
ready()
wait_for("never")
''')
wait_for("never")
""",
        watch=cancel_when(tmp_path / "ready", 1),
    )
    assert result.stopped == "cancelled"
    assert result.finished
    assert result.returncode == -signal.SIGTERM
    assert result.elapsed >= 1
    assert signals == ["SIGTERM", "SIGKILL"]
    assert runner._group_members(pid) == []


def test_a_member_left_by_a_clean_exit_is_stopped(run, signals):
    """PS-R-009, PS-R-013: the job's success stands, its leftover is named and
    is gone at the return."""
    result, pid = run(
        """
start('ready("child"); wait_for("never")')
wait_for("child")
print("done")
""",
        stop_leftovers=True,
        stop_grace=5,
    )
    assert result.ok, result
    assert result.stdout == "done\n"
    assert result.stopped is None
    assert "left processes running" in result.problems[0]
    assert signals == ["SIGTERM", "SIGKILL"]
    assert runner._group_members(pid) == []


def test_a_full_pipe_during_a_stop_is_read(run, signals, tmp_path):
    """PS-R-005, PS-R-013 (V6): a job that on TERM writes far more than a pipe
    holds ends by itself within the grace, and its last words are read."""
    result, _pid = run(
        """
def stop(*_args):
    sys.stdout.write("x" * 500_000 + "last words")
    sys.stdout.flush()
    os._exit(7)

signal.signal(signal.SIGTERM, stop)
ready()
wait_for("never")
""",
        watch=cancel_when(tmp_path / "ready", 20),
        output_limit=1_000_000,
    )
    assert result.returncode == 7
    assert result.elapsed < 20
    assert result.stdout == TRUNCATED + "x" * (KEPT - 10) + "last words"
    assert result.stopped == "cancelled"


def test_output_in_a_tight_loop_is_stopped_at_the_limit(run, signals):
    """PS-R-013 (V10): a job that writes without end, TERM ignored, is stopped
    at the output limit, and the supervisor's memory stays flat."""
    tracemalloc.start()
    try:
        result, _pid = run(
            """
signal.signal(signal.SIGTERM, signal.SIG_IGN)
while True:
    os.write(1, b"y" * 65536)
""",
            output_limit=100_000,
            stop_grace=1,
        )
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result.stopped == "output"
    assert result.finished
    assert result.elapsed < 10
    assert result.stdout == TRUNCATED + "y" * KEPT
    assert signals == ["SIGTERM", "SIGKILL"]
    assert peak < 4_000_000


def test_a_pipe_held_outside_the_group_delays_nothing(run, signals, tmp_path):
    """PS-R-005: a process in a session of its own keeps the output pipe open
    after the group has gone; the result does not wait for it."""
    try:
        result, _pid = run(
            """
start('ready("outside"); wait_for("release"); ready("outlived")',
      start_new_session=True)
wait_for("outside")
print("done")
""",
            output_limit=1000,
            stop_leftovers=True,
        )
        assert result.ok, result
        assert result.stdout == "done\n"
        assert result.elapsed < 15
        # To its own emptied group only: the process outside still runs.
        assert signals == ["SIGTERM", "SIGKILL"]
        assert not (tmp_path / "outlived").exists()
    finally:
        (tmp_path / "release").touch()
    end = time.monotonic() + 20
    while not (tmp_path / "outlived").exists():
        assert time.monotonic() < end, "the process outside the group was killed"
        time.sleep(0.01)


def test_an_unfinished_leader_is_never_reaped(run, monkeypatch):
    """PS-R-009, PS-R-015: the leader of a group that did not finish stays a
    zombie, so its number stays taken, through a garbage collection and
    another Popen, which reaps handles that were dropped. The stuck member
    is pretended: no test can make a real one."""
    monkeypatch.setattr(runner, "_UNFINISHED", [])
    monkeypatch.setattr(runner, "_group_members", lambda pgid: [pgid])
    result, pid = run("", stop_leftovers=True, stop_grace=0, reap_limit=0)
    assert not result.finished
    assert result.returncode == 0
    gc.collect()
    subprocess.Popen([sys.executable, "-c", ""]).wait(timeout=LIFETIME)
    try:
        assert runner._leader_exited(pid) is True
    finally:
        [process] = runner._UNFINISHED
        assert process.wait(timeout=LIFETIME) == 0


def test_a_member_whose_first_thread_ended_still_counts(run, tmp_path):
    """PS-R-009: such a process is a zombie in /proc while another of its
    threads runs, as one stuck in the kernel would be after KILL."""
    number = {"x86_64": 60, "aarch64": 93}.get(platform.machine())
    assert number, "add this machine's number of the exit system call"
    seen = []

    def watch():
        if (tmp_path / "pid").exists() and not seen:
            pid = int((tmp_path / "pid").read_text())
            stat = (runner._PROC / str(pid) / "stat").read_text()
            if stat.rpartition(")")[2].split()[0] == "Z":
                seen.append((pid, runner._group_members(os.getpgid(pid))))
                (tmp_path / "release").touch()

    result, leader = run(
        f"""
child = start('''
import ctypes
def rest():
    wait_for("release")
    os._exit(0)
threading.Thread(target=rest).start()
(HERE / "part").write_text(str(os.getpid()))
(HERE / "part").rename(HERE / "pid")
ctypes.CDLL(None).syscall({number}, 0)
''')
sys.exit(child.wait())
""",
        watch=watch,
    )
    assert result.ok, result
    [(pid, members)] = seen
    assert pid != leader
    assert members == [leader, pid]


def test_the_job_gets_the_descriptors_it_was_passed(run):
    """A pipe of the caller's own reaches the job under the same number."""
    reader, writer = os.pipe()
    try:
        result, _pid = run(
            f"os.write({writer}, b'progress')", pass_fds=[writer], output_limit=1000
        )
        os.close(writer)
        writer = None
        assert result.ok, result
        assert os.read(reader, 100) == b"progress"
        assert os.read(reader, 100) == b""
    finally:
        os.close(reader)
        if writer is not None:
            os.close(writer)


def test_a_real_timeout_is_finished_without_delay(run, signals):
    """PS-R-013: with the defaults, a group that ends on TERM is reaped well
    before its grace is over."""
    began = time.monotonic()
    result, pid = run('start("wait_for(\'never\')")\nwait_for("never")', timeout=2)
    assert result.timed_out
    assert result.finished
    assert time.monotonic() - began < 2 + runner.STOP_GRACE_SECONDS
    assert signals == ["SIGTERM", "SIGKILL"]
    assert runner._group_members(pid) == []


# Both leave a member that hides from a look at /proc: the one that is listed
# ends before it is read, and its child is not listed yet. What survives its
# job says so in a file, 1.5 s after the start, and ends.
ONE_HOP = """
import os, sys, time
if os.fork():
    os._exit(0)
time.sleep(float(sys.argv[2]))
if os.fork():
    os._exit(0)
time.sleep(1.5)
open(sys.argv[1], "w").close()
"""
MANY_HOPS = """
import os, sys, time
end = time.monotonic() + 1.5
while time.monotonic() < end:
    if os.fork():
        os._exit(0)
open(sys.argv[1], "w").close()
"""


@pytest.mark.parametrize(
    ("code", "runs"), [(ONE_HOP, 50), (MANY_HOPS, 60)], ids=["one", "many"]
)
def test_a_member_that_hides_by_forking_is_gone_at_the_return(tmp_path, code, runs):
    """PS-R-009: ``stop_leftovers`` promises an empty group. One look at /proc
    alone missed such a member in 4 of 200 and 43 of 60 runs."""
    for number in range(runs):
        arguments = [str(tmp_path / str(number)), str(number % 40 / 1000)]
        result = run_job(
            JobConfig("hop", [sys.executable, "-S", "-c", code, *arguments]),
            base_env=os.environ,
            stop_leftovers=True,
            stop_grace=0.2,
        )
        assert result.ok, result
    time.sleep(2)
    assert list(tmp_path.iterdir()) == []
