"""One job's partitions of one engine run side by side (#4090).

No test here signals a process: ``stop_groups`` is stubbed throughout, and
the children are stand-ins or short scripts that end by themselves.
"""

import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from parishkit.stewardship import quality_browser
from parishkit.stewardship.quality_pytest import (
    failures_path,
    progress_path,
    running_path,
)
from parishkit.stewardship.quality_sharding import (
    BROWSER_ENGINES,
    BROWSER_JOBS,
    BROWSER_PR_JOBS,
    parse_browser_runs,
    side_by_side,
)

# At least as many as any browser job of CI has (#4231).
RUNS = [("chromium", 1, 3), ("chromium", 2, 3), ("chromium", 3, 3)]
# The engines whose partitions share a job in CI (#4235).
PAIRED = ("chromium", "firefox")
# Longer than any wait here needs; reaching it is a failure.
LIMIT = 20
# A child pytest's stand-in: it runs the case in CASES for its partition,
# with the options quality_browser gave it, and writes a receipt.
CHILD = """
import json, os, sys, time
from pathlib import Path
options = dict(a.split("=", 1) for a in sys.argv[2:] if "=" in a)
part = options["--ci-browser-partition"]
engine = options["--ci-browser-engine"]
receipt = Path(options["--ci-browser-evidence"])
print("CI_BROWSER_PARTITION", engine, part + ": 1 out of 3")
print("to standard error", part, file=sys.stderr)
print("base", part, options["--basetemp"])
index, count = map(int, part.split("/"))
node = "t.py::case%d" % index
mode = sys.argv[1].split(",")[index - 1]
if mode == "fail":
    Path(str(receipt) + ".failed").write_text(node + "\\n")
    sys.exit(1)
if mode != "empty":
    receipt.write_text(json.dumps({"engine": engine, "partition": [index, count],
        "selected": [node], "executed": [node]}))
"""


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No job start, summary or kept logs from outside, and no real signal."""
    for name in (
        quality_browser.JOB_STARTED_ENV,
        quality_browser.PROGRESS_DIR_ENV,
        "GITHUB_STEP_SUMMARY",
    ):
        monkeypatch.delenv(name, raising=False)

    def stop_groups(processes, **options):
        """Mark stand-ins stopped; a real child must never get here."""
        for process in processes:
            process.stopped()

    monkeypatch.setattr(quality_browser.quality_process, "stop_groups", stop_groups)


def runs_of(engine):
    """RUNS, of ENGINE."""
    return [(engine, index, count) for _, index, count in RUNS]


def scripted(monkeypatch, modes):
    """Have quality_browser start CHILD, with MODES, in place of pytest."""
    start = quality_browser.start_child

    def start_child(command, **options):
        """Keep the pytest options, and everything about how it is started."""
        assert command[1:3] == ["-m", "pytest"]
        return start([sys.executable, "-c", CHILD, modes, *command[3:]], **options)

    monkeypatch.setattr(quality_browser, "start_child", start_child)


class Hung:
    """A child that never ends until it is stopped, with a pipe of its own.

    ``name`` is its partition; its last test is recorded as running.
    """

    def __init__(self, command, stopped):
        """Write the sidecars a hung pytest would leave; start nothing."""
        options = dict(a.split("=", 1) for a in command if "=" in a)
        receipt = Path(options["--ci-browser-evidence"])
        self.name = options["--ci-browser-partition"]
        self.args, self.returncode, self.log = command, None, stopped
        running_path(receipt).write_text(f"t.py::hung{self.name}\n")
        progress_path(receipt).write_text(f"START t.py::hung{self.name}\n")
        reader, self.writer = os.pipe()
        self.stdout = os.fdopen(reader, "rb")

    def wait(self, timeout=None):
        """Time out, as a wait for a hung child does."""
        time.sleep(min(timeout, 0.01))
        raise subprocess.TimeoutExpired("pytest", timeout)

    def stopped(self):
        """Record the stop, and close the pipe as the process's end would."""
        self.log.append((self.name, threading.current_thread().name))
        self.returncode = -15
        os.write(self.writer, b"last words\n")
        os.close(self.writer)


