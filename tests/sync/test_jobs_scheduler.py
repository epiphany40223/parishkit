"""The scheduler's loop (jobs spec, Supervision; #2214 tasks 6.2 and 6.3), with
made-up step threads and a made-up clock. Nothing here starts or signals a
process."""

import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import timedelta

import pytest
from django.db import (
    DatabaseError,
    DataError,
    IntegrityError,
    InternalError,
    OperationalError,
    ProgrammingError,
    connection,
    connections,
)
from django.db.models import QuerySet

from parishkit import pk_cron_runner
from parishkit.pk_cron_runner import JobResult
from parishkit.sync import audit, maintenance, notify, runtime
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import catalog, datasets, limits, loop, queue, supervise
from parishkit.sync.jobs.models import (
    JobClock,
    JobCrashes,
    Kind,
    PreviewDocument,
    Run,
    SharedCrash,
    State,
    Step,
)
from parishkit.sync.jobs.protocol import Counts, Progress
from parishkit.sync.jobs.supervise import Live, Outcome, StepThread

from .planned_jobs import (
    CALENDARS,
    CONTACTS,
    DOWNLOAD,
    GROUPS,
    NOW,
    ROSTERS,
    planted,
    setting,
    turn_on,
)
from .test_logs import file_wrapper

PAT = "pat@example.org"
HOUR = timedelta(hours=1)
LOCKED = OperationalError("database is locked")
PATHS = runtime.Bootstrap(
    **{key: f"/nowhere/{key}" for key in runtime.PATH_KEYS},
    keyring_host_dir="",
    allowed_hosts=(),
    trusted_proxies=(),
    bind="",
)
pytestmark = pytest.mark.usefixtures("planned")


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch, tmp_path):
    """No test here may reach a signal, a start or the end of this process
    (PS-R-010, PS-R-017), or the real directory of datasets."""

    def refuse(*args, **options):
        """Fail the test."""
        raise AssertionError(f"a test reached the real thing: {args}")

    for name in ("kill", "killpg", "_exit"):
        monkeypatch.setattr(os, name, refuse)
    monkeypatch.setattr(pk_cron_runner, "start_child", refuse)
    monkeypatch.setattr(datasets, "ROOT", tmp_path / "datasets")


@pytest.fixture
def sent(monkeypatch):
    """The notifications, as (subject, body)."""
    found = []
    monkeypatch.setattr(
        notify, "send", lambda level, subject, body="": found.append((subject, body))
    )
    return found


class Thread:
    """A step's thread that does what a test says."""

    def __init__(self, stage, order, alive, ended):
        self.stage, self.order, self.alive, self._ended = stage, order, alive, ended
        self.live, self.outcome, self.begun = Live(), None, False
        self.cancelled, self.drained = False, None

    def start(self):
        """Note it, or fail as asked."""
        if self.stage.no_thread:
            raise RuntimeError("can't start new thread")
        # Its row is there first.
        assert Step.objects.get(pk=self.order.step).state == "running"
        self.begun = True

    def cancel(self):
        """A person wants it stopped."""
        self.cancelled = True

    def drain(self, limit):
        """An update wants it stopped."""
        self.drained = limit

    def end(self, state=State.SUCCEEDED, **values):
        """The step ends so."""
        self.outcome = Outcome(state, **{"live": self.live} | values)
        self._ended.set()


class Stage:
    """A loop, and what it deals with."""

    def __init__(self, limit=1, after_a_crash=False, rebooted=False):
        self.settled = []  # whether anything ran by then
        self.up, self.seconds, self.start = True, 1_000_000.0, NOW
        self.threads, self.given_up, self.no_thread = [], [], False
        self.limit = limit
        self.loop = loop.Loop(
            PATHS,
            alive=lambda: self.up,
            limit=lambda: self.limit,
            after_a_crash=after_a_crash,
            rebooted=rebooted,
            settled=lambda: self.settled.append(bool(self.threads)),
            step_thread=self.thread,
            clock=lambda: self.seconds,
            now=self.now,
            give_up=self.given_up.append,
        )

    def thread(self, order, *, alive, ended):
        """Make a step's thread."""
        self.threads.append(Thread(self, order, alive, ended))
        return self.threads[-1]

    def now(self):
        """The time of day, which goes with the clock."""
        return self.start + timedelta(seconds=self.seconds - 1_000_000)

    def look(self, later=0.0):
        """Let time pass, and look."""
        self.seconds += later
        return self.loop.look()

    def look_for(self, seconds):
        """Look as the thread does, every ``POLL``, with nobody waking it."""
        for _ in range(int(seconds / loop.POLL)):
            self.look(loop.POLL)

    def jobs(self):
        """The jobs started so far."""
        return [(each.order.module, each.order.job) for each in self.threads]


@pytest.fixture
def stage():
    """Makes a ``Stage``."""
    return Stage


def failing(monkeypatch, place, name, *, times=10**6, error=LOCKED):
    """Let a function fail, ``times`` times. Returns the calls made."""
    real, calls = getattr(place, name), []

    def fails(*args, **options):
        """Fail, or do it."""
        calls.append(args)
        if len(calls) <= times:
            raise error
        return real(*args, **options)

    monkeypatch.setattr(place, name, fails)
    return calls


def waited():
    """How long this connection waits for the database's lock, in ms."""
    with connection.cursor() as cursor:
        return cursor.execute("PRAGMA busy_timeout").fetchone()[0]


def state(step):
    """A step's state in the database."""
    return Step.objects.get(pk=step).state


# ---- A run from its time to its end ------------------------------------------


def test_a_due_run_is_started_step_by_step_and_recorded(stage, sent, monkeypatch):
    """With each job's own limits; the next step starts in the pass that
    records the end before it, so between them the count is never 0."""
    turn_on(DOWNLOAD, GROUPS)
    setting(GROUPS, timeout=900, stall_timeout=60)
    play = stage()
    assert play.look() and play.threads == []
    play.start = NOW + HOUR
    assert play.look(loop.EVERY)
    (download,) = play.threads
    assert download.begun and play.loop.steps() == (1, 0)
    assert play.jobs() == [DOWNLOAD]
    download.live = Live(peak=7, counts=Counts(1, 0, 0, 0, 0))
    play.seconds += 1
    ended = play.now()
    download.end(summary="12 families")
    between = []
    monkeypatch.setattr(datasets, "sweep", lambda: between.append(play.loop.steps()))
    assert play.look()
    assert between == [(1, 0)]
    assert play.jobs() == [DOWNLOAD, GROUPS] and play.loop.steps() == (1, 0)
    row = Step.objects.get(pk=download.order.step)
    assert (row.state, row.summary, row.peak_memory) == ("succeeded", "12 families", 7)
    assert (row.ended_at, row.counts["added"]) == (ended, 1)
    groups = play.threads[1]
    order = groups.order
    assert (order.timeout, order.stall_timeout, order.paths) == (900, 60, PATHS)
    assert (order.run, order.preview) == (row.run_id, False)
    groups.end(State.FAILED, reason="The list is gone.", where="jobs/x.py:3")
    play.look()
    assert play.loop.steps() == (0, 0)
    run = Run.objects.get()
    assert (run.outcome, run.ended_at) == ("failed", play.now())
    assert sent == [
        ("Google Groups sync failed", f"Run {run.pk}: The list is gone."),
    ]
    assert play.given_up == []


