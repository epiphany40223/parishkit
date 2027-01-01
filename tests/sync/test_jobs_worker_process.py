"""A real step in a process of its own (jobs spec, Child processes and How a
step dies with its supervisor; #2214 task 3.4).

Each test starts the worker with ``worker.command`` and ``worker.environment``
in a session of its own, as the scheduler will, against a database file and
the ``PROBE`` module of ``fake_module.working``. It signals real processes, so
the whole module runs only isolated (PS-R-017, PS-R-018).

The supervisor's part, ``run_job``, is not used: ``test_jobs_supervise_process.py``
tests the two together.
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
import signal
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from parishkit import child_start
from parishkit.sync import worker
from parishkit.sync.jobs.protocol import Heartbeat, Log, Reader, Result

from .worker_site import API_KEY, LIMIT, environment, until_it_waits

pytestmark = pytest.mark.container_only


def start(site, job, pipe, parent=None, **options):
    """Start a job's step as ``run_job`` does."""
    return child_start.start_child(
        site.command(job, pipe, parent),
        env=environment(),
        stdin=subprocess.DEVNULL,
        pass_fds=[pipe],
        start_new_session=True,
        **options,
    )


def run(site, job, during=lambda process: None, **options):
    """Run a job's step: what it printed with its exit status, and what came
    through the pipe, which holds all that these jobs send. ``during`` is
    given the process while it runs."""
    out, into = os.pipe()
    with os.fdopen(out, "rb") as pipe:
        try:
            process = start(
                site,
                job,
                into,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                **options,
            )
        finally:
            os.close(into)
        try:
            during(process)
            stdout, stderr = process.communicate(timeout=LIMIT)
        finally:
            # Only ever a child that has not been waited for.
            if process.poll() is None:
                process.kill()
                process.wait()
        data = pipe.read()
    told = []
    reader = Reader(told.append)
    events = reader.feed(data)
    reader.close()
    assert told == []
    assert API_KEY not in data.decode() + stdout + stderr
    result = subprocess.CompletedProcess(job, process.returncode, stdout, stderr)
    return result, events, reader.result


def test_what_a_step_is_given(site):
    """PS-R-002: its environment is exactly the one built for it. Sync's own
    rule: its arguments are numbers and paths. PS-R-003, PS-R-004 and
    PS-R-005: default signals, a group of its own and no standard input."""
    result, events, said = run(site, "surroundings")
    assert result.returncode == 0, result.stderr
    assert said == Result("succeeded", "Looked around.", "")
    assert result.stdout == "printed\n" and result.stderr == ""
    assert Log(20, "the key is [redacted]", {}) in events
    text = (site.place / "found").read_text()
    assert API_KEY not in text
    found = json.loads(text)
    assert found["secret"] is True
    assert found["environment"] == environment()
    # The pipe's number is the one part that isn't known here.
    command = site.command("surroundings", 0)
    at = command.index("--pipe") + 1
    assert found["arguments"][:at] == command[:at]
    assert found["arguments"][at].isdecimal()
    assert found["arguments"][at + 1 :] == command[at + 1 :]
    assert found["group"] and found["input"] == "/dev/null"
    assert str(Path.cwd()) not in found["path"] and "" not in found["path"]
    status = dict(
        line.split(":\t", 1) for line in found["status"].splitlines() if ":\t" in line
    )
    assert int(status["SigBlk"], 16) == 0
    # Python itself ignores these two, in every program.
    own = {signal.SIGPIPE, signal.SIGXFSZ}
    ignored = {n for n in range(1, 65) if int(status["SigIgn"], 16) >> (n - 1) & 1}
    assert ignored - {32, 33} == own
    before = int(Path("/proc/self/oom_score_adj").read_text())
    assert int(found["oom"]) == min(before + 500, 1000)


def test_a_job_that_crashes(site):
    """Its exceptions' text, which holds the key here, is nowhere (``run``),
    also where Python itself reports one: in a callback and in a thread."""
    result, events, said = run(site, "crash")
    assert result.returncode == 1 and events == [said]
    assert said.reason == "The job stopped because of an unexpected error."
    assert said.where.startswith("CancelledError: ") and "in perform" in said.where
    assert result.stdout == ""
    assert result.stderr == "worker: LookupError at []\nworker: OSError at []\n"


def test_term_runs_the_jobs_clean_up(site):
    """A stop's TERM reaches the job's ``finally``, well within its grace,
    and the step sends no result (PS-R-013)."""

    def stop(process):
        """Cancel once the job waits."""
        until_it_waits(site)
        process.terminate()

    result, events, said = run(site, "wait", during=stop)
    assert result.returncode == 143 and result.stderr == ""
    assert (site.place / "cleaned").exists()
    assert events == [Heartbeat()] and said is None


def test_term_while_the_database_is_locked(site):
    """SQLite's wait for its lock can't be interrupted, so it ends well
    within the 5 s that a step has when Sync itself stops."""
    took = []

    def stop(process):
        """Stop the job in its wait for the lock that is held here."""
        other = sqlite3.connect(site.paths.database, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            until_it_waits(site)
            time.sleep(0.5)
            began = time.monotonic()
            process.terminate()
            process.wait(timeout=LIMIT)
            took.append(time.monotonic() - began)
        finally:
            other.close()

    result, events, said = run(site, "store", during=stop)
    assert result.returncode == 143 and events == [] and said is None
    assert took[0] < worker.LOCK_WAIT + 1 < 5


def test_a_change_of_state_outlasts_a_long_lock(site):
    """A job that has sent its mail can still record it."""

    def hold(process):
        """Hold the lock for longer than one wait of the step's."""
        other = sqlite3.connect(site.paths.database, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            until_it_waits(site)
            time.sleep(worker.LOCK_WAIT + 1)
            assert process.poll() is None
        finally:
            other.close()

    result, _, said = run(site, "store", during=hold)
    assert result.returncode == 0 and said == Result("succeeded", "", "")


def test_a_step_whose_parent_is_another_does_nothing(site):
    """As when the one that started it has ended already."""
    result, events, _ = run(site, "wait", parent=os.getpid() + 1)
    assert result.returncode == 1 and events == []
    assert "has ended" in result.stderr
    assert not (site.place / "waiting").exists()


@pytest.mark.parametrize("wrapped", [False, True])
def test_a_step_dies_with_the_thread_that_started_it(site, monkeypatch, wrapped):
    """V2: the kernel kills it, so nothing of it runs on, not even its
    clean-up. Also when ``start_child`` had to go through its wrapper, whose
    ``exec`` keeps the process. This process, its parent by number, goes on."""
    if wrapped:
        monkeypatch.setattr(child_start, "_leaks", lambda restore: True)
    out, into = os.pipe()
    started = []

    def supervise():
        """Start a step, and end while it works."""
        started.append(start(site, "wait", into))
        until_it_waits(site)

    thread = threading.Thread(target=supervise)
    thread.start()
    thread.join()
    try:
        # No signal is sent from here: one that lives on ends by itself.
        assert started[0].wait(timeout=10) == -signal.SIGKILL
        assert (site.place / "waiting").exists()
        assert not (site.place / "cleaned").exists()
    finally:
        os.close(out)
        os.close(into)