def test_only_one_engines_partitions_run_side_by_side():
    """Not one partition alone, nor those of two engines, which run in turn.

    No job of CI has more to it than RUNS has here. Which of them run side by
    side is the choice of the two lists alone (#4235).
    """
    assert side_by_side(parse_browser_runs("firefox:1/8 firefox:8/8"))
    assert not side_by_side(parse_browser_runs("chromium:1/5"))
    assert not side_by_side(parse_browser_runs("chromium:1/9 webkit:1/9"))
    for job in map(parse_browser_runs, BROWSER_JOBS + BROWSER_PR_JOBS):
        assert len(job) <= len(RUNS)


def test_all_partitions_run_at_once_with_the_whole_budget(monkeypatch, capfd):
    """Each waits for the others to have started, which in turn would deadlock."""
    together = threading.Barrier(3)
    limits = []

    def run_engine(root, engine, index, count, timeout, cancel):
        """Meet the other partitions, or fail after LIMIT seconds."""
        together.wait(timeout=LIMIT)
        limits.append(timeout)

    monkeypatch.setattr(quality_browser, "run_engine", run_engine)
    assert quality_browser.run_job(Path.cwd(), RUNS) == []
    assert limits == [quality_browser.JOB_SECONDS] * 3
    assert (
        "CI_BROWSER_JOB_BUDGET 3,000 s for 3 partition(s) side by side, "
        "all of it for each; setup used 0 s of the 3,600 s job limit\n"
    ) in capfd.readouterr().out


@pytest.mark.parametrize("engine", BROWSER_ENGINES)
def test_each_partition_has_its_own_prefix_receipt_and_folder(
    monkeypatch, capfd, tmp_path, engine
):
    """Real children: every line is tagged, standard error too, and all prove
    their own cases; their temporary roots differ and are gone afterwards.
    Each engine's partitions may share a job (#4235)."""
    scripted(monkeypatch, "pass,pass,pass")
    assert quality_browser.run_job(tmp_path, runs_of(engine)) == []
    captured = capfd.readouterr()
    lines = captured.out.splitlines()
    bases = set()
    for index in (1, 2, 3):
        tag = f"[{engine} {index}/3] "
        assert f"{tag}CI_BROWSER_PARTITION {engine} {index}/3: 1 out of 3" in lines
        assert f"{tag}to standard error {index}/3" in lines
        assert f"CI_BROWSER_COMPLETE {engine} {index}/3: 1 executed cases" in lines
        (base,) = [x for x in lines if x.startswith(f"{tag}base {index}/3 ")]
        bases.add(base.rsplit(" ", 1)[1])
    assert len(bases) == 3
    assert not any(Path(base).parent.exists() for base in bases)
    assert captured.err == ""


@pytest.mark.parametrize("engine", PAIRED)
@pytest.mark.parametrize(
    ("mode", "reason"),
    [("fail", "returned non-zero exit status 1"), ("empty", "valid completion")],
)
def test_a_failed_partition_leaves_the_others_running(
    monkeypatch, capfd, tmp_path, mode, reason, engine
):
    """A failure, or an exit without a receipt, fails the job by name; the
    other partitions still prove their cases."""
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    scripted(monkeypatch, f"{mode},pass,pass")
    assert quality_browser.run_job(tmp_path, runs_of(engine)) == [f"{engine} 1/3"]
    out = capfd.readouterr().out
    assert re.search(rf"^CI_BROWSER_FAILED {engine} 1/3: .*{reason}", out, re.M)
    for index in (2, 3):
        assert f"CI_BROWSER_COMPLETE {engine} {index}/3: 1 executed cases\n" in out
    assert (f"- `t.py::case1` ({engine} 1/3)" in summary.read_text()) is (
        mode == "fail"
    )
    # The failed test is named again after all have finished.
    last = out.rstrip().splitlines()[-1]
    named = last == f"CI_BROWSER_FAILED_TEST {engine} 1/3: t.py::case1"
    assert named is (mode == "fail")