def test_an_end_is_logged_with_its_step_and_the_place_of_a_crash(stage, caplog):
    """Once, as soon as it is seen."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    play.threads[0].end(State.FAILED, reason="It failed.", where="jobs/x.py:3 in run")
    with caplog.at_level(logging.INFO, logger=loop.__name__):
        play.look(3)
    (line,) = [r for r in caplog.records if r.name == loop.__name__]
    assert line.levelno == logging.WARNING
    assert line.getMessage().endswith(
        "failed after 3.0 s. It failed. [jobs/x.py:3 in run]"
    )


def test_the_schedule_is_kept_with_nobody_waking_the_loop(stage):
    """Looked at every quarter of a second, as the thread does, for two hours
    with a job due every 30 minutes."""
    turn_on(CALENDARS, schedule="every 30m")
    play = stage()
    for turn in range(1, 5):
        play.look_for(1800)
        assert len(play.threads) == turn
        play.threads[-1].end()
    play.look()
    assert set(Run.objects.values_list("outcome", flat=True)) == {"succeeded"}


def test_an_end_that_went_well_is_logged_with_the_jobs_own_words(stage, caplog):
    """At a level that the console leaves out."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    play.threads[0].end(summary="12 calendars")
    with caplog.at_level(logging.INFO, logger=loop.__name__):
        play.look(3)
    (line,) = [r for r in caplog.records if r.name == loop.__name__]
    assert line.levelno == logging.INFO
    assert line.getMessage().endswith("succeeded after 3.0 s. 12 calendars")


def test_progress_is_saved_every_two_seconds_if_it_changed(stage):
    """What a page shows after a restart; the live view reads memory."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    (thread,) = play.threads
    step = Step.objects.filter(pk=thread.order.step)
    for done, later, seen in ((1, 0.25, 1), (2, 1.0, 1), (3, 1.0, 3)):
        thread.live = Live(Progress("Reading", done, 9, "pages", ""))
        play.look(later)
        assert step.get().progress["done"] == seen
    step.update(progress={})
    play.look(2)
    assert step.get().progress == {}


def test_as_many_steps_run_as_the_limit_allows(stage):
    """All started in one pass."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS, CONTACTS)
    for key in (CALENDARS, GROUPS):
        queue.run_now(key, PAT, NOW)
    play = stage(limit=2)
    play.look()
    assert play.jobs() == [CALENDARS, DOWNLOAD] and play.loop.steps() == (2, 0)


def test_the_limit_is_read_in_each_pass(stage):
    """Raised, another step starts. Lowered, what runs goes on, and nothing
    starts until few enough run."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS, CONTACTS)
    for key in (CALENDARS, GROUPS):
        queue.run_now(key, PAT, NOW)
    play = stage()
    play.look()
    assert play.jobs() == [CALENDARS]
    play.limit = 2
    play.look(loop.EVERY)
    assert play.jobs() == [CALENDARS, DOWNLOAD]
    play.limit = 1
    play.look(loop.EVERY)
    assert play.loop.steps() == (2, 0)
    play.threads[1].end()
    play.look(loop.EVERY)
    assert play.jobs() == [CALENDARS, DOWNLOAD] and play.loop.steps() == (1, 0)


def test_the_tick_goes_by_the_limit_too(stage):
    """A job waits behind a Preview and another job. With two at a time the
    Preview has the place that it could have, so its next time isn't skipped."""
    turn_on(DOWNLOAD, GROUPS)
    play = stage(limit=2)
    play.look()
    planted(CONTACTS)
    planted(CALENDARS, kind=Kind.PREVIEW)
    play.look(3600)
    waiting = Run.objects.get(kind=Kind.SCHEDULE)
    play.look(3600)
    assert Run.objects.get(kind=Kind.SCHEDULE) == waiting
    play.limit = 1
    play.look(3600)
    assert Run.objects.filter(kind=Kind.SCHEDULE).count() == 2


def test_somebody_who_asks_need_not_wait_for_the_next_pass(stage):
    """As Run now will, and every end of a step."""
    turn_on(CALENDARS, DOWNLOAD)
    play = stage()
    play.look()
    queue.run_now(CALENDARS, PAT, NOW)
    play.look(0.25)
    assert play.threads == []
    play.loop.wake()
    play.look(0.25)
    assert len(play.threads) == 1
    # Once: the looks after it are no passes again.
    queue.run_now(DOWNLOAD, PAT, NOW)
    play.limit = 2
    play.look(0.25)
    assert len(play.threads) == 1
    play.look(loop.EVERY)
    assert len(play.threads) == 2


def test_a_thread_that_can_not_start_fails_its_step(stage):
    """Nothing runs then, and the job must not stay locked."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.no_thread = True
    play.look()
    play.look(0.25)
    step = Step.objects.get()
    assert (step.state, step.reason) == (
        "failed",
        "Sync could not start it (RuntimeError).",
    )
    assert play.loop.steps() == (0, 0)


def test_it_works_with_the_real_thread_of_a_step(stage):
    """Made with the same arguments, and its end wakes the loop."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()

    def refuses(job, **options):
        """``run_job``, which could not start it."""
        return JobResult(job.name, 1, "", "No such file", started=False)

    play.loop._step_thread = lambda *args, **options: StepThread(
        *args, runner=refuses, **options
    )
    play.look()
    assert play.loop._wake.wait(10)
    play.look()
    assert Step.objects.get().reason == "Sync could not start it on the server."


# ---- What the last container left --------------------------------------------


def test_nothing_starts_before_what_was_left_is_settled(stage, monkeypatch, caplog):
    """With a second slot free and the database locked at first, which is no
    failure of the scheduler's. It is said once."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CALENDARS)
    left = queue.run_now(GROUPS, PAT, NOW)
    step = queue.start_next(NOW, 2)
    waits = queue.run_now(CALENDARS, PAT, NOW)
    calls = failing(monkeypatch, queue, "settle", times=3)
    swept = []
    monkeypatch.setattr(datasets, "sweep", lambda: swept.append(state(step.pk)) or True)
    play = stage(limit=2)
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            assert play.look(loop.AGAIN)
            assert play.threads == [] and swept == []
            assert state(step.pk) == "running"
        play.look(loop.AGAIN)
    assert len(calls) == 4
    assert swept == ["interrupted"]
    assert play.jobs() == [CALENDARS]
    assert play.threads[0].order.run == waits.pk
    left.refresh_from_db()
    assert left.outcome == "interrupted"
    said = [line for line in caplog.messages if "can't be used" in line]
    assert said == [
        "Sync's database can't be used now (database is locked). The scheduler "
        "tries again."
    ]
    # With the whole reason, which the Runs page cuts.
    (line,) = [line for line in caplog.messages if "is interrupted" in line]
    assert line.startswith(f"Step {step.pk} of run {left.pk}, which started at ")
    assert line.endswith(queue.LEFT_RUNNING)


def test_a_sweep_that_fails_holds_every_start(stage, monkeypatch):
    """What an earlier container left is gone before a job reads anything. But
    a directory that can't be deleted holds nothing up."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    with monkeypatch.context() as patch:
        failing(patch, datasets, "sweep")
        play.look()
        assert play.threads == []
    calls = []
    monkeypatch.setattr(datasets, "sweep", lambda: bool(calls.append(1)))
    play.look(loop.AGAIN)
    assert len(play.threads) == 1
    # It is tried again, also in a pass in which nothing ends.
    play.look(loop.EVERY)
    assert len(calls) == 2


