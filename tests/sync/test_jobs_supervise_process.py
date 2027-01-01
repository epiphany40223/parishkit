"""One step's thread with the real ``run_job``, real children and the real
worker (jobs spec, Supervision; #2214 task 5.5).

It signals real process groups, so the whole module runs only isolated
(PS-R-017, PS-R-018).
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

import contextlib
import json
import logging
import signal
import subprocess
import threading
import time
from pathlib import Path

import pytest

from parishkit import pk_cron_runner as runner
from parishkit.sync import worker
from parishkit.sync.jobs import supervise
from parishkit.sync.jobs.models import State
from parishkit.sync.jobs.supervise import Order, StepThread

from .worker_site import API_KEY, LIMIT, environment, until_it_waits

pytestmark = pytest.mark.container_only

# Every child here ends by itself after this long.
LIFETIME = 60
# A child that ignores TERM, with a child of its own that does too.
DEAF = f"""
import signal, subprocess, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if len(sys.argv) > 1:
    subprocess.Popen([sys.executable, "-c", Path(sys.argv[1], "code").read_text()])
    Path(sys.argv[1], "ready").touch()
time.sleep({LIFETIME})
"""


@pytest.fixture(autouse=True)
def signals(monkeypatch):
    """Record each group signal, and refuse any to a group that this test's
    ``run_job`` did not start, before the call (PS-R-017)."""
    started, sent = set(), []
    real_start, real_killpg = runner.start_child, os.killpg

    def start(*args, **options):
        """Start it, and know its group."""
        process = real_start(*args, **options)
        started.add(process.pid)
        return process

    def killpg(pgid, signum):
        """Only a group from ``start``."""
        if pgid not in started or pgid <= 1:
            raise AssertionError(f"signal to a group the test did not start: {pgid}")
        sent.append(signal.Signals(signum).name)
        real_killpg(pgid, signum)

    def kill(*args):
        """Never."""
        raise AssertionError(f"unexpected bare kill: {args}")

    monkeypatch.setattr(runner, "start_child", start)
    monkeypatch.setattr(os, "killpg", killpg)
    monkeypatch.setattr(os, "kill", kill)
    return sent


@pytest.fixture
def up():
    """Set while Sync's web worker goes on."""
    event = threading.Event()
    event.set()
    return event


@pytest.fixture
def start(site, up, monkeypatch):
    """Starts a job's step in a thread of its own. None is left at the end."""
    monkeypatch.setattr(worker, "environment", environment)
    threads = []

    def begin(job="wait", timeout=LIMIT, stall_timeout=LIMIT):
        """One step."""
        step = StepThread(
            Order(
                site.steps[job],
                1,
                "probe",
                job,
                False,
                timeout,
                stall_timeout,
                site.paths,
            ),
            alive=up.is_set,
            ended=threading.Event(),
            give_up=lambda why: pytest.fail(why),
        )
        step.start()
        threads.append(step)
        return step

    yield begin
    up.clear()
    for step in threads:
        step.thread.join(LIMIT)
        assert not step.thread.is_alive()


@pytest.fixture
def deaf(monkeypatch, tmp_path):
    """Every step is ``DEAF`` instead, with a grace of 1 s. Returns what waits
    until it is."""
    (tmp_path / "code").write_text(DEAF)
    command = [sys.executable, "-c", DEAF, str(tmp_path)]
    monkeypatch.setattr(worker, "command", lambda *args, **options: command)
    monkeypatch.setattr(supervise, "GRACE", 1.0)
    return lambda: wait_for(tmp_path / "ready")


def wait_for(path):
    """Until a file is there."""
    end = time.monotonic() + LIMIT
    while not path.exists():
        assert time.monotonic() < end, f"no {path.name}"
        time.sleep(0.02)


def ending(step):
    """The step's outcome, once it has ended."""
    assert step._ended.wait(LIMIT)
    return step.outcome


def open_files(pid):
    """What a process has open, without what it closes meanwhile, as one that
    is starting does all the time."""
    held = set()
    for each in Path(f"/proc/{pid}/fd").iterdir():
        with contextlib.suppress(FileNotFoundError):
            held.add(os.readlink(each))
    return held