@pytest.mark.parametrize("engine", PAIRED)
def test_a_hung_partition_is_named_and_the_others_finish(
    monkeypatch, capfd, tmp_path, engine
):
    """The budget kill stops only the hung child and names its last test."""
    stopped = []
    scripted(monkeypatch, "pass,pass,pass")
    real = quality_browser.start_child

    def start_child(command, **options):
        """Partition one hangs; the others are real children."""
        if "--ci-browser-partition=1/3" in command:
            return Hung(command, stopped)
        return real(command, **options)

    monkeypatch.setattr(quality_browser, "start_child", start_child)
    # The hung child's waits return at once, so its budget is spent by calls;
    # the real children end well inside it.
    monkeypatch.setattr(quality_browser, "JOB_SECONDS", 3)
    assert quality_browser.run_job(tmp_path, runs_of(engine)) == [f"{engine} 1/3"]
    assert [name for name, _ in stopped] == ["1/3"]
    out = capfd.readouterr().out
    assert f"CI_BROWSER_KILL_REPORT {engine} 1/3: partition budget ran out" in out
    assert "  running: t.py::hung1/3\n" in out
    assert f"CI_BROWSER_BUDGET_KILLED {engine} 1/3: running t.py::hung1/3 after" in out
    for index in (2, 3):
        assert f"CI_BROWSER_COMPLETE {engine} {index}/3: 1 executed cases\n" in out


@pytest.mark.parametrize("raised", [KeyboardInterrupt, SystemExit])
def test_an_interrupted_job_stops_every_child_itself(monkeypatch, capfd, raised):
    """Each child is stopped once, by the thread that waits for it, before
    the interrupt goes on; the earlier signal handler is back afterwards."""
    stopped, started = [], []

    def start_child(command, **options):
        """Three hung children."""
        started.append(Hung(command, stopped))
        return started[-1]

    def interrupted(futures, timeout):
        """The job's own wait ends in the interrupt once all have started."""
        deadline = time.monotonic() + LIMIT
        while len(started) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        raise raised

    monkeypatch.setattr(quality_browser, "start_child", start_child)
    monkeypatch.setattr(quality_browser, "wait", interrupted)
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(raised):
        quality_browser.run_job(Path.cwd(), RUNS)
    assert signal.getsignal(signal.SIGTERM) is before
    assert sorted(name for name, _ in stopped) == ["1/3", "2/3", "3/3"]
    assert threading.main_thread().name not in {thread for _, thread in stopped}
    out = capfd.readouterr().out
    for index in (1, 2, 3):
        assert (
            f"CI_BROWSER_KILL_REPORT chromium {index}/3: interrupted or cancelled"
        ) in out
        # What the child still printed comes before its report.
        assert out.index(f"[chromium {index}/3] last words\n") < out.index(
            f"CI_BROWSER_KILL_REPORT chromium {index}/3"
        )
    assert "CI_BROWSER_FAILED" not in out


def test_sigterm_reaches_the_partitions_as_an_exit(monkeypatch):
    """While they run, TERM raises SystemExit in the job (``terminated``)."""
    handlers = []

    def run_engine(*args, **options):
        """Note the handler in place while a partition runs."""
        handlers.append(signal.getsignal(signal.SIGTERM))

    monkeypatch.setattr(quality_browser, "run_engine", run_engine)
    quality_browser.run_job(Path.cwd(), RUNS)
    assert handlers == [quality_browser.terminated] * 3