def left_behind():
    """Groups and rosters, each due daily, whose run was cut off in the groups'
    step; and a Run now of the calendars that was running too."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CALENDARS, schedule="daily 08:00")
    setting(ROSTERS, schedule="every 1h")
    setting(CALENDARS, schedule="daily 23:00")
    queue.tick(NOW)
    queue.tick(NOW + HOUR)
    queue.finish(queue.start_next(NOW + HOUR, 1), State.SUCCEEDED, NOW + HOUR)
    groups = queue.start_next(NOW + HOUR, 2)
    return groups.run_id, planted(CALENDARS, started_at=NOW).run_id


def test_the_administrators_are_told_what_was_left_and_what_runs_again(stage, sent):
    """In one notification, after the first pass has decided it."""
    first, second = left_behind()
    play = stage()
    play.start = NOW + HOUR + timedelta(minutes=10)
    play.look()
    ((subject, body),) = sent
    assert subject == "Sync ended while jobs were running"
    assert body.split("\n") == [
        "Each of these may have finished. Check what it did before you run it again:",
        f"- Google Groups sync (run {first})",
        f"- Calendars sync (run {second})",
        "Sync now catches up on what was interrupted or missed: Google Groups sync.",
        "Ministry rosters sync: It was interrupted. It runs next at 9:00 AM.",
    ]
    play.look(loop.EVERY)
    assert len(sent) == 1


def test_the_notice_says_what_the_first_tick_decided(stage, sent, monkeypatch):
    """Also if it can't be written in that pass, and is in a later one."""
    left_behind()
    play = stage()
    play.start = NOW + HOUR + timedelta(minutes=10)
    with monkeypatch.context() as patch:
        # The tick's own look at them comes first.
        real, calls = catalog.entries, []

        def second_fails():
            """Fail once the tick is done."""
            calls.append(Run.objects.filter(kind="schedule").count())
            if calls[-1] == 2:
                raise LOCKED
            return real()

        patch.setattr(catalog, "entries", second_fails)
        play.look()
    assert sent == [] and play.threads == []
    play.look(loop.AGAIN)
    ((_, body),) = sent
    assert "interrupted or missed: Google Groups sync." in body
    assert "It runs next at 9:00 AM." in body


def test_the_notice_names_no_job_that_was_skipped_at_once(stage, sent):
    """Its catch-up can't run, as the download is off."""
    first, _ = left_behind()
    setting(DOWNLOAD, enabled=False)
    play = stage()
    play.start = NOW + HOUR + timedelta(minutes=10)
    play.look()
    ((_, body),) = sent
    assert "catches up" not in body and f"(run {first})" in body
    assert "Google Groups sync: ParishSoft download" in body


def test_during_an_update_the_notice_says_that_it_is_decided_later(
    stage, sent, monkeypatch
):
    """The barrier is still up as the new version starts."""
    left_behind()
    monkeypatch.setattr(maintenance, "active", lambda: True)
    play = stage()
    play.start = NOW + 2 * HOUR
    play.look()
    ((_, body),) = sent
    assert "Once it has ended, Sync decides which jobs run again" in body
    assert "catches up" not in body


def test_when_no_job_runs_again_the_notice_says_so(stage, sent):
    """A person's own run is theirs to repeat."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.start_next(NOW, 1)
    stage().look()
    ((_, body),) = sent
    assert body.endswith("Sync runs no job again before its next time.")


# ---- An update ---------------------------------------------------------------


def test_behind_the_barrier_only_a_started_run_goes_on(stage, monkeypatch):
    """To its last step. No time is settled and no run is made."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.run_now(GROUPS, PAT, NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    up = [True]
    monkeypatch.setattr(maintenance, "active", lambda: up[0])
    play.start = NOW + 3 * HOUR
    play.threads[0].end()
    play.look()
    assert play.jobs() == [DOWNLOAD, GROUPS]
    play.threads[1].end()
    play.look()
    play.look(loop.EVERY)
    assert play.loop.steps() == (0, 0) and len(play.threads) == 2
    assert JobClock.objects.filter(settled_at__gt=NOW + HOUR).count() == 0
    up[0] = False
    play.look(loop.EVERY)
    assert play.jobs()[2:] == [CALENDARS]


def test_a_barrier_that_goes_down_within_a_pass_lets_nothing_start(stage, monkeypatch):
    """A queued run stands for the times its job missed, which only a tick can
    see. Started without one, its job would be caught up as well."""
    turn_on(CALENDARS, schedule="daily 08:00")
    queue.tick(NOW)
    queue.tick(NOW + HOUR)
    looks = []
    monkeypatch.setattr(
        maintenance, "active", lambda: looks.append(1) or len(looks) == 1
    )
    play = stage()
    play.start = NOW + 25 * HOUR + timedelta(minutes=30)
    play.look()
    assert len(looks) == 1 and play.threads == []
    for _ in range(3):
        play.look(loop.EVERY)
        for thread in play.threads:
            if thread.outcome is None:
                thread.end()
    assert len(looks) == 4 and len(play.threads) == 1


def test_a_tick_that_fails_lets_nothing_start(stage, monkeypatch):
    """For the same reason."""
    turn_on(CALENDARS, schedule="daily 08:00")
    queue.tick(NOW)
    queue.tick(NOW + HOUR)
    failing(monkeypatch, queue, "due_jobs", times=1)
    play = stage()
    play.start = NOW + 25 * HOUR + timedelta(minutes=30)
    play.look()
    # Nobody is told 0 until a pass has succeeded.
    assert play.threads == [] and play.loop.steps() == (1, 0)
    for _ in range(3):
        play.look(loop.EVERY)
        for thread in play.threads:
            if thread.outcome is None:
                thread.end()
    assert len(play.threads) == 1


def test_a_barrier_that_can_not_be_seen_is_up(stage, monkeypatch, caplog):
    """It is said once, and again if it happens again."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    with monkeypatch.context() as patch:
        failing(patch, maintenance, "active", error=OSError(5, "Input/output error"))
        for _ in range(3):
            play.look(loop.EVERY)
    assert play.threads == []
    assert sum("Input/output error" in line for line in caplog.messages) == 1
    play.look(loop.EVERY)
    assert len(play.threads) == 1
    failing(monkeypatch, maintenance, "active", error=OSError(5, "Input/output error"))
    play.look(loop.EVERY)
    assert sum("Input/output error" in line for line in caplog.messages) == 2


@pytest.mark.parametrize("what", [(datasets, "sweep"), (queue, "start_next")])
def test_between_two_steps_of_a_run_nobody_is_told_zero(stage, monkeypatch, what):
    """Behind the barrier, with the first step's end stored and a pass that
    then fails: the next one starts the second step. Zero is final."""
    turn_on(DOWNLOAD, GROUPS)
    queue.run_now(GROUPS, PAT, NOW)
    play = stage()
    play.look()
    monkeypatch.setattr(maintenance, "active", lambda: True)
    play.threads[0].end()
    with monkeypatch.context() as patch:
        failing(patch, *what)
        for _ in range(8):
            play.look(loop.POLL)
            assert play.loop.steps() == (1, 0)
        assert state(play.threads[0].order.step) == "succeeded"
    play.look(loop.AGAIN)
    assert play.jobs() == [DOWNLOAD, GROUPS]
    play.threads[1].end()
    play.look()
    assert play.loop.steps() == (0, 0)


def test_a_step_counts_before_the_barrier_is_looked_at(stage, monkeypatch):
    """Or the updater, which raises it and then asks, could be told 0 just
    before the step starts."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play, seen = stage(), []
    monkeypatch.setattr(
        maintenance, "active", lambda: bool(seen.append(play.loop.steps()))
    )
    real = queue.start_next
    monkeypatch.setattr(
        queue,
        "start_next",
        lambda *a, **k: seen.append(play.loop.steps()) or real(*a, **k),
    )
    play.look()
    assert seen == [(1, 0)] * 3
    assert play.loop.steps() == (1, 0)


# ---- How long an update waits ------------------------------------------------


@pytest.fixture
def barrier(monkeypatch):
    """Raises the barrier, lowers it, or makes it unreadable."""
    now = [False]

    def active():
        """Answer as the test says."""
        if now[0] is None:
            raise OSError(5, "Input/output error")
        return now[0]

    def put(up):
        """What it is from now on."""
        now[0] = up

    monkeypatch.setattr(maintenance, "active", active)
    return put


