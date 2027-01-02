"""One step's thread (jobs spec, Supervision; #2214 task 5), with a made-up
``run_job``, clock and ``/proc``. Nothing here starts or signals a process, and
no test may use the database: the thread never does.
"""

import ast
import dataclasses
import inspect
import logging
import os
import re
import threading
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from parishkit import pk_cron_runner
from parishkit.pk_cron_runner import JobResult, StopRecord
from parishkit.sync import gunicorn_conf, logbook, runtime, worker
from parishkit.sync.jobs import loop, supervise
from parishkit.sync.jobs.models import Run, State
from parishkit.sync.jobs.protocol import (
    Change,
    Counts,
    Heartbeat,
    Log,
    Progress,
    Result,
    encode,
)
from parishkit.sync.jobs.supervise import Order, StepThread

ROOT = Path(__file__).resolve().parents[2]
PID = 4242
# The real one, which ``nothing_real`` replaces.
UNREAD = supervise.unread
DONE = Result("succeeded", "All done.", "")
BROKEN = Result("failed", "", "The list is gone.", "jobs/x.py:3 in run")
READING = Progress("Reading", 3, 9, "pages", "")
PATHS = runtime.Bootstrap(
    **{key: Path("/nowhere") / key for key in runtime.PATH_KEYS},
    keyring_host_dir="",
    allowed_hosts=(),
    trusted_proxies=(),
    bind="",
)


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch):
    """No test here may reach a signal, a start or the end of this process
    (PS-R-017)."""

    def refuse(*args, **options):
        """Fail the test."""
        raise AssertionError(f"a test reached the real thing: {args}")

    for name in ("kill", "killpg", "_exit"):
        monkeypatch.setattr(os, name, refuse)
    monkeypatch.setattr(pk_cron_runner, "start_child", refuse)
    # A stuck step's own process runs on, unless a test says otherwise.
    monkeypatch.setattr(supervise, "unread", lambda pid: (True, None))


class Stage:
    """A step's thread and all that it deals with, made up.

    ``looks`` are what happens before each time the runner asks ``watch``;
    once it gets a stop, those left are what happens in the grace. ``result``
    overrides what the runner then returns.
    """

    def __init__(self, proc, *looks, error=None, stop=None, preview=False, **result):
        self.looks, self.error, self.stop, self.result = looks, error, stop, result
        # Far above every limit, as a server's clock is.
        self.now, self.up = 1_000_000.0, True
        self.stops, self.records, self.given_up, self.options = [], [], [], {}
        self.ended = threading.Event()
        self.thread = StepThread(
            Order(7, 3, "lists", "sync", preview, 600, 120, PATHS),
            alive=lambda: self.up,
            ended=self.ended,
            runner=self.run_job,
            clock=lambda: self.now,
            proc=proc,
            give_up=self.given_up.append,
        )

    def run_job(self, job, **options):
        """Calls back in the real one's order, and takes only its arguments."""
        inspect.signature(pk_cron_runner.run_job).bind(job, **options)
        self.job, self.options = job, options
        if self.result.get("started") is False:
            return JobResult(job.name, 1, "", "No such file", started=False)
        # The step's own copy of its end, as a child has one.
        self.into = os.dup(options["pass_fds"][0])
        try:
            options["on_start"](PID)
            # Its copy is closed: only the step can write.
            with pytest.raises(OSError):
                os.fstat(options["pass_fds"][0])
            stopped = None
            for look in self.looks:
                look(self)
                asked = options["watch"]()
                if asked is not None:
                    self.stops.append((asked.reason, asked.grace))
                    if stopped is None:
                        stopped = asked.reason
                        self.record(stopped)
            if self.stop is not None:
                self.record(self.stop, 600 if self.stop == "timeout" else 4194304)
            if self.error is not None:
                raise self.error
        finally:
            os.close(self.into)
        known = {
            "returncode": 0,
            "stdout": "",
            "stderr": "",
            "stopped": self.stop or stopped,
        }
        return JobResult(job.name, **known | self.result)

    def record(self, reason, limit=None):
        """What comes before a stop's first signal."""
        self.options["on_stop"](StopRecord(self.job.name, reason, limit, 12.34, PID))

    def send(self, *events):
        """The step sends these."""
        os.write(self.into, b"".join(map(encode, events)))

    def outcome(self):
        """Run it all, and say how it ended."""
        self.thread.run()
        assert self.ended.is_set() and self.given_up == []
        return self.thread.outcome