# ---- Stops against children that ignore TERM ---------------------------------


@pytest.mark.parametrize(
    ("limits", "state"),
    [
        ({}, State.CANCELLED),
        ({"stall_timeout": 3}, State.STALLED),
        ({"timeout": 3}, State.TIMED_OUT),
    ],
)
def test_a_child_that_ignores_term(start, deaf, signals, caplog, limits, state):
    """PS-R-013, PS-R-014: recorded, TERM, a grace, KILL, and the whole group is
    gone once the thread says how it ended."""
    before = []
    handler = logging.Handler()
    handler.emit = lambda record: (
        before.append(list(signals)) if "Stopping" in record.getMessage() else None
    )
    logger = logging.getLogger("parishkit.sync")
    logger.addHandler(handler)
    try:
        step = start(**limits)
        deaf()
        if state == State.CANCELLED:
            step.cancel()
        outcome = ending(step)
    finally:
        logger.removeHandler(handler)
    assert outcome.state == state and not outcome.stuck
    assert before == [[]] and signals == ["SIGTERM", "SIGKILL"]
    assert runner._group_members(step._pid) == []
    assert outcome.live.peak > 1_000_000


def test_a_shutdown_cuts_a_grace_short(start, deaf, up, signals, monkeypatch):
    """A cancel's 30 s become the shutdown's."""
    monkeypatch.setattr(supervise, "GRACE", 30.0)
    monkeypatch.setattr(supervise, "SHUTDOWN_GRACE", 1.0)
    step = start()
    deaf()
    step.cancel()
    end = time.monotonic() + LIMIT
    while not signals:
        assert time.monotonic() < end
        time.sleep(0.02)
    began = time.monotonic()
    up.clear()
    assert ending(step).state == State.CANCELLED
    assert time.monotonic() - began < 10
    assert signals == ["SIGTERM", "SIGKILL"]


def test_two_steps_know_nothing_of_each_other(start, deaf):
    """Neither holds an end of the other's pipe open, and a stop of one leaves
    the other alone."""
    first = start()
    deaf()
    second = start("store")
    end = time.monotonic() + LIMIT
    while second._pid is None:
        assert time.monotonic() < end
        time.sleep(0.02)
    for step, other in ((first, second), (second, first)):
        held = open_files(step._pid)
        inode = os.fstat(other._pipe._out).st_ino
        assert f"pipe:[{os.fstat(step._pipe._out).st_ino}]" in held
        assert f"pipe:[{inode}]" not in held
    first.cancel()
    assert ending(first).state == State.CANCELLED
    assert second.outcome is None and runner._group_members(second._pid) != []


# ---- The real worker ---------------------------------------------------------


def test_what_the_worker_is_given(start, site, caplog):
    """PS-R-002 to PS-R-005, through ``run_job``: its arguments, environment
    and pipe, a group of its own and no standard input."""
    caplog.set_level(logging.INFO)
    step = start("surroundings")
    outcome = ending(step)
    assert outcome.state == State.SUCCEEDED, outcome
    assert outcome.summary == "Looked around."
    found = json.loads((site.place / "found").read_text())
    assert found["environment"] == environment()
    command = worker.command(
        step.order.step, site.paths, parent=os.getpid(), pipe=step._pipe.into
    )
    assert found["arguments"] == command
    assert found["group"] and found["input"] == "/dev/null"
    messages = [record.getMessage() for record in caplog.records]
    assert "the key is [redacted]" in messages
    assert "Its standard output:\nprinted" in messages
    # It left nothing behind, so nothing was stopped.
    assert "Stopping step" not in caplog.text