def wait_at_most(minutes):
    """Save the setting."""
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"drain_limit_minutes": minutes}
    )


def test_an_update_waits_for_the_steps_that_run_and_then_stops_them(stage, barrier):
    """All of them, at the limit and not before; what comes after them doesn't
    start any more, and both runs end as interrupted."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.run_now(GROUPS, PAT, NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage(limit=2)
    play.look()
    assert play.jobs() == [DOWNLOAD, CALENDARS]
    barrier(True)
    play.look(loop.EVERY)
    play.look(3599)
    assert [each.drained for each in play.threads] == [None, None]
    play.look(loop.EVERY)
    assert [each.drained for each in play.threads] == [HOUR, HOUR]
    assert play.loop.steps() == (2, 0)
    for each in play.threads:
        each.end(State.INTERRUPTED, reason="An update didn't wait for it.")
    play.look()
    assert len(play.threads) == 2 and play.loop.steps() == (0, 0)
    assert set(Run.objects.values_list("outcome", flat=True)) == {"interrupted"}
    assert not Step.objects.filter(state=State.QUEUED).exists()


def test_a_run_of_three_steps_finishes_before_the_update(stage, barrier, monkeypatch):
    """``/health`` is asked at every look at the clock, and also while the
    database is locked as the first step ends. It never says 0 in between,
    and does as soon as the last one has ended."""
    turn_on(DOWNLOAD, CONTACTS, ROSTERS)
    queue.run_now(ROSTERS, PAT, NOW)
    play = stage()
    play.look()
    barrier(True)
    told = []
    real = play.loop._clock
    play.loop._clock = lambda: told.append(play.loop.steps()) or real()
    with monkeypatch.context() as patch:
        failing(patch, queue, "finish", times=2)
        play.threads[0].end()
        for _ in range(12):
            play.look(loop.POLL)
    steps = Step.objects.count()
    while len(play.threads) < steps:
        play.threads[-1].end()
        play.look(loop.POLL)
    assert steps > 1 and set(told) == {(1, 0)}
    play.threads[-1].end()
    play.look(loop.POLL)
    assert play.loop.steps() == (0, 0)
    assert Run.objects.get().outcome == "succeeded"


def test_a_step_that_succeeds_right_at_the_limit_starts_nothing_more(stage, barrier):
    """Also if its end is seen in the pass that finds the limit passed. The
    run's other step is interrupted, and caught up after the update."""
    turn_on(DOWNLOAD, GROUPS, schedule="daily 08:00")
    wait_at_most(10)
    play = stage()
    play.look()
    play.start = NOW + HOUR
    play.look(loop.EVERY)
    barrier(True)
    play.look(loop.EVERY)
    play.threads[0].end()
    play.look(600)
    assert play.jobs() == [DOWNLOAD] and play.loop.steps() == (0, 0)
    steps = Step.objects.order_by("position").values_list("state", flat=True)
    assert list(steps) == ["succeeded", "interrupted"]
    barrier(False)
    play.look(loop.EVERY)
    assert Step.objects.filter(catch_up=True, job=GROUPS[1]).exists()


def test_the_limit_is_the_setting_as_the_barrier_was_seen(stage, barrier):
    """A change counts from the next drain, and a barrier that was lowered and
    raised again begins a new one. ``/health`` has the one that holds."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    wait_at_most(20)
    play = stage()
    play.look()
    assert play.loop.drain_limit() is None
    barrier(True)
    play.look(loop.EVERY)
    wait_at_most(10)
    play.look(900)
    assert play.loop.drain_limit() == 1200 and play.threads[0].drained is None
    barrier(False)
    play.look(loop.EVERY)
    assert play.loop.drain_limit() is None
    barrier(True)
    play.look(loop.EVERY)
    play.look(599)
    assert play.loop.drain_limit() == 600 and play.threads[0].drained is None
    play.look(loop.EVERY)
    assert play.threads[0].drained == timedelta(minutes=10)


def test_a_barrier_that_can_not_be_seen_neither_begins_nor_ends_a_drain(stage, barrier):
    """No update may be there, so a job isn't stopped for one. But one that was
    seen still has its limit."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    barrier(None)
    play.look(loop.EVERY)
    play.look(2 * 3600)
    assert play.loop.drain_limit() is None and play.threads[0].drained is None
    barrier(True)
    play.look(loop.EVERY)
    barrier(None)
    play.look(3599)
    assert play.loop.drain_limit() == 3600 and play.threads[0].drained is None
    play.look(loop.EVERY)
    assert play.threads[0].drained == HOUR


def test_a_setting_that_can_not_be_read_leaves_the_default(stage, barrier, monkeypatch):
    """Counted from when the barrier was seen, so that a database that never
    answers can't keep an update waiting. Once it answers, the setting holds,
    from the same moment."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    wait_at_most(120)
    play = stage()
    play.look()
    barrier(True)
    with monkeypatch.context() as patch:
        failing(patch, CoreSettings, "drain_limit")
        play.look(loop.EVERY)
        assert play.loop.drain_limit() == 3600
        play.look(3599)
        assert play.threads[0].drained is None
    play.look(loop.AGAIN)
    assert play.loop.drain_limit() == 7200 and play.threads[0].drained is None
    play.look(3598)
    assert play.threads[0].drained is None
    play.look(loop.EVERY)
    assert play.threads[0].drained == 2 * HOUR


def test_the_default_limit_stops_a_step_though_nothing_can_be_read(
    stage, barrier, monkeypatch
):
    """The database fails from before the barrier is seen."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    barrier(True)
    failing(monkeypatch, CoreSettings, "drain_limit")
    play.look(loop.EVERY)
    play.look(3600)
    assert play.threads[0].drained == HOUR


def test_the_limit_holds_while_the_database_is_locked(stage, barrier, monkeypatch):
    """The steps are stopped all the same, and nobody is told 0."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    barrier(True)
    play.look(loop.EVERY)
    failing(monkeypatch, play.loop, "_be_patient")
    play.look(3600)
    assert play.threads[0].drained == HOUR
    play.threads[0].end(State.INTERRUPTED)
    play.look()
    assert play.loop.steps() == (1, 0)


def test_a_step_that_gets_stuck_at_the_limit_is_told_apart(stage, barrier, sent):
    """0 run, and 1 is stuck, by which the updater gives up. What its run had
    still to do ends."""
    turn_on(DOWNLOAD, GROUPS)
    queue.run_now(GROUPS, PAT, NOW)
    play = stage()
    play.look()
    barrier(True)
    play.look(loop.EVERY)
    play.look(3600)
    play.threads[0].end(State.INTERRUPTED, stuck=True)
    play.look()
    assert play.loop.steps() == (0, 1) and len(play.threads) == 1
    assert not Step.objects.filter(state=State.QUEUED).exists()


def test_a_cancel_during_the_wait_works_at_once(stage, barrier):
    """The next step of the run doesn't start."""
    turn_on(DOWNLOAD, GROUPS)
    run = queue.run_now(GROUPS, PAT, NOW)
    play = stage()
    play.look()
    barrier(True)
    play.look(loop.EVERY)
    queue.cancel(run, PAT, play.now())
    play.look(loop.EVERY)
    assert play.threads[0].cancelled and play.threads[0].drained is None
    play.threads[0].end(State.CANCELLED)
    play.look()
    assert play.loop.steps() == (0, 0) and len(play.threads) == 1


def test_for_how_long_nobody_can_say_what_runs(stage, monkeypatch):
    """0 while passes succeed; at least 1 from the first that fails."""
    play = stage()
    play.look()
    assert play.loop.unsure() == 0
    with monkeypatch.context() as patch:
        failing(patch, queue, "tick")
        play.look(loop.EVERY)
        assert play.loop.unsure() == 1
        play.look(601.5)
        assert play.loop.unsure() == 601
    play.look(loop.AGAIN)
    assert play.loop.unsure() == 0