@pytest.fixture
def stage(tmp_path):
    """Makes a ``Stage``."""
    return lambda *looks, **options: Stage(tmp_path, *looks, **options)


def sends(*events):
    """A look before which the step sends these."""
    return lambda stage: stage.send(*events)


def waits(length):
    """A look this much later."""

    def look(stage):
        """Move the clock."""
        stage.now += length

    return look


def cancels(stage):
    """A person cancels."""
    stage.thread.cancel()


def drains(stage):
    """An update has waited for long enough."""
    stage.thread.drain(timedelta(minutes=10))


def shuts_down(stage):
    """gunicorn tells its worker to stop."""
    stage.up = False


def at_once(*looks):
    """Several things before the same look."""

    def look(stage):
        """Do them all."""
        for each in looks:
            each(stage)

    return look


def quiet(stage):
    """Nothing happens."""


# ---- A step that ends by itself ----------------------------------------------


def test_a_step_that_succeeds(stage, caplog):
    """What it was started with, and what it reported."""
    caplog.set_level(logging.INFO)
    counts = Counts(1, 2, 3, 4, 5)
    play = stage(sends(READING, Log(30, "Slow", {"n": 1})), sends(counts, DONE))
    outcome = play.outcome()
    assert outcome.state == State.SUCCEEDED and not outcome.stuck
    assert outcome.started and outcome.reason == "" and outcome.summary == "All done."
    assert (outcome.live.progress, outcome.live.counts) == (READING, counts)
    assert play.stops == []
    (slow,) = [r for r in caplog.records if r.getMessage() == "Slow"]
    assert slow.levelno == logging.WARNING and slow.fields == {"n": 1}
    into = play.options["pass_fds"][0]
    assert play.job.command == worker.command(7, PATHS, parent=os.getpid(), pipe=into)
    assert play.job.timeout == 600 and play.job.env == {}
    options = play.options
    assert options["base_env"] == worker.environment()
    assert (options["stop_grace"], options["reap_limit"]) == (30, 5)
    assert options["output_limit"] == 4 * 1024 * 1024 and options["stop_leftovers"]


def test_its_log_is_tagged(stage, monkeypatch):
    """With its run and step, and as a job's."""
    rows = []
    monkeypatch.setattr(
        logbook.handler.writer, "writer", lambda: type("W", (), {"put": rows.append})
    )
    stage(sends(Log(20, "Hello", {}), DONE)).outcome()
    (row,) = [row for row in rows if "Hello" in row]
    assert row[3:8] == ("lists", "sync", "3", "7", "job")


def test_its_last_words_are_read(stage):
    """Also what it sent after the last look, even with the pipe full."""

    def fill(stage):
        """As much as a pipe takes, then no look follows."""
        stage.send(Log(20, "x" * 8000, {}), Log(20, "y" * 8000, {}))

    play = stage(quiet)
    run_job = play.thread._runner

    def and_more(job, **options):
        """The runner, after which more is in the pipe."""
        held = os.dup(options["pass_fds"][0])
        result = run_job(job, **options)
        play.into = held
        fill(play)
        play.send(DONE)
        os.close(held)
        return result

    play.thread._runner = and_more
    assert play.outcome().state == State.SUCCEEDED


@pytest.mark.parametrize(
    ("said", "result", "reason"),
    [
        (BROKEN, {"returncode": 1}, "The list is gone."),
        (
            DONE,
            {"returncode": 1},
            "It reported success, but then ended without a proper result.",
        ),
        (BROKEN, {}, "The list is gone. It then ended without a proper result."),
        (None, {}, "It ended without a proper result."),
        (
            None,
            {"returncode": -9},
            "It was stopped by the server, perhaps because memory ran out.",
        ),
        (None, {"returncode": -11}, "It broke off suddenly."),
        (DONE, {"output_exceeded": True}, "It wrote too much text, so Sync stopped"),
        (None, {"stop": "output"}, "It wrote too much text, so Sync stopped it."),
        (None, {"started": False}, "Sync could not start it on the server."),
    ],
)
def test_ways_to_fail(stage, said, result, reason):
    """Success takes both a result and the exit status 0. The reasons are for
    office staff: what only an engineer can use is in the log."""
    outcome = stage(sends(*[said] if said else []), **result).outcome()
    assert outcome.state == State.FAILED and not outcome.stuck
    assert outcome.reason.startswith(reason)
    assert outcome.started == result.get("started", True)
    if said is BROKEN:
        assert outcome.where == BROKEN.where
    # All but one that the job reports itself, or that never ran.
    own_word = said is BROKEN and result == {"returncode": 1}
    assert outcome.crashed is (outcome.started and not own_word)