def test_the_key_isnt_in_what_is_printed(start, caplog):
    """In pieces, as bytes, as an error, or where the log's part begins."""
    caplog.set_level(logging.INFO)
    step = start("chatty")
    assert ending(step).state == State.SUCCEEDED
    output, error = (
        record.getMessage().split("\n", 1)
        for record in caplog.records
        if "standard" in record.getMessage()
    )
    assert error == ["Its standard error:", "[redacted] as an error"]
    assert output[0] == "Its standard output (only its end):"
    # The cut fell within what stands for the key, never within the key.
    assert output[1].startswith("cted].")
    assert len(output[1]) == 8000
    for part in (API_KEY, API_KEY[:9], API_KEY[9:], API_KEY[-8:]):
        assert part not in caplog.text


def test_a_step_that_prints_without_end(start, caplog, signals):
    """It is stopped at the limit, and only the end is logged."""
    caplog.set_level(logging.INFO)
    outcome = ending(start("flood"))
    assert outcome.state == State.FAILED
    assert outcome.reason == "It wrote too much text, so Sync stopped it."
    assert signals[0] == "SIGTERM"
    assert len(caplog.text) < 30_000


def test_a_cancel_lets_the_job_clean_up(start, site):
    """TERM reaches the real worker, whose job cleans up."""
    step = start("wait")
    until_it_waits(site)
    step.cancel()
    outcome = ending(step)
    assert outcome.state == State.CANCELLED and outcome.started
    assert (site.place / "cleaned").exists()


def test_a_step_dies_with_its_supervisor(site):
    """A process with the thread in it is killed: the kernel ends the step, and
    the step cleans nothing up. The test signals only its own child, by
    its unreaped handle, and looks for the step without touching it."""
    code = """
import json, sys, threading, time
from parishkit.sync import worker
import django
django.setup()
from parishkit.sync.jobs.supervise import Order, StepThread
number, environment, *command = sys.argv[1:]
worker.environment = lambda: json.loads(environment)
paths = worker.bootstrap(worker.parse(command))
step = StepThread(
    Order(int(number), 1, "probe", "wait", False, 60, 60, paths),
    alive=lambda: True, ended=threading.Event(),
)
step.start()
while step._pid is None:
    time.sleep(0.01)
print(step._pid, flush=True)
time.sleep(60)
"""
    number = site.steps["wait"]
    command = worker.command(number, site.paths, parent=1, pipe=3)[4:]
    given = environment()
    helper = subprocess.Popen(
        [sys.executable, "-c", code, str(number), json.dumps(given), *command],
        env={**given, "DJANGO_SETTINGS_MODULE": "parishkit.sync.settings.test"},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        entry = Path("/proc", str(int(helper.stdout.readline())), "stat")
        began = entry.read_text().rpartition(")")[2].split()[19]
        until_it_waits(site)
    finally:
        # Not ``helper.kill``, which the fixture above refuses with the rest:
        # this handle is the test's own and not reaped yet (PS-R-006).
        signal.pidfd_send_signal(descriptor := os.pidfd_open(helper.pid), 9)
        os.close(descriptor)
        helper.wait(LIMIT)
        helper.stdout.close()

    def runs():
        """Whether that very process is still there."""
        try:
            fields = entry.read_text().rpartition(")")[2].split()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return fields[19] == began and fields[0] not in "ZX"

    end = time.monotonic() + 10
    while runs():
        assert time.monotonic() < end, "the step lives on"
        time.sleep(0.02)
    assert not (site.place / "cleaned").exists()


def test_the_worker_ends(tmp_path):
    """With status 1 and its reason on standard error, other threads or not."""
    code = """
import threading, time
import django
django.setup()
from parishkit.sync.jobs.supervise import end_worker
threading.Thread(target=time.sleep, args=(60,)).start()
threading.Thread(target=end_worker, args=("a made-up reason",)).start()
time.sleep(60)
"""
    began = time.monotonic()
    ended = subprocess.run(
        [sys.executable, "-c", code],
        env={**environment(), "DJANGO_SETTINGS_MODULE": "parishkit.sync.settings.test"},
        capture_output=True,
        text=True,
        timeout=LIMIT,
    )
    assert ended.returncode == 1
    assert "parishkit-sync: ending: a made-up reason" in ended.stderr
    assert time.monotonic() - began < 30