def test_for_how_long_there_was_no_pass(stage, monkeypatch):
    """One that fails is one: the thread doesn't hang. A look that makes none
    isn't."""
    play = stage()
    play.look()
    assert play.loop.silent() == 0
    play.look(loop.EVERY / 2)
    assert play.loop.silent() == int(loop.EVERY / 2)
    failing(monkeypatch, queue, "tick")
    play.look(400)
    assert play.loop.silent() == 0


# ---- A database that is locked -----------------------------------------------


def test_a_lock_is_said_at_first_and_then_every_ten_minutes(stage, monkeypatch, caplog):
    """Not at every try, as Sync starts and as a step ends, with the progress
    of a step saved in between. It is tried again every second."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play = stage(limit=2)

    def said():
        """How often it was said, without the notification."""
        return sum("The scheduler tries again" in line for line in caplog.messages)

    with monkeypatch.context() as patch:
        calls = failing(patch, queue, "settle")
        play.look_for(10)
        assert len(calls) == 10 and said() == 1
    play.look_for(1)
    assert len(play.threads) == 2
    with monkeypatch.context() as patch:
        calls = failing(patch, queue, "finish")
        play.threads[0].end()
        play.look_for(loop.REMIND - 1)
        assert said() == 2 and len(calls) > 500
        play.look_for(2)
        assert said() == 3
    play.look_for(1)
    assert state(play.threads[0].order.step) == "succeeded"


def test_other_trouble_is_said_at_once(stage, monkeypatch, caplog):
    """A disk that is full now, where it was a lock before."""
    play = stage()
    for text in ("database is locked", "database or disk is full"):
        with monkeypatch.context() as patch:
            failing(patch, queue, "tick", error=OperationalError(text))
            play.look_for(3)
    said = [line for line in caplog.messages if "can't be used" in line]
    assert ["full" in line for line in said] == [False, True]


def test_a_failed_save_of_progress_waits_too(stage, monkeypatch):
    """Or each look would wait for the lock."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    play.threads[0].live = Live(peak=7)
    calls = failing(monkeypatch, loop, "kept", times=1)
    play.look_for(1)
    assert len(calls) == 1 and Step.objects.get().peak_memory is None
    play.look_for(2)
    assert len(calls) == 2 and Step.objects.get().peak_memory == 7


def test_a_full_disk_is_said_once_while_only_progress_fails(stage, monkeypatch, caplog):
    """The passes have nothing to write and succeed, which must not clear it.
    A save that has written something does."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()

    def said():
        """How often it was said."""
        return sum("progress can't be saved" in line for line in caplog.messages)

    def runs_on(seconds):
        """The step reports something new all the time, every other time
        nothing that is kept."""
        for second in range(0, seconds, 3):
            now = int(play.seconds)
            play.threads[0].live = Live(memory=now, peak=None if second % 2 else now)
            play.look_for(3)

    real = loop.kept

    def full(live):
        """The disk is full for what has to be written."""
        if real(live):
            raise OperationalError("database or disk is full")
        return {}

    for times in (1, 2):
        with monkeypatch.context() as patch:
            patch.setattr(loop, "kept", full)
            runs_on(120)
            assert said() == times and play.loop.steps() == (1, 0)
            assert not play.loop.failing()
        runs_on(6)
        assert Step.objects.get().peak_memory is not None


def test_trouble_that_lasts_is_told_once_and_so_is_its_end(stage, sent, monkeypatch):
    """Not a short one. Also if its text changes meanwhile."""
    play = stage()
    for seconds, told in ((loop.REMIND - 5, 0), (loop.REMIND * 3, 2)):
        with monkeypatch.context() as patch:
            failing(patch, queue, "tick")
            play.look_for(seconds / 2)
            assert play.loop.failing()
            full = OperationalError("database or disk is full")
            failing(patch, queue, "tick", error=full)
            play.look_for(seconds / 2)
            assert len(sent) == min(told, 1)
        play.look_for(loop.EVERY * 3)
        assert len(sent) == told and not play.loop.failing()
    assert [subject for subject, _ in sent] == [
        "Sync can't run its jobs",
        "Sync can run its jobs again",
    ]
    assert sent[0][1].startswith("Sync's database can't be used now (database ")
    assert "lasted for 10 minutes" in sent[0][1] and "after 30 minutes" in sent[1][1]


def test_a_stop_during_lasting_trouble_does_not_say_that_it_ended(
    stage, sent, monkeypatch
):
    """Nothing was settled, so the last pass has nothing to do."""
    play = stage()
    failing(monkeypatch, queue, "settle")
    play.look_for(loop.REMIND + 5)
    play.up = False
    play.look(loop.AGAIN)
    assert [subject for subject, _ in sent] == ["Sync can't run its jobs"]


@pytest.mark.parametrize("what", ["settle", "tick", "start_next", "finish"])
def test_a_damaged_database_does_not_end_the_web_worker(stage, monkeypatch, what):
    """SQLite has no class of its own for it. A restart repairs nothing, and a
    person has to see the portal."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    if what == "finish":
        play.look()
        play.threads[0].end()
    damaged = DatabaseError("database disk image is malformed")
    with monkeypatch.context() as patch:
        calls = failing(patch, queue, what, error=damaged)
        play.look_for(10)
        assert len(calls) >= 9 and play.loop.failing()
        assert play.loop.steps() == (1, 0)
    play.look(loop.AGAIN)
    assert not play.loop.failing() and len(play.threads) == 1


def test_a_really_damaged_file_is_trouble_of_the_databases(tmp_path):
    """By the classes that Django makes of SQLite's own errors."""
    path = tmp_path / "damaged.sqlite3"
    path.write_bytes(b"This is no database." * 500)
    wrapper = file_wrapper(path, "default")
    try:
        with pytest.raises(DatabaseError) as caught, wrapper.cursor() as cursor:
            cursor.execute("SELECT * FROM sqlite_master")
    finally:
        wrapper.close()
    assert loop.is_the_databases(caught.value)
    for other in (IntegrityError, ProgrammingError, DataError, InternalError):
        assert not loop.is_the_databases(other("no"))


@pytest.mark.parametrize("what", ["start_next", "sweep", "progress"])
def test_each_write_waits_for_a_short_while_only(stage, monkeypatch, what):
    """Also on a connection that was replaced since the write before it, which
    has the portal's own, longer wait."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play, waits = stage(limit=2), []

    def note(real):
        """Note the wait before the real thing, and leave a new connection's."""

        def noted(*args, **options):
            waits.append(waited())
            found = real(*args, **options)
            with connection.cursor() as cursor:
                cursor.execute("PRAGMA busy_timeout = 20000")
            return found

        return noted

    if what == "start_next":
        monkeypatch.setattr(queue, "start_next", note(queue.start_next))
        play.look()
        assert waits == [2000] * 3
        return
    play.look()
    for thread in play.threads:
        thread.live = Live(peak=7)
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA busy_timeout = 20000")
    if what == "sweep":
        monkeypatch.setattr(datasets, "sweep", note(datasets.sweep))
        play.look(loop.EVERY)
        assert waits == [2000]
        return
    monkeypatch.setattr(QuerySet, "update", note(QuerySet.update))
    play.look(loop.POLL)
    assert waits == [2000] * 2