@pytest.mark.parametrize(
    ("result", "line"),
    [
        ({}, "Its process ended with status 0."),
        ({"returncode": -9}, "Its process was ended by SIGKILL."),
        ({"returncode": -99}, "Its process was ended by signal 99."),
        ({"stop": "output"}, "It printed more than 4 MiB."),
        ({"started": False}, "It could not be started: No such file"),
    ],
)
def test_the_log_has_the_technical_line(stage, caplog, result, line):
    """Of each end that the administrator reads in plain words."""
    outcome = stage(sends(), **result).outcome()
    assert line in caplog.messages and line not in outcome.reason


@pytest.mark.parametrize(
    ("number", "words"),
    [
        (1, "1 second"),
        (90, "90 seconds"),
        (60, "1 minute"),
        (timedelta(minutes=45).total_seconds(), "45 minutes"),
        (3600, "1 hour"),
        (7200, "2 hours"),
        (5400, "90 minutes"),
    ],
)
def test_a_limit_in_words(number, words):
    """In the largest unit that it is a whole number of."""
    assert supervise.lasting(number) == words


def test_an_error_that_the_job_did_not_foresee_is_a_crash(stage):
    """It ends as one that the job reports does, and only its result tells."""
    said = dataclasses.replace(BROKEN, crashed=True)
    outcome = stage(sends(said), returncode=1).outcome()
    assert outcome.crashed and outcome.reason == BROKEN.reason
    assert not stage(sends(DONE)).outcome().crashed


def test_changes_are_a_previews_alone(stage):
    """They name people."""
    change = Change("Add", "Yan", "")
    play = stage(sends(change, DONE), preview=True)
    assert play.outcome().changes == (change,)
    assert stage(sends(change, DONE)).outcome().changes == ()


def test_a_last_line_that_was_cut_is_reported(stage, caplog):
    """With the other lines that can't be read."""

    def half(stage):
        """Half an event."""
        os.write(stage.into, b'{"event":')

    stage(half).outcome()
    assert "Skipped a line from the job: it was cut short." in caplog.text


def test_it_is_measured_once_a_second(stage, monkeypatch):
    """Not at each look."""
    asked = []
    monkeypatch.setattr(
        supervise, "measure", lambda process: asked.append(1) or (1, 1, 1.0)
    )
    stage(*[waits(0.25)] * 9).outcome()
    assert len(asked) == 3