@pytest.mark.parametrize(
    ("error", "what"),
    [
        (subprocess.TimeoutExpired("pytest", 9), "partition budget ran out"),
        (KeyboardInterrupt(), "interrupted or cancelled"),
    ],
)
def test_a_partition_alone_runs_as_before(monkeypatch, capfd, error, what):
    """Outside ``run_beside`` nothing is relayed: the child keeps the job's own
    output and gets no extra option, and its pipes are never looked at."""
    calls = []

    class Alone:
        """A child without a ``stdout``, whose wait ends in ERROR."""

        args = returncode = None

        def wait(self, timeout=None):
            """Raise at once."""
            raise error

        def stopped(self):
            """Nothing to end."""

    def start_child(command, **options):
        """Record how the child is started."""
        calls.append((command, options))
        return Alone()

    monkeypatch.setattr(quality_browser, "start_child", start_child)
    with pytest.raises((quality_browser.BudgetExhausted, KeyboardInterrupt)):
        quality_browser.run_engine(Path.cwd(), "firefox", 4, 4, 900)
    ((command, options),) = calls
    assert set(options) == {"cwd", "env", "start_new_session"}
    assert command[-1] == "-q"
    assert not any(part.startswith("--basetemp") for part in command)
    assert f"CI_BROWSER_KILL_REPORT firefox 4/4: {what}" in capfd.readouterr().out


def test_unexpected_errors_are_each_named_and_fail_the_job(monkeypatch, capfd):
    """The log names every partition, though only the first error is raised."""

    def run_engine(root, engine, index, count, timeout, cancel):
        """Every partition meets a fault of the runner's own code."""
        raise KeyError(f"fault {index}")

    monkeypatch.setattr(quality_browser, "run_engine", run_engine)
    with pytest.raises(KeyError, match="fault 1"):
        quality_browser.run_job(Path.cwd(), RUNS)
    out = capfd.readouterr().out
    for index in (1, 2, 3):
        assert (
            f"CI_BROWSER_FAILED chromium {index}/3: KeyError('fault {index}')\n" in out
        )


def test_an_unexpected_error_still_fails_the_job(monkeypatch):
    """An error run_job does not expect is raised once the others have finished."""
    finished = []

    def run_engine(root, engine, index, count, timeout, cancel):
        """The first partition meets a fault of the runner's own code."""
        if index == 1:
            raise KeyError("fault")
        finished.append(index)

    monkeypatch.setattr(quality_browser, "run_engine", run_engine)
    with pytest.raises(KeyError, match="fault"):
        quality_browser.run_job(Path.cwd(), RUNS)
    assert sorted(finished) == [2, 3]


def test_the_lowest_memory_is_logged(monkeypatch, capfd):
    """The log gives the least memory seen, not the last."""
    readings = iter([(9.0, 15.6), (3.25, 15.6)])
    release = threading.Event()

    def machine_memory():
        """Fall once, then rise again and let the partitions end."""
        reading = next(readings, None)
        if reading is None:
            release.set()
        return reading or (8.0, 15.6)

    monkeypatch.setattr(quality_browser, "machine_memory", machine_memory)
    monkeypatch.setattr(quality_browser, "MEMORY_POLL_SECONDS", 0.01)
    monkeypatch.setattr(
        quality_browser, "run_engine", lambda *a, **k: release.wait(LIMIT)
    )
    assert quality_browser.run_job(Path.cwd(), RUNS) == []
    assert "CI_BROWSER_MEMORY lowest available 3.2 GB of 15.6 GB\n" in (
        capfd.readouterr().out
    )


def test_a_failure_recorded_before_a_kill_is_no_clean_kill(monkeypatch, capfd):
    """Side by side too, a kill after a failed test is reported as a failure."""

    class Failed(Hung):
        """A hung child that had already failed a test."""

        def __init__(self, command, stopped):
            """Also write the failure sidecar."""
            super().__init__(command, stopped)
            options = dict(a.split("=", 1) for a in command if "=" in a)
            failures_path(Path(options["--ci-browser-evidence"])).write_text(
                "t.py::a\n"
            )

    monkeypatch.setattr(
        quality_browser, "start_child", lambda command, **options: Failed(command, [])
    )
    monkeypatch.setattr(quality_browser, "JOB_SECONDS", 0.5)
    assert sorted(quality_browser.run_job(Path.cwd(), RUNS)) == [
        "chromium 1/3",
        "chromium 2/3",
        "chromium 3/3",
    ]
    out = capfd.readouterr().out
    assert out.count("1 test phase(s) had already failed: t.py::a") == 3
    assert "CI_BROWSER_BUDGET_KILLED" not in out