def test_a_refused_end_lets_nothing_more_happen(stage, monkeypatch):
    """A fault of Sync's own ends the worker at once: no other end is written
    after it, and nothing starts."""
    turn_on(CALENDARS, DOWNLOAD, CONTACTS)
    for key in (CALENDARS, DOWNLOAD, CONTACTS):
        queue.run_now(key, PAT, NOW)
    play = stage(limit=2)
    play.look()
    calls = failing(monkeypatch, queue, "finish", error=IntegrityError("no"), times=1)
    for thread in play.threads:
        thread.end()
    with pytest.raises(IntegrityError):
        play.look()
    assert len(calls) == 1 and len(play.threads) == 2


def test_a_connection_that_failed_is_replaced(stage, monkeypatch):
    """Else a broken one would stay for ever. Otherwise it is kept."""
    closed, play = [], stage()
    monkeypatch.setattr(
        connections["default"],
        "close_if_unusable_or_obsolete",
        lambda: closed.append(1),
    )
    play.look()
    assert closed == []
    failing(monkeypatch, queue, "tick", times=1)
    play.look(loop.EVERY)
    play.look(loop.AGAIN)
    assert closed == [1]


def test_an_end_that_can_not_be_written_keeps_no_job_from_its_time(stage, monkeypatch):
    """Nor are the looks at the barrier or the datasets held up. What is saved
    of the step stays as it was: its end comes with the rest."""
    turn_on(CALENDARS, DOWNLOAD)
    setting(CALENDARS, schedule="every 30m")
    queue.run_now(DOWNLOAD, PAT, NOW)
    play = stage(limit=2)
    play.look()
    failing(monkeypatch, queue, "finish")
    play.threads[0].live = Live(peak=7)
    play.threads[0].end()
    play.look_for(1800)
    assert play.jobs() == [DOWNLOAD, CALENDARS]
    step = Step.objects.get(pk=play.threads[0].order.step)
    assert (step.state, step.peak_memory) == ("running", None)


def test_an_end_that_can_not_be_written_is_kept(stage, monkeypatch):
    """The step still counts, its job stays locked and nothing else starts. Its
    end is the time at which it was seen."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play = stage()
    play.look()
    (thread,) = play.threads
    with monkeypatch.context() as patch:
        calls = failing(patch, queue, "finish")
        thread.end(summary="Done")
        seen = play.now()
        for _ in range(3):
            play.look(loop.AGAIN if calls else 0)
            assert state(thread.order.step) == "running"
            assert play.loop.steps() == (1, 0) and len(play.threads) == 1
        assert len(calls) == 3
        assert Step.objects.get(pk=thread.order.step).summary == ""
    play.look(loop.AGAIN)
    step = Step.objects.get(pk=thread.order.step)
    assert (step.state, step.summary, step.ended_at) == ("succeeded", "Done", seen)
    assert play.jobs() == [CALENDARS, DOWNLOAD]


def test_an_end_that_can_not_be_written_does_not_keep_the_others(stage, monkeypatch):
    """Whatever it is about the one."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play = stage(limit=2)
    play.look()
    failing(monkeypatch, queue, "finish", times=1)
    for thread in play.threads:
        thread.end()
    play.look()
    assert [state(t.order.step) for t in play.threads] == ["running", "succeeded"]
    assert play.loop.steps() == (1, 0)
    play.look(loop.AGAIN)
    assert play.loop.steps() == (0, 0)


def test_without_its_row_no_step_starts(stage, monkeypatch):
    """The row is what keeps a job from running twice."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    failing(monkeypatch, queue, "start", times=1)
    play.look()
    assert play.threads == [] and Step.objects.get().state == "queued"
    play.look(loop.AGAIN)
    assert len(play.threads) == 1


@pytest.mark.parametrize("error", [KeyError("a name"), IntegrityError("a name")])
@pytest.mark.parametrize("what", ["tick", "finish"])
def test_any_other_failure_ends_the_web_worker(stage, monkeypatch, what, error):
    """Also a statement that the database refuses: that won't pass. Without
    the error's text, which could hold anything."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    play.threads[0].end()
    failing(monkeypatch, queue, what, error=error)
    play.loop.run()
    (why,) = play.given_up
    assert why.startswith(f"the scheduler failed: {type(error).__name__}")
    assert "a name" not in why


# ---- Cancel ------------------------------------------------------------------


def test_a_cancel_stops_the_running_step_and_no_other(stage):
    """At the next look, with who asked in the audit log, once."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    run = queue.run_now(GROUPS, PAT, NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage(limit=2)
    play.look()
    assert play.jobs() == [DOWNLOAD, CALENDARS]
    # A person who was told that nothing had started didn't ask for this.
    assert not play.loop.cancel(run, "sam@example.org", unstarted=True)
    assert play.loop.cancel(run, "sam@example.org")
    play.look(loop.POLL)
    assert [thread.cancelled for thread in play.threads] == [True, False]
    assert not play.loop.cancel(run, "kim@example.org")
    (record,) = AuditRecord.objects.filter(action__startswith="run.")
    assert (record.action, record.actor, record.target) == (
        "run.cancel_requested",
        "sam@example.org",
        str(run.pk),
    )
    play.threads[0].end(State.CANCELLED, reason="It was cancelled.")
    play.look(loop.POLL)
    run.refresh_from_db()
    assert run.outcome == "cancelled" and len(play.threads) == 2
    states = run.steps.order_by("position").values_list("state", flat=True)
    assert list(states) == ["cancelled", "cancelled"]


def test_a_cancel_that_comes_as_a_step_starts_is_not_lost(stage, monkeypatch):
    """After its row says ``running``, and before its thread is there."""
    turn_on(CALENDARS)
    run = queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    real = play.loop._launch

    def launch(step, entries):
        """The cancel first."""
        assert state(step.pk) == "running" and play.threads == []
        assert play.loop.cancel(run, PAT)
        real(step, entries)

    monkeypatch.setattr(play.loop, "_launch", launch)
    play.look()
    play.look(loop.POLL)
    assert play.threads[0].cancelled


def test_a_cancel_after_a_steps_end_keeps_the_next_from_starting(stage, monkeypatch):
    """Its result could not be recorded yet. It counts all the same."""
    turn_on(DOWNLOAD, GROUPS)
    run = queue.run_now(GROUPS, PAT, NOW)
    play = stage()
    play.look()
    with monkeypatch.context() as patch:
        failing(patch, queue, "finish")
        play.threads[0].end()
        play.look(loop.POLL)
        assert play.loop.cancel(run, PAT)
        play.look(loop.POLL)
    play.look(loop.AGAIN)
    assert len(play.threads) == 1 and play.loop.steps() == (0, 0)
    states = run.steps.order_by("position").values_list("state", flat=True)
    assert list(states) == ["succeeded", "cancelled"]


def test_a_cancel_of_a_run_that_waits_ends_it_at_once(stage):
    """There is nothing to stop."""
    turn_on(CALENDARS)
    run = queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    assert play.loop.cancel(run, PAT, unstarted=True)
    assert run.outcome == "cancelled"
    play.look()
    assert play.threads == []


def test_a_cancel_is_stored_with_its_audit_record_or_not_at_all(stage, monkeypatch):
    """Flushed to the disk, and with nothing stopped for one that failed."""
    turn_on(CALENDARS)
    run = queue.run_now(CALENDARS, PAT, NOW)
    play, flushes = stage(), []
    play.look()
    real = queue.flushed
    monkeypatch.setattr(queue, "flushed", lambda: flushes.append(1) or real())
    with monkeypatch.context() as patch:
        failing(patch, audit, "record")
        with pytest.raises(OperationalError):
            play.loop.cancel(run, PAT)
    assert Run.objects.get().cancel_at is None and flushes == [1]
    play.look(loop.EVERY)
    assert not play.threads[0].cancelled


# ---- Bad ends ----------------------------------------------------------------


def test_a_stuck_step_is_recorded_and_told_of(stage, sent):
    """Its slot is free and the rest of its run goes on. An alert names the
    job, the limits and the time, and that a reboot may be needed."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    play = stage()
    play.look()
    play.start = NOW + HOUR
    play.look(loop.EVERY)
    thread = play.threads[0]
    play.seconds += 635
    reason = "It ran longer than its limit, 10 minutes."
    thread.end(State.TIMED_OUT, reason=reason, stuck=True)
    play.look()
    assert play.loop.steps() == (1, 1)
    step = Step.objects.get(pk=thread.order.step)
    assert (step.state, step.stuck, step.reason) == ("running", True, reason)
    assert play.jobs() == [DOWNLOAD, CALENDARS]
    ((subject, body),) = sent
    assert subject == "ParishSoft download could not be stopped"
    assert reason in body and "It ran for 635 seconds." in body
    assert "30 seconds to end by itself and 5 more" in body
    assert body.endswith(
        "No job of this module, and none that needs its data, runs until Sync has been "
        "restarted, and the server may need a reboot for that. Other jobs go on."
    )
    play.look(loop.EVERY)
    assert play.loop.steps() == (1, 1) and len(sent) == 1
    play.threads[-1].end(State.TIMED_OUT, reason=reason, stuck=True)
    play.look()
    assert "more once it was killed. No job of this module runs until" in sent[1][1]