def test_memory_and_processor(stage, tmp_path):
    """The peak is the kernel's own, and stays when the process is gone. The
    time in the kernel counts too, and never goes back."""
    process = tmp_path / str(PID)
    process.mkdir()
    tick = os.sysconf("SC_CLK_TCK")
    seen = []

    def uses(rss, most, ticks):
        """A look with these values there."""

        def look(stage):
            """Write them, a second later."""
            seen.append(stage.thread.live)
            stage.now += 1
            (process / "status").write_text(f"VmHWM:\t{most} kB\nVmRSS:\t{rss} kB\n")
            zeros = "0 " * 10
            half = ticks // 2
            (process / "stat").write_text(f"{PID} (a) b) S {zeros}{half} {half} 0")

        return look

    def ends(stage):
        """It has no memory any more."""
        seen.append(stage.thread.live)
        stage.now += 1
        (process / "status").write_text("State:\tZ\n")
        (process / "stat").unlink()
        stage.send(DONE)

    looks = uses(10, 50, 0), uses(20, 40, tick // 2), uses(20, 40, 0), ends
    last = stage(*looks).outcome().live
    assert (seen[1].memory, seen[1].cpu) == (10 * 1024, None)
    assert (seen[2].memory, seen[2].cpu) == (20 * 1024, 0.5)
    assert seen[3].cpu == 0
    assert (last.memory, last.peak) == (None, 50 * 1024)


def test_what_it_printed_is_logged(stage, caplog):
    """The end of each stream that isn't empty, and the runner's problems."""
    caplog.set_level(logging.INFO)
    text = "a" * 9000 + "the end"
    stage(sends(DONE), stdout=text, stderr=" \n", problems=("It left 7.",)).outcome()
    (left,) = [r for r in caplog.records if r.getMessage() == "It left 7."]
    assert left.levelno == logging.WARNING
    (said,) = [r.getMessage() for r in caplog.records if "standard" in r.getMessage()]
    assert said == f"Its standard output (only its end):\n{text[-8000:]}"


# ---- A step that is stopped --------------------------------------------------


@pytest.mark.parametrize(
    ("look", "state", "grace", "reason", "limit"),
    [
        (cancels, State.CANCELLED, 30, "It was cancelled.", "none"),
        (
            waits(120),
            State.STALLED,
            30,
            "It showed no progress for 2 minutes.",
            "120 seconds",
        ),
        (
            drains,
            State.INTERRUPTED,
            30,
            "An update waited 10 minutes for it, then stopped it.",
            "600 seconds",
        ),
        (shuts_down, State.INTERRUPTED, 5, "Sync was stopped.", "none"),
        # Of several, the first here counts, with the shortest grace.
        (at_once(shuts_down, cancels), State.CANCELLED, 5, "It was", "none"),
        (at_once(drains, waits(120)), State.STALLED, 30, "It showed", "120 seconds"),
        (at_once(shuts_down, drains), State.INTERRUPTED, 5, "An update", "600 sec"),
    ],
)
def test_reasons_to_stop(stage, caplog, look, state, grace, reason, limit):
    """Each has its state, its grace and a record before the first signal."""
    play = stage(look, returncode=-15)
    outcome = play.outcome()
    assert outcome.state == state and outcome.reason.startswith(reason)
    assert play.stops == [(state, grace)] and not outcome.stuck
    assert outcome.crashed is (state == State.STALLED)
    (record,) = [r for r in caplog.records if "Stopping step" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert "step 7 (lists sync) of run 3" in record.getMessage()
    assert f"Limit: {limit}" in record.getMessage()
    assert "It ran for 12.3 s" in record.getMessage()
    assert record.fields["stopped"] == state


def test_the_total_timeout(stage, caplog):
    """``run_job``'s own limit. It hides the step's exit status, so success in
    the same instant isn't seen."""
    outcome = stage(sends(DONE), stop="timeout", returncode=4).outcome()
    assert outcome.state == State.TIMED_OUT and outcome.crashed
    assert outcome.reason == "It ran longer than its limit, 10 minutes."
    assert "it ran too long. Limit: 600 seconds." in caplog.text


@pytest.mark.parametrize(
    "sign", [READING, Counts(1, 0, 0, 0, 0), Heartbeat(), Change("Add", "Yan", "")]
)
def test_signs_of_life(stage, sign):
    """Each puts the stall timeout off, and a log message doesn't."""
    late = at_once(waits(119), sends(sign))
    play = stage(late, late, late, sends(DONE))
    assert play.outcome().state == State.SUCCEEDED and play.stops == []
    talk = at_once(waits(60), sends(Log(20, "Trying again", {})))
    assert stage(talk, talk, returncode=-15).outcome().state == State.STALLED


def test_a_late_look_blames_nobody(stage):
    """What came while this thread was held up is read before it judges."""
    play = stage(at_once(waits(500), sends(Heartbeat())), sends(DONE))
    assert play.outcome().state == State.SUCCEEDED and play.stops == []


def test_changes_past_the_limit_are_signs_too(stage):
    """A long Preview isn't stalled because its list is full."""
    play = stage(
        sends(Change("Add", "Yan", "")),
        at_once(waits(119), sends(Change("Add", "Zoe", ""))),
        at_once(waits(119), sends(DONE)),
        preview=True,
    )
    play.thread._reader._left[Change] = 1
    outcome = play.outcome()
    assert outcome.state == State.SUCCEEDED and play.stops == []
    assert (len(outcome.changes), outcome.changes_dropped) == (1, 1)


def test_what_is_lost_comes_first_and_is_not_cut(stage):
    """Whatever the order that the job names it in."""
    adds = [Change("Add", name, "") for name in ("Ann", "Bea", "Cas")]
    losses = [Change("Remove", name, "", True) for name in ("Yan", "Zoe")]
    play = stage(sends(*adds), sends(*losses), sends(DONE), preview=True)
    play.thread._reader._left[Change] = 3
    outcome = play.outcome()
    assert outcome.changes == (*losses, adds[0]) and outcome.changes_dropped == 2


def test_a_step_that_hangs_after_its_result(stage):
    """It isn't over until its process is."""
    outcome = stage(sends(DONE), waits(120), returncode=-9).outcome()
    assert outcome.state == State.STALLED
    assert outcome.reason.endswith("minutes, after it had reported its end.")


def test_a_shutdown_in_a_cancels_grace(stage):
    """It shortens the grace, and the first reason stands."""
    play = stage(cancels, quiet, shuts_down, returncode=-15)
    assert play.outcome().state == State.CANCELLED
    assert play.stops == [("cancelled", 30)] * 2 + [("cancelled", 5)]


def test_a_cancel_in_a_drains_grace(stage):
    """A person's wish goes before an update's only at the same look."""
    outcome = stage(drains, cancels, returncode=-15).outcome()
    assert outcome.state == State.INTERRUPTED
    assert outcome.reason.startswith("An update waited")


@pytest.mark.parametrize("look", [cancels, shuts_down, drains])
@pytest.mark.parametrize(
    ("said", "status", "state"),
    [(DONE, 0, State.SUCCEEDED), (BROKEN, 1, State.FAILED)],
)
def test_a_stop_as_the_step_ends(stage, look, said, status, state):
    """It had ended by itself: what it said and its exit status agree."""
    outcome = stage(at_once(sends(said), look), returncode=status).outcome()
    assert outcome.state == state and outcome.reason == said.reason


def test_a_stop_after_too_much_output(stage):
    """A step that printed more than it may is no success, and the stop that
    came first names its state."""
    play = stage(at_once(sends(DONE), cancels), output_exceeded=True)
    assert play.outcome().state == State.CANCELLED


@pytest.mark.parametrize(("status", "state"), [(0, State.SUCCEEDED), (3, State.FAILED)])
def test_a_stop_while_leftovers_are_cleaned_up(stage, status, state):
    """The step has ended already. ``run_job`` says that it stopped nothing but
    what was left, whatever is asked meanwhile."""
    play = stage(sends(DONE), cancels)
    run_job = play.thread._runner

    def leftovers(job, **options):
        """A runner that only stops what was left."""
        result = run_job(job, **options)
        return JobResult(result.name, status, "", "", stopped=None)

    play.thread._runner = leftovers
    outcome = play.outcome()
    assert outcome.state == state and "problem of its own" not in outcome.reason


@pytest.mark.parametrize(
    ("look", "state"),
    [(cancels, State.CANCELLED), (shuts_down, State.INTERRUPTED)],
)
def test_a_stop_before_the_start(stage, look, state):
    """Nothing is started then."""
    play = stage()
    look(play)
    outcome = play.outcome()
    assert outcome.state == state and not outcome.started
    assert play.options == {}


# ---- Stuck steps and our own failures ----------------------------------------


def test_a_stuck_step(stage, monkeypatch):
    """With why it was being stopped, or that it had succeeded."""
    outcome = stage(cancels, finished=False, returncode=-9).outcome()
    assert outcome.stuck and outcome.state == State.CANCELLED
    assert outcome.reason == (
        "It was cancelled. Something it started could not be stopped."
    )
    monkeypatch.setattr(supervise, "unread", lambda pid: (True, 0))
    outcome = stage(sends(DONE), finished=False).outcome()
    assert outcome.stuck and outcome.state == State.SUCCEEDED
    monkeypatch.setattr(supervise, "unread", lambda pid: (False, None))
    outcome = stage(sends(DONE), finished=False, returncode=1).outcome()
    assert outcome.stuck and outcome.state == State.FAILED
    assert outcome.reason == f"Nobody can tell how it ended. {supervise.TAKEN}"
    assert outcome.crashed


@pytest.mark.parametrize(
    ("look", "state"), [(cancels, State.CANCELLED), (waits(120), State.STALLED)]
)
def test_a_step_that_hangs_after_it_failed(stage, monkeypatch, look, state):
    """``run_job`` gives 1 for the status of a process that still runs, which
    is no word of the worker's that its job failed. A real 1 is."""
    play = stage(sends(BROKEN), look, finished=False, returncode=1)
    outcome = play.outcome()
    assert outcome.stuck and outcome.state == state
    monkeypatch.setattr(supervise, "unread", lambda pid: (True, 1))
    play = stage(sends(BROKEN), look, finished=False, returncode=1)
    outcome = play.outcome()
    assert outcome.stuck and outcome.state == State.FAILED
    assert outcome.reason.startswith("The list is gone.")


def test_reading_a_status_takes_nothing(monkeypatch):
    """What the kernel says of a child, in ``JobResult``'s numbers."""
    asked = []

    def says(answer):
        """A kernel with this answer."""

        def waitid(kind, pid, options):
            """Note the options."""
            asked.append((kind, pid, options))
            if answer is None:
                return None
            if isinstance(answer, type):
                raise answer
            return SimpleNamespace(si_code=answer[0], si_status=answer[1])

        return waitid

    for answer, told in (
        (None, (True, None)),
        ((os.CLD_EXITED, 1), (True, 1)),
        ((os.CLD_KILLED, 9), (True, -9)),
        ((os.CLD_DUMPED, 11), (True, -11)),
        (ChildProcessError, (False, None)),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(os, "waitid", says(answer), raising=False)
            assert UNREAD(PID) == told
    look_only = os.WEXITED | os.WNOHANG | os.WNOWAIT
    assert asked == [(os.P_PID, PID, look_only)] * 5
    assert UNREAD(None) == (True, None)


@pytest.mark.parametrize("finished", [True, False])
def test_an_error_after_the_step_has_ended(stage, monkeypatch, finished):
    """The runner's word stands: a job whose processes still run stays
    locked."""
    play = stage(sends(DONE), finished=finished)
    monkeypatch.setattr(play.thread, "_log", lambda result: 1 / 0)
    outcome = play.outcome()
    assert outcome.state == State.FAILED and outcome.stuck is not finished


@pytest.mark.parametrize("finished", [True, False])
def test_an_error_of_our_own(stage, caplog, finished):
    """The runner has stopped the step by then. Its text stays out."""
    error = OSError("secret words")
    error.job_finished = finished
    outcome = stage(sends(READING), error=error).outcome()
    assert outcome.state == State.FAILED and outcome.stuck is not finished
    left = "" if finished else f" {supervise.LEFT_BEHIND}"
    assert outcome.reason == f"Sync had a problem of its own, not in the job.{left}"
    assert "jobs/supervise.py:" in outcome.where
    assert outcome.live.progress == READING
    assert "secret words" not in caplog.text and "OSError at [" in caplog.text


def test_no_query_passes(stage):
    """This file has no database: a query fails, in the step's thread too."""
    play = stage(quiet)
    play.thread._alive = lambda: Run.objects.exists() or True
    play.thread.start()
    play.thread.thread.join(10)
    assert play.thread.thread.daemon and play.thread.thread.name == "sync-step-7"
    assert play.thread.outcome.reason.startswith("Sync had a problem of its own")


def test_an_outcome_that_cant_be_shared(stage, monkeypatch):
    """Then the web worker ends."""
    play = stage(sends(DONE))
    monkeypatch.setattr(play.thread, "_end", lambda *args, **options: 1 / 0)
    play.thread.run()
    assert not play.ended.is_set() and play.thread.outcome is None
    (why,) = play.given_up
    assert why.startswith("step 7 can't be recorded: ZeroDivisionError at [")


def test_an_outcome_that_cant_even_be_described(stage, monkeypatch):
    """As without memory. The web worker ends all the same."""

    def no_memory(error):
        """Python has none left."""
        raise MemoryError

    play = stage(sends(DONE))
    monkeypatch.setattr(play.thread, "_end", lambda *args, **options: 1 / 0)
    monkeypatch.setattr(supervise, "describe", no_memory)
    play.thread.run()
    assert not play.ended.is_set()
    assert play.given_up == ["a step can't be recorded"]


def test_every_pipe_is_closed(stage, tmp_path):
    """Whatever happens, and each end once: its number could be another's."""
    closed = []
    real = os.close
    for options in ({}, {"started": False}, {"error": OSError()}):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(supervise.os, "close", lambda n: closed.append(n) or real(n))
            play = stage(quiet, **options)
            play.outcome()
        pipe = play.thread._pipe
        assert pipe._open == set()
        assert closed.count(pipe.into) <= 2 and pipe._out in closed
        closed.clear()


# ---- Ending the worker -------------------------------------------------------


@pytest.fixture
def rows(monkeypatch):
    """The rows that are queued for the log table."""
    found = []
    monkeypatch.setattr(
        logbook.handler.writer, "writer", lambda: SimpleNamespace(put=found.append)
    )
    return found


def test_ending_the_worker(monkeypatch, capsys, rows):
    """It says why, writes the log, then leaves."""
    done = []
    monkeypatch.setattr(logbook, "flush", lambda limit: done.append(limit))
    monkeypatch.setattr(os, "_exit", done.append)
    supervise.end_worker("step 7")
    assert done == [2, 1]
    assert capsys.readouterr().err == "parishkit-sync: ending: step 7\n"
    (row,) = rows
    assert row[1] == logging.CRITICAL and "Sync's web worker ends: step 7" in row


@pytest.mark.parametrize("blocked", ["print", "flush"])
def test_ending_the_worker_never_hangs(monkeypatch, rows, blocked):
    """One limit for both the words and the log. A standard error that blocks
    doesn't cost the log its record."""
    monkeypatch.setattr(supervise, "LAST_WORDS", 0.2)
    release, left = threading.Event(), []
    monkeypatch.setattr(os, "_exit", left.append)
    block = lambda *args, **options: release.wait(20)  # noqa: E731
    monkeypatch.setattr(logbook, "flush", lambda limit: None)
    if blocked == "print":
        monkeypatch.setattr(supervise, "print", block, raising=False)
    else:
        monkeypatch.setattr(logbook, "flush", block)
    began = time.monotonic()
    supervise.end_worker("x")
    assert left == [1] and time.monotonic() - began < 5
    assert len(rows) == 1
    release.set()


def test_ending_the_worker_without_a_thread(monkeypatch):
    """When none can be made, it leaves all the same."""

    def refuse(self):
        """As Python does at the limit."""
        raise RuntimeError("can't start new thread")

    left = []
    monkeypatch.setattr(threading.Thread, "start", refuse)
    monkeypatch.setattr(os, "_exit", left.append)
    supervise.end_worker("x")
    assert left == [1]


# ---- Limits and the source ---------------------------------------------------


def test_a_shutdown_fits_in_the_limits_around_it():
    """Each limit ends before the one around it, from the files that set them
    (PS-R-013): a stop that is seen at the next look, its grace, and the end
    after KILL; the last records, and a wait for the database's lock that began
    just before; gunicorn's; Podman's; systemd's."""
    polls = 4 * pk_cron_runner._POLL_SECONDS
    stop = (
        pk_cron_runner.WATCH_SECONDS
        + supervise.SHUTDOWN_GRACE
        + supervise.REAP_LIMIT
        + polls
    )
    unit = (ROOT / "deploy/sync/host/parishkit-sync.container").read_text()
    (podman,) = re.findall(r"^PodmanArgs=--stop-timeout=(\d+)$", unit, re.M)
    (systemd,) = re.findall(r"^TimeoutStopSec=(\d+)$", unit, re.M)
    graceful = gunicorn_conf.graceful_timeout
    assert stop + loop.LOCK_WAIT < loop.STOP_LIMIT
    # It sees the stop this much later at most.
    assert graceful > loop.STOP_LIMIT + loop.LOCK_WAIT + loop.POLL
    assert graceful < int(podman) < int(systemd)
    assert worker.LOCK_WAIT < supervise.SHUTDOWN_GRACE


def test_it_sends_no_signal_itself():
    """Only ``run_job`` does, and only ``end_worker`` can end the process."""
    tree = ast.parse(Path(supervise.__file__).read_text(encoding="utf-8"))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & {"kill", "killpg", "Popen", "subprocess", "start_child", "fork"}
    assert not names & {"send_signal", "terminate", "setitimer", "wait", "waitpid"}
    for name, count in (("_exit", 1), ("waitid", 1)):
        found = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == name
        ]
        assert len(found) == count, name