@pytest.mark.parametrize(
    ("state", "words"),
    [
        ("failed", "failed"),
        ("timed_out", "took too long and was stopped"),
        ("stalled", "stopped responding and was stopped"),
        ("interrupted", "was interrupted"),
        ("cancelled", None),
        ("succeeded", None),
    ],
)
def test_the_administrators_are_told_of_bad_ends(stage, sent, state, words):
    """Once it is stored. A person who asked for a Preview sees its own."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    run = queue.add(Kind.PREVIEW, [CALENDARS], [CALENDARS], NOW, actor=PAT)
    PreviewDocument.objects.create(run=run, module="calendars", document={})
    play = stage(limit=2)
    # As settling would end a Preview that waited.
    play.loop._settled = True
    play.look()
    for turn in (1, 2):  # one after the other, as they are of one module
        assert len(play.threads) == turn
        play.threads[-1].end(State(state), reason="Why.")
        play.look()
    told = [(f"Calendars sync {words}", f"Run {play.threads[0].order.run}: Why.")]
    assert sent == (told if words else [])


@pytest.mark.parametrize("stuck", [False, True])
def test_the_crash_that_pauses_a_job_has_one_notice(
    stage, sent, stuck, django_capture_on_commit_callbacks
):
    """The pause's, in place of its own. A stuck step has its own as well, as
    it may ask for a restart."""
    turn_on(CALENDARS)
    play = stage()
    for turn in range(3):
        queue.run_now(CALENDARS, PAT, NOW)
        play.look(loop.EVERY)
        last = stuck and turn == 2
        play.threads[-1].end(State.STALLED, reason="Why.", crashed=True, stuck=last)
        with django_capture_on_commit_callbacks(execute=True):
            play.look()
    subjects = [subject for subject, _ in sent]
    assert sorted(subjects) == [
        *["Calendars sync could not be stopped"] * stuck,
        "Calendars sync is paused",
        *["Calendars sync stopped responding and was stopped"] * 2,
    ]
    assert catalog.entries()[CALENDARS].paused


@pytest.mark.parametrize("crashed", [True, False])
def test_a_start_after_a_crash_counts_it_before_the_first_tick(stage, sent, crashed):
    """So the job that brought Sync down twice before isn't caught up, and the
    notice says so. After a normal stop it is."""
    turn_on(CALENDARS, schedule="daily 08:00")
    for _ in range(2):
        queue.finish(planted(CALENDARS), State.FAILED, NOW, crashed=True)
    queue.tick(NOW)
    queue.tick(NOW + HOUR)
    queue.start_next(NOW + HOUR, 1)
    play = stage(after_a_crash=crashed)
    play.start = NOW + 2 * HOUR
    play.look()
    assert len(play.threads) == (not crashed)
    assert catalog.entries()[CALENDARS].paused is crashed
    ((_, body),) = sent
    assert body.endswith(
        "Calendars sync is paused, as it crashed three times in a row.\n"
        "Sync runs no other job again before its next time."
        if crashed
        else "interrupted or missed: Calendars sync."
    )


@pytest.mark.parametrize("crashed", [True, False])
def test_the_notice_after_a_crash_beside_others_says_what_runs_alone(
    stage, sent, crashed
):
    """A Preview may be one of the several, but isn't named."""
    turn_on(CALENDARS, ROSTERS, DOWNLOAD)
    planted(CALENDARS)
    planted(ROSTERS)
    planted(CONTACTS, kind=Kind.PREVIEW)
    stage(after_a_crash=crashed).look()
    ((_, body),) = sent
    words = (
        "\nSeveral were running, so Sync can't tell which of them brought it down. "
        "Each of these runs alone until it succeeds: Calendars sync, Ministry "
        "rosters sync.\n"
    )
    assert (words in body) is crashed
    assert ("runs alone" in body) is crashed


def test_the_notice_when_the_neighbour_was_a_preview(stage, sent):
    """Two were running, so the one that is named can't be blamed."""
    turn_on(CALENDARS)
    planted(CALENDARS)
    planted(CONTACTS, kind=Kind.PREVIEW)
    stage(after_a_crash=True).look()
    ((_, body),) = sent
    assert "\nSeveral were running, so Sync can't tell which" in body
    assert "runs alone until it succeeds: Calendars sync.\n" in body
    assert "Constant Contact" not in body


def test_the_notice_after_a_restart_of_the_server(stage, sent):
    """It doesn't say that one of the jobs brought Sync down. Nor does it count
    among the crashes that take Sync back to one at a time."""
    turn_on(CALENDARS, ROSTERS)
    CoreSettings.load()
    CoreSettings.objects.update(concurrent_runs=2)
    planted(CALENDARS)
    planted(ROSTERS)
    stage(after_a_crash=True, rebooted=True).look()
    ((_, body),) = sent
    assert (
        "\nThe server itself restarted, as in a power cut. In case one of these jobs "
        "was the cause, each runs alone until it succeeds: Calendars sync, Ministry "
        "rosters sync.\n"
    ) in body
    assert "brought it down" not in body and not SharedCrash.objects.exists()


def test_the_notice_after_a_crash_alone_says_nothing_of_others(stage, sent):
    """Though the job still runs alone: it was the cause."""
    turn_on(CALENDARS)
    JobCrashes.objects.create(module=CALENDARS.module, job="sync", alone=True)
    planted(CALENDARS)
    stage(after_a_crash=True).look()
    ((_, body),) = sent
    assert "runs alone" not in body
    assert JobCrashes.objects.get().crashes == 1


def test_a_crash_is_owed_until_what_was_left_is_settled(stage, monkeypatch):
    """Or a stop in between would have the next start forget it. That it is
    settled is told once, before a step starts, and only after a crash."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage(after_a_crash=True)
    with monkeypatch.context() as patch:
        failing(patch, queue, "settle")
        play.look()
        assert play.loop.owes_a_crash() and play.settled == []
    play.look(loop.EVERY)
    play.look(loop.EVERY)
    assert not play.loop.owes_a_crash()
    assert play.settled == [False] and play.threads
    other = stage()
    assert not other.loop.owes_a_crash()
    other.look()
    assert other.settled == []


def test_a_notification_that_fails_changes_nothing(stage, monkeypatch, caplog):
    """What it is about is stored."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    failing(monkeypatch, notify, "send", error=RuntimeError("no network"))
    play.threads[0].end(State.FAILED, reason="Why.")
    assert play.look()
    assert Step.objects.get().state == "failed" and play.loop.steps() == (0, 0)
    assert any("could not be sent: RuntimeError" in line for line in caplog.messages)


# ---- Sync stops --------------------------------------------------------------


def test_a_stop_starts_nothing_more_and_records_the_ends(stage, sent):
    """Though another run waits. What the run has left is settled at the next
    start. The steps' threads see the stop by themselves."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.run_now(GROUPS, PAT, NOW)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    (thread,) = play.threads
    play.up = False
    assert not thread.alive()
    assert play.look(0.25) and len(play.threads) == 1
    thread.end(State.INTERRUPTED, reason="Sync was stopped.")
    # No time is settled any more either, though one has come.
    play.start = NOW + HOUR
    assert not play.look(5)
    assert Run.objects.count() == 2
    assert len(play.threads) == 1 and play.loop.steps() == (0, 0)
    states = Step.objects.order_by("id").values_list("state", flat=True)
    assert list(states) == ["interrupted", "interrupted", "queued"]


def test_a_stop_that_comes_during_a_pass_starts_nothing(stage, monkeypatch):
    """It is looked at once more right before a start."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    monkeypatch.setattr(maintenance, "active", lambda: setattr(play, "up", False))
    assert not play.look() and play.threads == []


def test_a_stop_waits_no_longer_than_its_limit(stage, monkeypatch, caplog):
    """With the database locked throughout. What happened is on standard error,
    as every warning, and the last wait for the lock ends with the limit."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play = stage(limit=2)
    play.look()
    play.up = False
    failing(monkeypatch, queue, "finish")
    waits = []
    real = play.loop._record
    monkeypatch.setattr(
        play.loop, "_record", lambda active: waits.append(waited()) or real(active)
    )
    play.threads[0].end(summary="Done")
    began = play.seconds
    while play.look(0.25):
        pass
    assert play.seconds - began <= loop.STOP_LIMIT + 0.5
    assert waits[0] == 2000 and waits[-1] <= 1000 and len(waits) >= 10
    play.loop.run()
    assert play.given_up == []
    lost = [line for line in caplog.messages if "before it could record" in line]
    assert lost[0].endswith("succeeded. ") and lost[1].endswith("it had not ended.")
    assert set(Step.objects.values_list("state", flat=True)) == {"running"}


def test_each_wait_of_a_stop_ends_with_the_limit(stage, monkeypatch):
    """Two ends in one pass: the second has less time, once the first has
    waited for the lock."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play, waits = stage(limit=2), []
    play.look()
    play.up = False
    play.look()

    def waits_in_vain(active):
        """The lock is held all along."""
        waits.append(waited())
        play.seconds += waits[-1] / 1000
        raise LOCKED

    monkeypatch.setattr(play.loop, "_record", waits_in_vain)
    for thread in play.threads:
        thread.end()
    play.look(loop.STOP_LIMIT - 3)
    assert waits == [2000, 1000]
    assert not play.look()


def test_a_stop_that_comes_while_it_waits_for_the_lock_is_seen(stage, monkeypatch):
    """Before the next write, so its limit begins one wait late at most."""
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play, stopped = stage(limit=2), []
    play.look()

    def waits_in_vain(active):
        """The lock is held, and the stop comes in the first wait."""
        if not stopped:
            stopped.append(play.seconds)
            play.up = False
        play.seconds += min(waited() / 1000, loop.LOCK_WAIT)
        raise LOCKED

    monkeypatch.setattr(play.loop, "_record", waits_in_vain)
    for thread in play.threads:
        thread.end()
    while play.look(loop.POLL):
        pass
    late = loop.LOCK_WAIT + 2 * loop.POLL
    assert play.seconds - stopped[0] <= loop.STOP_LIMIT + late


def test_a_stop_saves_no_more_progress(stage):
    """The time is for the ends, which bring the last of it."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, PAT, NOW)
    play = stage()
    play.look()
    play.up = False
    play.threads[0].live = Live(peak=7)
    for _ in range(12):
        assert play.look(loop.POLL)
    assert Step.objects.get().peak_memory is None
    play.threads[0].end(State.INTERRUPTED, reason="Sync was stopped.")
    assert not play.look(loop.POLL)
    assert Step.objects.get().peak_memory == 7


def test_a_stop_before_anything_was_settled_settles_nothing(stage):
    """The next start does."""
    planted(CALENDARS)
    play = stage()
    play.up = False
    assert not play.look()
    assert Step.objects.get().state == "running"


# ---- For real: its thread, and another connection that holds the lock --------


@pytest.fixture
def file_database(tmp_path, transactional_db):
    """Sync's database in a file, for every thread, as in production."""
    path = tmp_path / "sync.sqlite3"
    runtime.initialize_database(path)
    connection.ensure_connection()
    with closing(sqlite3.connect(path)) as target:
        connection.connection.backup(target)
    wrapper = file_wrapper(path, "default")
    before, settings = connections["default"], connections.settings["default"]
    connections["default"] = wrapper
    connections.settings["default"] = wrapper.settings_dict
    try:
        yield path
    finally:
        wrapper.close()
        connections["default"] = before
        connections.settings["default"] = settings


def until(check, seconds=20):
    """Wait for something that another thread does."""
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


def test_a_lock_held_by_another_connection_only_delays_it(
    file_database, stage, monkeypatch, caplog
):
    """At the start, while a step ends, and as Sync stops: the thread goes on,
    waits for a short while only, and ends by itself."""
    monkeypatch.setattr(loop, "LOCK_WAIT", 0.1)
    # As in production, a try comes well after the look that follows a failure.
    monkeypatch.setattr(loop, "POLL", 0.02)
    monkeypatch.setattr(loop, "AGAIN", 0.4)
    turn_on(CALENDARS, DOWNLOAD)
    queue.run_now(CALENDARS, PAT, NOW)
    queue.run_now(DOWNLOAD, PAT, NOW)
    play = stage()
    play.loop._clock = time.monotonic
    play.loop._next_pass = 0.0

    def troubles():
        """How often the lock was in the way."""
        return sum("database is locked" in line for line in caplog.messages)

    with closing(sqlite3.connect(file_database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        play.loop.start()
        until(lambda: troubles() == 1)
        assert play.threads == []
        other.execute("COMMIT")
        # Once that pass has ended: in the middle of it, the lock would only
        # have it fail as the last one did, which isn't said again.
        until(lambda: play.threads and not play.loop.failing())
        other.execute("BEGIN IMMEDIATE")
        play.threads[0].end()
        until(lambda: troubles() == 2)
        assert play.loop.steps()[0] >= 1
        other.execute("COMMIT")
        until(lambda: len(play.threads) == 2 and not play.loop.failing())
        other.execute("BEGIN IMMEDIATE")
        play.up = False
        play.threads[1].end(State.INTERRUPTED, reason="Sync was stopped.")
        until(lambda: troubles() == 3)
        other.execute("COMMIT")
    assert play.loop.join(20)
    assert play.given_up == [] and play.loop.steps() == (0, 0)
    states = Step.objects.order_by("id").values_list("state", flat=True)
    assert list(states) == ["succeeded", "interrupted"]
    # The portal's own connections wait as long as before.
    with connection.cursor() as cursor:
        assert cursor.execute("PRAGMA busy_timeout").fetchone()[0] == 20_000


def test_it_gives_up_by_the_real_last_resort():
    """And its thread can't hold up the end of the process."""
    made = loop.Loop(PATHS, alive=lambda: True)
    assert made._give_up is supervise.end_worker
    assert made._step_thread is StepThread and made._limit is limits.in_force
    assert made.thread.daemon and not made.thread.is_alive()
    assert threading.current_thread() is not made.thread
