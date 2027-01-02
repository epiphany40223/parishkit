"""What is due, what runs next and why the rest waits (jobs spec; #2214 task
2.4), against the planned modules (``planned_jobs``). Nothing here starts a
process."""

import ast
import logging
import threading
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import connection, transaction

import parishkit.sync
from parishkit.sync import notify, scheduler
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import datasets, graph, queue
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import (
    ACTIVE,
    JobClock,
    JobSetting,
    Kind,
    PreviewDocument,
    Run,
    State,
    Step,
)
from parishkit.sync.modules import storage
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.modules.storage import Refused

from .fake_module.planned import PATHS
from .planned_jobs import (
    CALENDARS,
    CONTACTS,
    DOWNLOAD,
    EVERY,
    GROUPS,
    NOW,
    REPORT,
    ROSTERS,
    install_chain,
    planted,
    setting,
    turn_on,
)

SOURCE = Path(parishkit.sync.__file__).parent
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
pytestmark = pytest.mark.usefixtures("planned")


PAT = "pat@example.org"


def tick_from(start=NOW, *, after=HOUR):
    """Start the clocks at ``start``, then tick ``after`` it."""
    assert queue.tick(start) is None
    return queue.tick(start + after)


def steps(run):
    """A run's steps as (job, state), in order."""
    return [(queue.key_of(step), step.state) for step in run.steps.order_by("position")]


def step_of(run, key):
    """One job's step in a run."""
    return run.steps.get(module=key.module, job=key.job)


def start(limit=1, now=NOW):
    """Start the next step and return it."""
    return queue.start_next(now, limit)


def finish(step, state=State.SUCCEEDED, now=NOW, **values):
    """End a step."""
    queue.finish(step, state, now, **values)


def run_all(limit=1):
    """Run the whole queue, each step succeeding, and say what ran."""
    ran = []
    while (step := start(limit)) is not None:
        ran.append((step.run_id, queue.key_of(step)))
        finish(step)
    return ran


# ---- Nothing starts ----------------------------------------------------------


STARTERS = {
    "_thread",
    "asyncio",
    "concurrent",
    "importlib",
    "multiprocessing",
    "os",
    "pty",
    "sched",
    "signal",
    "subprocess",
    "threading",
}


def imports(path):
    """Every module a file imports, with the names taken from it."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            found |= {base} | {f"{base}.{alias.name}" for alias in node.names}
    return found


# What runs a job or a child, by the module's own name. Not by its whole path:
# tools/ci/affected.py follows a dotted path in a string like an import, and
# the cron runner's would bring every command-line tool into Sync's CI scope.
RUNNERS = {"child_start", "module_loading", "pk_cron_runner"}
# What the thread of a step needs: it, and it alone, calls the cron runner.
SUPERVISION = {"os", "signal", "threading"}
# What ``datasets.py`` may take from ``os``, by ``from os import`` and so never
# the module itself: it opens files that only Sync's user can read.
FILE_CALLS = {
    "os",
    "os.O_CREAT",
    "os.O_EXCL",
    "os.O_NOFOLLOW",
    "os.O_RDONLY",
    "os.O_WRONLY",
    "os.fdopen",
    "os.geteuid",
    "os.open",
}


def test_only_the_scheduler_starts_anything():
    """The tables and the queue bring no process, thread or timer: no file of
    theirs imports what could start one or runs code as Django starts
    (``ready``), and nothing else in Sync calls the queue. ``supervise.py``
    starts a step, and only ``loop.py`` imports it, which only the scheduler's
    ``start`` does. Outside the container that starts nothing."""
    files = sorted((SOURCE / "jobs").rglob("*.py"))
    assert {"queue.py", "models.py", "schedule.py"} <= {path.name for path in files}
    for path in files:
        found = imports(path)
        if path.name == "datasets.py":
            found -= FILE_CALLS
        if path.name == "supervise.py":
            found = {
                name
                for name in found - SUPERVISION
                if "pk_cron_runner" not in name.split(".")
            }
        if path.name == "loop.py":
            found.discard("threading")
        assert not {name.split(".")[0] for name in found} & STARTERS, path
        parts = {part for name in found for part in name.split(".")}
        assert not parts & RUNNERS, path
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {
            getattr(node, "name", getattr(node, "id", "")) for node in ast.walk(tree)
        }
        if path.name != "supervise.py":
            assert "os" not in names, path
        assert not names & {"ready", "__import__"}, path
    for path in SOURCE.rglob("*.py"):
        for name in ("supervise", "loop"):
            mine = name if path in files else f"jobs.{name}"
            if (path.name, name) not in {
                ("loop.py", "supervise"),
                ("scheduler.py", "loop"),
            }:
                assert not any(each.endswith(mine) for each in imports(path)), path
        if path not in files:
            assert not any("jobs.queue" in name for name in imports(path)), path
    turn_on(*EVERY)
    before = threading.enumerate()
    scheduler.start(SimpleNamespace(ppid=4321, alive=True))
    assert threading.enumerate() == before
    assert not JobClock.objects.exists() and not Run.objects.exists()


# ---- A chain of producers ----------------------------------------------------


def test_a_skip_passes_through_the_whole_chain(settings):
    """Made with the run, and when a step fails; each once."""
    chained = install_chain(settings)
    run = queue.run_now(chained[2], "pat@example.org", NOW)
    finish(start(), State.FAILED)
    assert [state for _, state in steps(run)] == ["failed", "skipped", "skipped"]
    setting(chained[1], enabled=False)
    queue.tick(NOW)
    run = queue.tick(NOW + HOUR)
    # Nobody can use the download now, so it is left out.
    assert steps(run) == [(chained[1], "skipped"), (chained[2], "skipped")]


# ---- What is due -------------------------------------------------------------


def test_a_tick_queues_the_due_jobs_and_their_producers():
    """In one run; the download is there for its data, not for itself."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    setting(ROSTERS, schedule="every 4h")
    run = tick_from()  # 8:02, past 8:00
    assert (run.kind, run.actor, run.queued_at) == ("schedule", "", NOW + HOUR)
    assert steps(run) == [
        (DOWNLOAD, "queued"),
        (GROUPS, "queued"),
        (ROSTERS, "queued"),
    ]
    assert [s.asked for s in run.steps.order_by("position")] == [False, True, True]
    run_all()
    # An hour later the rosters aren't due, and nothing is at once after.
    later = queue.tick(NOW + 2 * HOUR)
    assert steps(later) == [(DOWNLOAD, "queued"), (GROUPS, "queued")]
    assert queue.tick(NOW + 2 * HOUR) is None


def test_jobs_due_at_the_same_moment_keep_one_order():
    """The modules' order, whatever order the rows were saved in."""
    turn_on(*EVERY[::-1])
    run = tick_from()
    assert [key for key, _ in steps(run)] == EVERY
    assert [step.position for step in run.steps.order_by("id")] == [1, 2, 3, 4, 5, 6]


def test_a_job_that_is_new_or_turned_on_missed_nothing():
    """It starts with its next time, not with one before it was on."""
    turn_on(CALENDARS, schedule="daily 07:00")
    assert queue.tick(NOW) is None
    turn_on()
    assert queue.tick(NOW + MINUTE) is None and not JobClock.objects.exists()
    turn_on(CALENDARS, schedule="daily 07:00")
    week = NOW + timedelta(days=7)
    assert queue.tick(week) is None
    assert queue.tick(week + 23 * HOUR) is None
    assert queue.tick(week + 24 * HOUR) is not None


def test_a_changed_schedule_counts_from_the_change():
    """The new one's earlier times were never missed."""
    turn_on(CALENDARS, schedule="weekly mon 06:00")
    queue.tick(NOW)
    setting(CALENDARS, schedule="daily 05:00")
    assert queue.tick(NOW + 48 * HOUR) is None
    assert queue.tick(NOW + 72 * HOUR) is not None


def test_a_time_missed_on_the_night_the_clocks_change_is_not_lost():
    """2:30 on March 8 isn't on the clock; the job runs at 3:00, once."""
    turn_on(CALENDARS, schedule="daily 02:30")
    queue.tick(datetime(2026, 3, 8, 6, tzinfo=UTC))  # 1:00 EST
    three = datetime(2026, 3, 8, 7, tzinfo=UTC)
    assert queue.tick(three - MINUTE) is None
    assert queue.tick(three) is not None
    run_all()
    assert queue.tick(three + 12 * HOUR) is None


def test_a_time_the_clocks_repeat_runs_once():
    """1:30 on November 1 comes twice."""
    turn_on(CALENDARS, schedule="daily 01:30")
    queue.tick(datetime(2026, 11, 1, 5, tzinfo=UTC))  # 1:00 EDT
    first = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert queue.tick(first) is not None
    run_all()
    assert queue.tick(first + HOUR) is None


def test_a_changed_parish_zone_moves_the_next_time():
    """No day is lost; the day of the change can have two runs."""
    turn_on(CALENDARS, schedule="daily 07:00")
    queue.tick(NOW)  # Monday, 7:02 in New York: today's time has passed
    CoreSettings.objects.update(timezone="America/Los_Angeles")
    # It is 4:02 there, so Monday's 7:00 is still to come.
    seven = datetime(2027, 1, 4, 15, tzinfo=UTC)
    assert queue.tick(seven - MINUTE) is None
    assert queue.tick(seven) is not None
    run_all()
    # Back in New York on Tuesday at 7:02: that day's time has just passed.
    CoreSettings.objects.update(timezone="America/New_York")
    assert queue.tick(NOW + 24 * HOUR) is not None
    run_all()
    assert queue.tick(NOW + 47 * HOUR) is None


def test_a_server_clock_put_back_does_not_stop_the_schedule():
    """A small step back runs nothing twice; a large one starts afresh."""
    turn_on(CALENDARS)
    tick_from()
    run_all()
    assert queue.tick(NOW + HOUR - 3 * MINUTE) is None  # 7:59
    assert queue.tick(NOW + HOUR) is None
    past = NOW - timedelta(days=300)
    assert queue.tick(past) is None
    assert queue.tick(past + HOUR) is not None


# ---- Missed times ------------------------------------------------------------


SEVEN = NOW - 2 * MINUTE
SECOND = timedelta(seconds=1)
DAY = timedelta(days=1)


def missed(back, *, start=SEVEN):
    """Count from ``start``, then tick when Sync is back. Return the run."""
    assert queue.tick(start) is None
    return queue.tick(back)


def caught_up(run):
    """The jobs of a run that are caught up, in order."""
    found = run.steps.filter(catch_up=True).order_by("position")
    return [queue.key_of(step) for step in found]


def let_go(run):
    """The jobs of a run whose time was let go, with the reasons."""
    found = run.steps.filter(state="skipped").order_by("position")
    return {queue.key_of(step): step.reason for step in found}


def run_until(key, now):
    """Run the queue, each step succeeding, until this job's step has
    started; return it, or None if the queue ends first."""
    while (step := queue.start_next(now, 1)) is not None:
        if queue.key_of(step) == key:
            return step
        finish(step, now=now)
    return None


def crash(step, now):
    """Sync ends with no word, and the next start settles what it left."""
    assert Step.objects.get(pk=step.pk) in queue.settle(now)


def stop(step, now):
    """A drain or a shutdown stops the step, and records it."""
    finish(step, State.INTERRUPTED, now)
    assert queue.settle(now) == []


def test_jobs_that_missed_many_times_run_together_once():
    """Nine days of them, under different schedules, on one download."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CALENDARS)
    setting(GROUPS, schedule="daily 05:00")
    setting(ROSTERS, schedule="weekly sat 05:00")
    setting(CALENDARS, schedule="every 5h")
    back = SEVEN + 9 * DAY + 13.5 * HOUR  # Wednesday, 20:30
    run = missed(back)
    assert steps(run) == [
        (DOWNLOAD, "queued"),
        (GROUPS, "queued"),
        (ROSTERS, "queued"),
        (CALENDARS, "queued"),
    ]
    # The download missed nothing: it is there for its data.
    assert caught_up(run) == [GROUPS, ROSTERS, CALENDARS]
    run_all()
    assert queue.tick(back + MINUTE) is None
    assert Run.objects.count() == 1


def utc(text):
    """A time in UTC."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("schedule", "due"),
    [
        ("every 4h", "2027-01-04 17:00"),
        # The clocks go forward in those 2 hours, then back in the others.
        ("daily 03:30", "2026-03-08 07:30"),
        ("daily 03:30", "2026-11-01 08:30"),
    ],
)
def test_a_job_waits_if_its_next_time_is_two_hours_away(schedule, due):
    """In real time. A second more, and it is caught up."""
    turn_on(CALENDARS, schedule=schedule)
    due = utc(due)
    run = missed(due - 2 * HOUR, start=due - 3 * DAY)
    assert steps(run) == [(CALENDARS, "skipped")]
    JobClock.objects.update(settled_at=due - 3 * DAY)
    run = queue.tick(due - 2 * HOUR - SECOND)
    assert caught_up(run) == [CALENDARS]


@pytest.mark.parametrize(
    ("schedule", "due", "late", "runs"),
    [
        ("every 30m", "2027-01-04 13:30", 5 * MINUTE, False),
        ("every 2h", "2027-01-04 15:00", 5 * MINUTE, False),
        ("every 4h", "2027-01-04 13:00", 5 * MINUTE, True),
        # The day's last turn is cut short: the next is at midnight.
        ("every 5h", "2027-01-05 01:00", 5 * MINUTE, True),
        ("every 5h", "2027-01-05 01:00", 2 * HOUR, False),
        ("daily 08:00", "2027-01-04 13:00", 5 * MINUTE, True),
        ("weekly tue 08:00", "2027-01-05 13:00", 5 * MINUTE, True),
    ],
)
def test_a_time_seen_five_minutes_late_is_on_time(schedule, due, late, runs):
    """It simply runs. Later than that it is missed, and is caught up only
    if the next is far off."""
    turn_on(CALENDARS, schedule=schedule)
    due = utc(due)
    run = missed(due + 5 * MINUTE, start=due - MINUTE)
    assert steps(run) == [(CALENDARS, "queued")] and caught_up(run) == []
    run_all()
    JobClock.objects.update(settled_at=due - MINUTE)
    run = queue.tick(due + late + SECOND)
    assert steps(run) == [(CALENDARS, "queued" if runs else "skipped")]
    assert caught_up(run) == ([CALENDARS] if runs else [])


def test_a_time_that_comes_on_time_runs_whatever_was_missed_before():
    """Three turns of a half-hourly job passed, and the fourth is just due:
    that one is no catch-up, so it can be caught up if it is cut off."""
    turn_on(CALENDARS, schedule="every 30m")
    run = missed(SEVEN + 2 * HOUR + MINUTE)
    assert steps(run) == [(CALENDARS, "queued")] and caught_up(run) == []


def test_the_history_says_which_time_was_let_go(
    monkeypatch, django_capture_on_commit_callbacks
):
    """One run for the return, which did nothing, with a step for each job.
    Three in a row raise no alert, as nothing is wrong with the jobs."""
    sent = []
    monkeypatch.setattr(notify, "send", lambda *words: sent.append(words))
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    setting(CALENDARS, schedule="daily 00:30")
    queue.tick(SEVEN)
    for day in range(4):
        # 23:10, with the next times at midnight and 0:30.
        back = SEVEN + day * DAY + 16 * HOUR + 10 * MINUTE
        with django_capture_on_commit_callbacks(execute=True):
            run = queue.tick(back)
        assert (run.outcome, run.started_at, run.ended_at) == ("skipped", None, back)
    date = "January 8"  # the next times are tomorrow, a Friday
    words = {
        GROUPS: "It was due at 11:00 PM, but Sync couldn't start it then. "
        f"It runs next on Friday, {date} at 12:00 AM.",
        CALENDARS: "It was due at 12:30 AM, but Sync couldn't start it then. "
        f"It runs next on Friday, {date} at 12:30 AM.",
    }
    assert let_go(run) == words
    assert sent == [] and not JobClock.objects.exclude(skips=0).exists()


def test_a_job_that_waits_is_shown_in_the_run_of_those_that_run():
    """One run for each return. Its steps come last."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    setting(CALENDARS, schedule="daily 06:00")
    run = missed(SEVEN + 3.5 * HOUR, start=SEVEN - 2 * HOUR)
    assert steps(run) == [(CALENDARS, "queued"), (GROUPS, "skipped")]
    assert caught_up(run) == [CALENDARS]
    assert [s.asked for s in run.steps.all()] == [True, True]
    run_all()
    run.refresh_from_db()
    assert run.outcome == "succeeded"


def test_a_run_queued_before_an_update_stands_for_the_times_missed():
    """It starts when Sync is back, and its job isn't queued again."""
    turn_on(DOWNLOAD, GROUPS, schedule="every 4h")
    first = tick_from()  # 8:02
    assert queue.settle(SEVEN + 9.5 * HOUR) == []
    assert queue.tick(SEVEN + 9.5 * HOUR) is None
    assert run_all() == [(first.pk, DOWNLOAD), (first.pk, GROUPS)]
    assert queue.tick(SEVEN + 9.5 * HOUR + MINUTE) is None


def test_a_preview_that_waits_stands_for_no_time_missed():
    """It changes nothing, so the job is still caught up."""
    turn_on(CALENDARS, schedule="daily 08:00")
    preview(CALENDARS)
    assert caught_up(missed(SEVEN + 3 * HOUR)) == [CALENDARS]


@pytest.mark.parametrize("end", [crash, stop])
def test_an_interrupted_job_counts_as_missed(end):
    """Each due job of the run that hadn't ended, started or not, by the
    same rule: the calendars' next time is near."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CALENDARS, schedule="daily 08:00")
    setting(CALENDARS, schedule="every 2h")
    tick_from()
    running = run_until(ROSTERS, NOW + HOUR)
    end(running, NOW + 2 * HOUR)
    run = queue.tick(NOW + 2 * HOUR)
    assert steps(run) == [
        (DOWNLOAD, "queued"),
        (ROSTERS, "queued"),
        (CALENDARS, "skipped"),
    ]
    assert caught_up(run) == [ROSTERS]
    assert let_go(run) == {
        CALENDARS: "It was interrupted. It runs next at 10:00 AM.",
    }
    assert queue.tick(NOW + 2 * HOUR) is None


def test_a_job_that_was_interrupted_and_missed_times_too_runs_once():
    """It is one turn, and its history says that it was interrupted."""
    turn_on(CALENDARS, schedule="every 4h")
    tick_from()
    crash(start(), NOW + 10 * HOUR)
    run = queue.tick(NOW + 10 * HOUR)
    assert caught_up(run) == [CALENDARS]
    run_all()
    JobClock.objects.update(interrupted="yes")
    run = queue.tick(NOW + 16 * HOUR)
    assert let_go(run) == {
        CALENDARS: "It was interrupted. It runs next on Tuesday, January 5 at "
        "12:00 AM.",
    }


@pytest.mark.parametrize("how", ["run now", "preview", "cancelled", "stuck", "new"])
def test_an_interruption_that_does_not_count(how):
    """Somebody knows of it; or the job is given another schedule."""
    turn_on(DOWNLOAD, GROUPS, schedule="daily 08:00")
    by_hand = how in ("run now", "preview")
    assert queue.tick(SEVEN + HOUR if by_hand else SEVEN) is None
    if how == "run now":
        queue.run_now(GROUPS, "pat@example.org", NOW)
    elif how == "preview":
        preview(GROUPS)
    else:
        assert queue.tick(SEVEN + HOUR) is not None
    step = run_until(GROUPS, NOW + HOUR)
    if how == "cancelled":
        queue.cancel(step.run, "sam@example.org", NOW + HOUR)
    elif how == "stuck":
        queue.stick(step, State.INTERRUPTED, NOW + HOUR)
    crash(step, NOW + HOUR)
    if how == "new":
        assert JobClock.objects.get().interrupted == "yes"
        setting(GROUPS, schedule="daily 06:00")
    assert queue.tick(NOW + HOUR) is None
    assert JobClock.objects.get().interrupted == "no"


def test_the_jobs_behind_a_stuck_step_were_interrupted():
    """When a drain can't stop the step, those that waited end with it. They
    count, and so the next start catches them up, without the stuck one."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, schedule="daily 08:00")
    tick_from()
    step = run_until(GROUPS, NOW + HOUR)
    queue.stick(step, State.INTERRUPTED, NOW + HOUR)
    crash(step, NOW + HOUR)
    run = queue.tick(NOW + HOUR)
    assert steps(run) == [(DOWNLOAD, "queued"), (ROSTERS, "queued")]


def test_a_catch_up_behind_a_stuck_one_is_kept():
    """The stuck step still counts as running when Sync ends, before the next
    one starts. Or that one's catch-up would be used up by what it never
    touched."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, schedule="daily 08:00")
    now = SEVEN + 3 * HOUR
    assert caught_up(missed(now)) == [GROUPS, ROSTERS]
    step = run_until(GROUPS, now)
    queue.stick(step, State.TIMED_OUT, now)
    crash(step, now)
    run = queue.tick(now)
    assert steps(run) == [(DOWNLOAD, "queued"), (ROSTERS, "queued")]
    assert caught_up(run) == [ROSTERS]


def test_a_cancel_counts_whatever_the_caller_still_holds():
    """The person's request came after the step was read, as it does when a
    page saves it while the scheduler holds the step."""
    turn_on(DOWNLOAD, GROUPS, schedule="daily 08:00")
    run = tick_from()
    step = start()
    assert step.run.cancel_at is None
    queue.cancel(Run.objects.get(pk=run.pk), "sam@example.org", NOW)
    finish(step, State.INTERRUPTED)
    assert JobClock.objects.get().interrupted == "no"
    assert queue.tick(NOW + HOUR) is None


def test_a_job_that_starts_has_nothing_to_catch_up():
    """As when a person was quicker."""
    turn_on(CALENDARS, schedule="daily 08:00")
    tick_from()
    crash(start(), NOW + HOUR)
    queue.run_now(CALENDARS, "pat@example.org", NOW + HOUR)
    run_all()
    assert queue.tick(NOW + HOUR) is None


@pytest.mark.parametrize("end", [crash, stop])
@pytest.mark.parametrize("culprit", [CALENDARS, GROUPS, DOWNLOAD])
def test_a_job_that_always_ends_sync_is_caught_up_once_a_day(culprit, end):
    """No loop: of ten starts a minute apart, each with the step still
    running, only the first catches it up. Or a job that brings the server
    down would do it all day, and send its mail each time."""
    job = CALENDARS if culprit == CALENDARS else GROUPS
    turn_on(DOWNLOAD, job, schedule="daily 08:00")
    queue.tick(SEVEN)
    mine = Step.objects.filter(module=job.module).exclude(state="skipped")
    for day in range(2):
        now = SEVEN + HOUR + day * DAY
        for _ in range(10):
            queue.tick(now)
            step = run_until(culprit, now)
            now += MINUTE
            if step is not None:
                end(step, now)
        marks = list(mine.order_by("id").values_list("catch_up", flat=True))
        assert marks == [False, True] * (day + 1)
    last = Run.objects.latest("id")
    assert let_go(last) == {
        job: "Its catch-up run was interrupted. It runs next on Wednesday, "
        "January 6 at 8:00 AM.",
    }


def test_a_job_behind_one_that_always_ends_sync_still_runs():
    """No starving: nearly every job needs the same download, which had
    already succeeded."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, schedule="daily 08:00")
    queue.tick(SEVEN)
    now = SEVEN + HOUR
    for turn in range(2):
        run = queue.tick(now)
        assert caught_up(run) == ([GROUPS, ROSTERS] if turn else [])
        step = run_until(GROUPS, now)
        now += MINUTE
        crash(step, now)
    third = queue.tick(now)
    assert steps(third) == [
        (DOWNLOAD, "queued"),
        (ROSTERS, "queued"),
        (GROUPS, "skipped"),
    ]
    assert caught_up(third) == [ROSTERS]
    assert [key for _, key in run_all()] == [DOWNLOAD, ROSTERS]
    assert queue.tick(now + MINUTE) is None


@pytest.mark.parametrize("when", ["in the download", "between two steps"])
def test_all_catch_ups_are_used_up_by_what_they_share(when):
    """The download that always ends Sync, or an end with no step running:
    nothing would change, so the run could be cut off for ever."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, schedule="daily 08:00")
    queue.tick(SEVEN)
    now = SEVEN + HOUR
    for _ in range(2):
        run = queue.tick(now)
        step = run_until(DOWNLOAD, now)
        now += MINUTE
        if when == "between two steps":
            finish(step, now=now)
            assert queue.settle(now) == []
        else:
            crash(step, now)
        run.refresh_from_db()
        assert (run.outcome, run.ended_at) == ("interrupted", now)
    assert steps(queue.tick(now)) == [(GROUPS, "skipped"), (ROSTERS, "skipped")]


def test_producers_of_producers_count_too(settings, monkeypatch):
    """The labels need the names, and only those the download that was cut
    off."""
    chained = install_chain(settings)
    needs = {chained[1]: [DOWNLOAD], chained[2]: [chained[1]]}
    monkeypatch.setattr(graph, "producers", lambda key: needs.get(key, []))
    setting(chained[2], schedule="daily 08:00")
    tick_from()
    for _ in range(2):
        crash(start(), NOW + HOUR)
        last = queue.tick(NOW + HOUR)
    assert steps(last) == [(chained[2], "skipped")]


@pytest.mark.parametrize(
    ("late", "due", "again"),
    [(GROUPS, ROSTERS, [ROSTERS]), (ROSTERS, GROUPS, [GROUPS, ROSTERS])],
)
def test_the_mark_is_on_the_job_and_not_on_its_run(late, due, again):
    """A run holds a job that missed a time and one that is due just then,
    and is cut off in the step of the groups. If that was the catch-up, it
    is used up. If not, both can still be caught up."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    setting(late, schedule="daily 07:30")
    setting(due, schedule="daily 09:00")
    now = SEVEN + 2 * HOUR
    run = missed(now)
    assert caught_up(run) == [late]
    assert len(steps(run)) == 3
    crash(run_until(GROUPS, now), now)
    assert caught_up(queue.tick(now)) == again


def test_two_steps_cut_off_at_once_are_both_noted():
    """With a second slot. Each used up its catch-up, wherever the other's
    end is recorded first; the one that waited keeps it."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CONTACTS, schedule="daily 08:00")
    missed(SEVEN + 3 * HOUR)
    finish(start(2))
    assert [queue.key_of(start(2)) for _ in range(2)] == [GROUPS, ROSTERS]
    assert len(queue.settle(NOW)) == 2
    noted = {c.module: c.interrupted for c in JobClock.objects.all()}
    assert noted == {
        "google-groups": "used_up",
        "rosters": "used_up",
        "constant-contact": "yes",
    }


def test_a_catch_up_still_queued_at_a_restart_runs_then():
    """It hasn't begun, so nothing cut it off. It has its mark, and so is
    used up if it is cut off now."""
    turn_on(CALENDARS, schedule="daily 08:00")
    now = SEVEN + 3 * HOUR
    run = missed(now)
    for _ in range(3):
        assert queue.settle(now) == [] and queue.tick(now) is None
    step = start()
    assert (step.run_id, step.catch_up) == (run.pk, True)
    crash(step, now)
    assert list(let_go(queue.tick(now))) == [CALENDARS]


def test_a_time_missed_after_a_used_up_catch_up_counts_by_itself():
    """Sync stays down over the next one. And one on time simply runs."""
    turn_on(CALENDARS, schedule="daily 08:00")
    queue.tick(SEVEN)
    JobClock.objects.update(interrupted="used_up")
    assert caught_up(queue.tick(SEVEN + 3 * HOUR)) == [CALENDARS]
    run_all()
    JobClock.objects.update(interrupted="used_up")
    run = queue.tick(SEVEN + DAY + HOUR)
    assert steps(run) == [(CALENDARS, "queued")] and caught_up(run) == []


def test_an_interruption_outlasts_a_clock_put_back_or_an_unknown_zone():
    """By a little, no time runs twice for it; by much, the job counts from
    the new time, but it was still cut off."""
    turn_on(CALENDARS, schedule="daily 08:00")
    tick_from()
    crash(start(), NOW + HOUR)
    before = JobClock.objects.values().get()
    CoreSettings.objects.update(timezone="Mars/Olympus")
    assert queue.tick(NOW + HOUR) is None
    assert JobClock.objects.values().get() == before
    CoreSettings.objects.update(timezone="America/New_York")
    assert caught_up(queue.tick(NOW + 30 * MINUTE)) == [CALENDARS]
    assert JobClock.objects.get().settled_at == NOW + HOUR
    crash(start(), NOW + HOUR)
    JobClock.objects.update(interrupted="yes")
    assert caught_up(queue.tick(NOW - 300 * DAY)) == [CALENDARS]
    assert JobClock.objects.get().settled_at == NOW - 300 * DAY


def test_a_tick_that_fails_midway_leaves_no_half_of_a_catch_up(monkeypatch):
    """Neither the run nor its mark nor a settled clock."""
    turn_on(DOWNLOAD, GROUPS, schedule="daily 08:00")
    queue.tick(SEVEN)
    JobClock.objects.update(interrupted="yes")
    before = JobClock.objects.values().get()
    with monkeypatch.context() as patch:
        patch.setattr(queue, "end_if_done", lambda run, now: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            queue.tick(SEVEN + 3 * HOUR)
    assert not Run.objects.exists() and not Step.objects.exists()
    assert JobClock.objects.values().get() == before
    assert caught_up(queue.tick(SEVEN + 3 * HOUR)) == [GROUPS]


def flushing():
    """How far this connection's commits wait for the disk: 2 is FULL."""
    with connection.cursor() as cursor:
        return cursor.execute("PRAGMA synchronous").fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_a_catch_up_and_a_start_are_on_the_disk_at_once(monkeypatch):
    """A power cut can undo Sync's usual commits. Undone, a catch-up that
    brought the server down would be made again, and a step that did would
    be found still queued: both for ever. Other commits are as they were,
    also after a tick that failed."""
    turn_on(CALENDARS, schedule="daily 08:00")
    queue.tick(SEVEN)
    JobClock.objects.update(interrupted="yes")
    seen = []

    def watched(name):
        """Note the setting as this function of the queue is called."""
        real = getattr(queue, name)
        monkeypatch.setattr(
            queue,
            name,
            lambda *a, **k: seen.append((name, flushing())) or real(*a, **k),
        )

    for name in ("end_if_done", "start", "note_interruption"):
        watched(name)
    queue.tick(SEVEN + 3 * HOUR)
    assert flushing() == 1
    step = start()
    assert flushing() == 1
    crash(step, NOW)
    assert seen[:3] == [("end_if_done", 2), ("start", 2), ("note_interruption", 1)]
    monkeypatch.setattr(queue, "due_jobs", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        queue.tick(NOW)
    assert flushing() == 1


@pytest.mark.django_db(transaction=True)
def test_a_tick_inside_another_transaction_is_refused():
    """That one's commit would not wait for the disk."""
    with transaction.atomic(), pytest.raises(RuntimeError, match="durable"):
        queue.tick(NOW)


# ---- After a restart ---------------------------------------------------------


def test_settling_ends_what_the_last_container_left():
    """Each step that was running, in any kind of run, and the later ones of
    its run, with a Preview's document. Runs that had not started stay, a
    Preview as well. A second time there is nothing to do."""
    turn_on(*EVERY)
    run = tick_from()
    download = start()
    stuck = planted(ROSTERS, stuck=True, reason="Too slow.")
    shown, tried = preview(CALENDARS), preview(GROUPS)
    Run.objects.filter(pk=shown.pk).update(started_at=NOW)
    Step.objects.filter(run=run, module="calendars").update(state="succeeded")
    waits = queue.run_now(CALENDARS, "pat@example.org", NOW)
    assert [step.pk for step in queue.settle(NOW)] == [download.pk, stuck.pk]
    assert dict(steps(run)) == {
        DOWNLOAD: "interrupted",
        GROUPS: "interrupted",
        ROSTERS: "interrupted",
        CALENDARS: "succeeded",
        CONTACTS: "interrupted",
        REPORT: "interrupted",
    }
    assert "may have finished" in step_of(run, DOWNLOAD).reason
    assert step_of(run, GROUPS).reason == "Not started."
    stuck.refresh_from_db()
    assert (stuck.state, stuck.stuck, stuck.reason) == (
        "interrupted",
        False,
        "Too slow.",
    )
    assert steps(shown) == [(CALENDARS, "interrupted")]
    assert [each.run for each in PreviewDocument.objects.all()] == [tried]
    assert steps(tried) == [(DOWNLOAD, "queued"), (GROUPS, "queued")]
    queue.cancel(tried, "pat@example.org", NOW)
    for ended in (run, stuck.run, shown):
        ended.refresh_from_db()
        assert (ended.outcome, ended.ended_at) == ("interrupted", NOW)
    assert steps(waits) == [(CALENDARS, "queued")]
    assert queue.settle(NOW) == []
    assert run_all() == [(waits.pk, CALENDARS)]


def test_settling_that_fails_changes_nothing(monkeypatch):
    """It is one transaction, so the caller can simply try again."""
    turn_on(DOWNLOAD, GROUPS)
    run = tick_from()
    start()
    shown = preview(GROUPS)
    Run.objects.filter(pk=shown.pk).update(started_at=NOW)
    real = queue.end_if_done

    def fails_late(run, now):
        """Fail for the Preview, which comes after the running step."""
        return 1 / 0 if run.kind == Kind.PREVIEW else real(run, now)

    with monkeypatch.context() as patch:
        patch.setattr(queue, "end_if_done", fails_late)
        with pytest.raises(ZeroDivisionError):
            queue.settle(NOW)
    assert steps(run) == [(DOWNLOAD, "running"), (GROUPS, "queued")]
    assert JobClock.objects.get().interrupted == "no"
    assert len(queue.settle(NOW)) == 1


# ---- Overlaps ----------------------------------------------------------------


def test_a_due_job_still_running_is_skipped_with_its_reason(
    caplog, django_capture_on_commit_callbacks
):
    """The queue decides, before the unique index could refuse; the other
    jobs of the run go on."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    first = tick_from()
    finish(start())
    assert queue.key_of(start()) == GROUPS
    finish(step_of(first, GROUPS))
    running = start()
    with (
        caplog.at_level(logging.WARNING, logger=queue.__name__),
        django_capture_on_commit_callbacks(execute=True),
    ):
        second = queue.tick(NOW + 2 * HOUR)
    assert steps(second) == [
        (DOWNLOAD, "queued"),
        (GROUPS, "queued"),
        (ROSTERS, "skipped"),
    ]
    reason = f"Ministry rosters sync was still running in run {first.pk}."
    assert step_of(second, ROSTERS).reason == reason
    assert caplog.messages == [f"Skipped: {reason}"]
    finish(running)
    run_all()
    second.refresh_from_db()
    assert second.outcome == "succeeded"


def test_a_due_job_still_waiting_is_not_queued_again():
    """Or a busy server's queue would grow without end."""
    turn_on(CALENDARS)
    first = tick_from()
    second = queue.tick(NOW + 2 * HOUR)
    assert steps(second) == [(CALENDARS, "skipped")]
    assert step_of(second, CALENDARS).reason == (
        f"Calendars sync was still waiting to start in run {first.pk}."
    )
    # To a person who asks just now, it is.
    with pytest.raises(Refused, match="Calendars sync is still waiting to start"):
        queue.run_now(CALENDARS, "pat@example.org", NOW + 2 * HOUR)
    assert (second.outcome, second.ended_at, second.started_at) == (
        "skipped",
        NOW + 2 * HOUR,
        None,
    )


def test_rosters_due_at_0205_wait_for_the_0200_download():
    """Groups are due at 2:00 and rosters at 2:05, daily, while the 2:00
    download still runs. Skipped, the rosters would lose the whole day."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    setting(GROUPS, schedule="daily 02:00")
    setting(ROSTERS, schedule="daily 02:05")
    two = datetime(2027, 1, 5, 7, tzinfo=UTC)  # 2:00 in New York
    queue.tick(NOW)
    groups = queue.tick(two)
    download = start(2, two)
    rosters = queue.tick(two + 5 * MINUTE)
    assert steps(rosters) == [(DOWNLOAD, "queued"), (ROSTERS, "queued")]
    # It waits for the other download, also with a slot free.
    assert start(2, two + 5 * MINUTE) is None
    assert queue.line(rosters, 2).reasons[step_of(rosters, DOWNLOAD).pk] == (
        f"Waits for ParishSoft download in run {groups.pk} to finish."
    )
    finish(download)
    assert run_all() == [
        (groups.pk, GROUPS),
        (rosters.pk, DOWNLOAD),
        (rosters.pk, ROSTERS),
    ]


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_a_slow_producer_neither_grows_the_queue_nor_starves_anyone(limit):
    """Two days of ticks, with jobs due far more often than the 77-minute
    download allows. Each job that is due has at most one step active, and
    the download at most one for each of those."""
    consumers = [GROUPS, ROSTERS, CONTACTS, REPORT]
    turn_on(DOWNLOAD, *consumers)
    for key, often in zip(consumers, ("5m", "7m", "30m", "1h"), strict=True):
        setting(key, schedule=f"every {often}")
    done = dict.fromkeys(consumers, 0)
    for minutes in range(0, 48 * 60, 5):
        now = NOW + minutes * MINUTE
        for step in queue.running_steps():
            key = queue.key_of(step)
            if now - step.started_at >= (77 if key == DOWNLOAD else 4) * MINUTE:
                finish(step, now=now)
                if key != DOWNLOAD:
                    done[key] += 1
        queue.tick(now)
        while start(limit, now) is not None:
            pass
        active = [queue.key_of(s) for s in Step.objects.filter(state__in=ACTIVE)]
        assert all(active.count(key) <= 1 for key in consumers)
        assert active.count(DOWNLOAD) <= len(consumers)
        assert Run.objects.filter(ended_at=None).count() <= len(consumers)
    assert min(done.values()) >= 8


def test_a_stuck_producer_skips_its_consumers():
    """What can't be stopped may never end, so nothing waits for it, whether
    it was stuck as the run was made or after."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS)
    waiting = queue.run_now(ROSTERS, "pat@example.org", NOW)
    stuck = planted(DOWNLOAD, stuck=True)
    run = tick_from()
    reason = (
        f"ParishSoft download could not be stopped in run {stuck.run_id} and "
        "may still be running."
    )
    assert steps(run)[:2] == [(DOWNLOAD, "skipped"), (GROUPS, "skipped")]
    assert step_of(run, GROUPS).reason == reason
    assert start() is None
    assert step_of(waiting, ROSTERS).reason == reason


def test_a_producer_that_only_waits_elsewhere_is_no_obstacle():
    """This run needs data of its own."""
    turn_on(DOWNLOAD, GROUPS)
    first = queue.add(Kind.MANUAL, [CONTACTS], graph.plan([CONTACTS]), NOW)
    second = tick_from()
    assert steps(second) == [(DOWNLOAD, "queued"), (GROUPS, "queued")]
    turn_on(DOWNLOAD, GROUPS, CONTACTS)
    assert run_all() == [
        (first.pk, DOWNLOAD),
        (first.pk, CONTACTS),
        (second.pk, DOWNLOAD),
        (second.pk, GROUPS),
    ]


def test_a_producer_nobody_wants_any_more_is_left_out():
    """Its one consumer is skipped, so it would work for nothing."""
    turn_on(DOWNLOAD, GROUPS)
    tick_from()
    second = queue.tick(NOW + 2 * HOUR)
    assert steps(second) == [(GROUPS, "skipped")]


def test_a_consumer_whose_producer_is_off_is_skipped():
    """Off means off: it may not be set up yet."""
    turn_on(GROUPS)
    run = tick_from()
    assert steps(run) == [(DOWNLOAD, "skipped"), (GROUPS, "skipped")]
    assert step_of(run, GROUPS).reason == "ParishSoft download is off."


def test_three_skips_in_a_row_raise_one_alert(
    caplog, django_capture_on_commit_callbacks
):
    """At the third, and not again at the fourth; a start ends the row."""
    turn_on(CALENDARS)
    tick_from()
    alert = "notification: Calendars sync was skipped 3 times in a row"
    with caplog.at_level(logging.WARNING):
        for hours, sent in ((2, 0), (3, 0), (4, 1), (5, 1)):
            with django_capture_on_commit_callbacks(execute=True):
                queue.tick(NOW + hours * HOUR)
            assert sum(alert in line for line in caplog.messages) == sent
    assert JobClock.objects.get().skips == 4
    start()
    assert JobClock.objects.get().skips == 0


def test_a_job_too_slow_for_its_schedule_raises_one_alert_a_day(
    monkeypatch, django_capture_on_commit_callbacks
):
    """Due every 5 minutes and taking 20, it is skipped three turns in four,
    and would alert 72 times a day. Neither its starts nor a changed schedule
    bring the next alert forward, which says how many skips it stands for."""
    sent = []
    monkeypatch.setattr(notify, "send", lambda level, *words: sent.append(words))
    turn_on(CALENDARS, schedule="every 5m")
    alerts, skipped = [], 0
    for minutes in range(0, 3 * 24 * 60, 5):
        now = NOW + minutes * MINUTE
        if minutes == 12 * 60:
            setting(CALENDARS, schedule="every 4m")
        for step in queue.running_steps():
            if now - step.started_at >= 20 * MINUTE:
                finish(step, now=now)
        with django_capture_on_commit_callbacks(execute=True):
            run = queue.tick(now)
        start(now=now)
        if run is not None:
            run.refresh_from_db()
            skipped += run.outcome == "skipped"
        if len(sent) > len(alerts):
            alerts.append((now, skipped))
    assert len(alerts) == len(sent) == 3
    for (before, _), (after, _) in pairwise(alerts):
        assert after - before >= 24 * HOUR
    assert "since the last alert" not in sent[0][1]
    since = alerts[1][1] - alerts[0][1]
    assert since > 200
    assert sent[1][1].endswith(f"It was skipped {since} times since the last alert.")


def test_another_schedule_starts_the_row_of_skips_afresh(
    django_capture_on_commit_callbacks,
):
    """Two skips under the old one and one under the new make no three."""
    turn_on(CALENDARS)
    tick_from()
    for hours in (2, 3):
        queue.tick(NOW + hours * HOUR)
    assert JobClock.objects.get().skips == 2
    setting(CALENDARS, schedule="every 30m")
    queue.tick(NOW + 4 * HOUR)
    assert JobClock.objects.get().skips == 0
    queue.tick(NOW + 5 * HOUR)
    clock = JobClock.objects.get()
    assert (clock.skips, clock.unreported, clock.alerted_at) == (1, 3, None)


@pytest.mark.django_db(transaction=True)
def test_a_failing_alert_changes_nothing_that_was_stored(monkeypatch):
    """The step that the same call marks running must come back, or nobody
    would start it and its row would hold the job."""

    def broken(*args):
        """A notification that can't be sent."""
        raise RuntimeError("no network")

    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    tick_from()
    JobClock.objects.update(skips=2)
    ModuleState.objects.filter(module="google-groups").update(enabled=False)
    finish(start())
    called = []
    monkeypatch.setattr(notify, "send", lambda *args: called.append(1) or broken())
    step = start()
    assert called and queue.key_of(step) == CALENDARS
    step.refresh_from_db()
    assert step.state == "running"


def test_a_clock_put_back_does_not_hold_alerts_up(django_capture_on_commit_callbacks):
    """The last alert is then far ahead, and would count as recent for as
    long as the clock was wrong."""
    turn_on(CALENDARS)
    tick_from()
    for ahead, alerts in ((23 * HOUR, 0), (300 * 24 * HOUR, 1)):
        now = NOW + 2 * HOUR if not alerts else NOW + 3 * HOUR
        JobClock.objects.update(skips=2, alerted_at=now + ahead)
        with django_capture_on_commit_callbacks(execute=True):
            queue.tick(now)
        assert (JobClock.objects.get().alerted_at == now) == bool(alerts)


@pytest.mark.django_db(transaction=True)
def test_a_skip_that_can_not_be_logged_changes_nothing(monkeypatch):
    """The caller goes on, and what else waited for the commit is done."""
    sent = []
    monkeypatch.setattr(notify, "send", lambda *words: sent.append(words))
    monkeypatch.setattr(queue, "log_skip", lambda step, reason: 1 / 0)
    turn_on(CALENDARS)
    tick_from()
    JobClock.objects.update(skips=2)
    assert queue.tick(NOW + 2 * HOUR).outcome == "skipped"
    assert len(sent) == 1


@pytest.mark.django_db(transaction=True)
def test_a_skip_rolled_back_is_neither_logged_nor_sent(monkeypatch, caplog):
    """A record of it would be false. The turn isn't lost either: the clock
    goes back too, and the next tick finds the job due."""
    turn_on(CALENDARS)
    tick_from()
    JobClock.objects.update(skips=2)
    before = JobClock.objects.values().get()
    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        patch.setattr(queue, "end_if_done", lambda run, now: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            queue.tick(NOW + 2 * HOUR)
    assert caplog.messages == []
    assert JobClock.objects.values().get() == before
    assert Run.objects.count() == 1
    with caplog.at_level(logging.WARNING):
        assert queue.tick(NOW + 2 * HOUR).outcome == "skipped"
    assert len(caplog.messages) == 2


def test_a_tick_that_fails_settles_nothing(monkeypatch):
    """The jobs are still due at the next one."""
    turn_on(CALENDARS)
    queue.tick(NOW)
    with monkeypatch.context() as patch:
        patch.setattr(queue, "add", lambda *args, **kwargs: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            queue.tick(NOW + HOUR)
    assert JobClock.objects.get().settled_at == NOW
    assert queue.tick(NOW + HOUR) is not None


# Unknown, a folder of the zone data, too long (an OSError) and a ValueError.
@pytest.mark.parametrize("name", ["Mars/Olympus", "America", "x" * 300, "../UTC"])
def test_an_unknown_time_zone_makes_nothing_due_and_says_so_once(
    name, monkeypatch, django_capture_on_commit_callbacks
):
    """Neither an exception at every tick nor runs at the wrong times. Once a
    zone is chosen, the time missed runs once; Run now works throughout."""
    sent = []
    monkeypatch.setattr(notify, "send", lambda *words: sent.append(words))
    monkeypatch.setattr(queue, "_reported_zone", None)
    turn_on(CALENDARS, GROUPS, DOWNLOAD)
    queue.tick(NOW)
    CoreSettings.objects.update(timezone=name)
    with django_capture_on_commit_callbacks(execute=True):
        for hours in (1, 2, 3):
            assert queue.tick(NOW + hours * HOUR) is None
    ((level, subject, body),) = sent
    assert (level, subject) == (logging.ERROR, "No scheduled job can run")
    assert repr(name) in body
    assert not Run.objects.exists()
    queue.run_now(GROUPS, "pat@example.org", NOW)
    CoreSettings.objects.update(timezone="America/Chicago")
    run = queue.tick(NOW + 3 * HOUR)
    assert steps(run) == [(GROUPS, "skipped"), (CALENDARS, "queued")]
    # If it happens again, it is said again.
    CoreSettings.objects.update(timezone=name)
    with django_capture_on_commit_callbacks(execute=True):
        queue.tick(NOW + 4 * HOUR)
    assert len(sent) == 2


def test_a_job_turned_on_again_without_a_time_zone_missed_nothing():
    """Only the time of the job that stayed on was missed."""
    turn_on(CALENDARS, CONTACTS, schedule="daily 07:00")
    queue.tick(NOW)
    CoreSettings.objects.update(timezone="Mars/Olympus")
    day = timedelta(days=1)
    for minutes, on in enumerate(([CONTACTS], [CALENDARS, CONTACTS])):
        turn_on(*on, schedule="daily 07:00")
        assert queue.tick(NOW + day + minutes * MINUTE) is None
    CoreSettings.objects.update(timezone="America/New_York")
    run = queue.tick(NOW + day + HOUR)
    assert [key for key, _ in steps(run)] == [DOWNLOAD, CONTACTS]


def test_a_producer_that_keeps_failing_counts_for_its_consumers():
    """A skip is a skip, whatever made it. The producer itself is never due,
    and a person's run is no turn."""
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW)
    for hours in (1, 2):
        queue.tick(NOW + hours * HOUR)
        finish(start(), State.FAILED, reason="The key was refused.")
    queue.run_now(GROUPS, "pat@example.org", NOW)
    finish(start(), State.FAILED)
    assert JobClock.objects.get(module="google-groups").skips == 2
    assert not JobClock.objects.filter(module="parishsoft").exists()


# ---- Run now and Preview -----------------------------------------------------


def test_run_now_queues_one_job_with_its_producers():
    """By the person who asked."""
    turn_on(DOWNLOAD, GROUPS)
    run = queue.run_now(GROUPS, "pat@example.org", NOW)
    assert (run.kind, run.actor) == ("manual", "pat@example.org")
    assert steps(run) == [(DOWNLOAD, "queued"), (GROUPS, "queued")]


@pytest.mark.parametrize(
    ("key", "code", "words"),
    [
        (JobKey("gone", "sync"), "unknown", "no such job"),
        (ROSTERS, "off", "Ministry rosters sync is off"),
        (CALENDARS, "blocked", "still running in run"),
        (GROUPS, "blocked", "still waiting to start in run"),
        (DOWNLOAD, "blocked", "ParishSoft download is still running"),
    ],
)
def test_run_now_is_refused_with_its_reason(key, code, words):
    """And leaves no run behind."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS, CONTACTS)
    queue.run_now(CALENDARS, "pat@example.org", NOW)
    queue.run_now(GROUPS, "pat@example.org", NOW)
    start(limit=2)
    start(limit=2)
    with pytest.raises(Refused, match=words) as raised:
        queue.run_now(key, "pat@example.org", NOW)
    assert raised.value.code == code
    assert Run.objects.count() == 2


def test_run_now_waits_for_a_producer_that_is_running():
    """As a scheduled run does, rather than send the person away."""
    turn_on(DOWNLOAD, GROUPS, CONTACTS)
    queue.run_now(GROUPS, "pat@example.org", NOW)
    start()
    run = queue.run_now(CONTACTS, "pat@example.org", NOW)
    assert steps(run) == [(DOWNLOAD, "queued"), (CONTACTS, "queued")]


def test_a_producer_runs_alone_only_when_a_person_asks():
    """It has no schedule of its own, not even one saved by mistake."""
    turn_on(DOWNLOAD)
    setting(DOWNLOAD, schedule="every 1h")
    assert tick_from() is None
    assert not JobClock.objects.exists()
    run = queue.run_now(DOWNLOAD, "pat@example.org", NOW)
    assert steps(run) == [(DOWNLOAD, "queued")]


def preview(key):
    """Queue a Preview of a module's settings."""
    run = queue.add(Kind.PREVIEW, [key], graph.plan([key]), NOW, actor="pat")
    PreviewDocument.objects.create(run=run, module=key.module, document={"rules": []})
    return run


def test_a_preview_takes_turns_with_its_module():
    """It is queued beside the job's own run, and neither runs while the other
    does, with slots free. It runs for a module that is off too."""
    turn_on(DOWNLOAD, GROUPS)
    first = preview(GROUPS)
    real = queue.run_now(GROUPS, "pat@example.org", NOW)
    second = preview(GROUPS)
    assert (start(3).run_id, start(3)) == (first.pk, None)
    waits = queue.line(real, 3).reasons[step_of(real, DOWNLOAD).pk]
    assert waits == (
        f"Waits for ParishSoft download in run {first.pk}, a Preview, to finish."
    )
    finish(step_of(first, DOWNLOAD))
    assert [(s.run_id, queue.key_of(s)) for s in (start(3), start(3))] == [
        (first.pk, GROUPS),
        (real.pk, DOWNLOAD),
    ]
    finish(step_of(real, DOWNLOAD))
    assert (start(3).run_id, start(3)) == (second.pk, None)
    waits = queue.line(real, 3).reasons[step_of(real, GROUPS).pk]
    assert waits.startswith("Waits for Google Groups sync in run ")
    finish(step_of(first, GROUPS))
    assert queue.key_of(start(3)) == GROUPS
    finish(step_of(second, DOWNLOAD))
    assert start(3) is None
    waits = queue.line(second, 3).reasons[step_of(second, GROUPS).pk]
    assert waits == f"Waits for Google Groups sync in run {real.pk} to finish."
    turn_on()
    off = preview(ROSTERS)
    assert step_of(off, ROSTERS).state == "queued"
    assert start(3).run_id == off.pk


def test_two_jobs_of_one_module_take_turns():
    """In one run and with slots free; what is behind them goes ahead."""
    turn_on(*EVERY)
    first = queue.run_now(CONTACTS, PAT, NOW)
    finish(start(3))
    assert queue.key_of(start(3)) == CONTACTS
    second = queue.run_now(REPORT, PAT, NOW)
    finish(start(3))
    queue.run_now(CALENDARS, PAT, NOW)
    assert queue.key_of(start(3)) == CALENDARS
    assert start(3) is None
    assert queue.line(second, 3).reasons == {
        step_of(second, REPORT).pk: (
            f"Waits for Constant Contact sync in run {first.pk} to finish."
        )
    }
    finish(step_of(first, CONTACTS))
    assert queue.key_of(start(3)) == REPORT


def test_beside_a_stuck_job_its_modules_others_are_skipped():
    """A Preview's step too: waiting may have no end. A person who asks is told
    at once."""
    turn_on(*EVERY)
    waiting = queue.run_now(REPORT, PAT, NOW)
    finish(start())
    stuck = planted(CONTACTS, stuck=True)
    tried = preview(CONTACTS)
    assert queue.key_of(start(3)) == DOWNLOAD
    finish(step_of(tried, DOWNLOAD))
    assert start(3) is None
    words = f"Constant Contact sync could not be stopped in run {stuck.run_id} and"
    for run, key in ((waiting, REPORT), (tried, CONTACTS)):
        assert step_of(run, key).state == "skipped"
        assert step_of(run, key).reason.startswith(words)
    with pytest.raises(Refused, match=words):
        queue.run_now(REPORT, PAT, NOW)
    planted(ROSTERS, kind=Kind.PREVIEW, stuck=True)
    queue.run_now(ROSTERS, PAT, NOW)
    finish(start(3))
    assert queue.key_of(start(3)) == ROSTERS


def test_data_is_made_only_when_there_is_room(monkeypatch, tmp_path):
    """Two runs hold theirs, and a third full one would not fit: it waits with
    a slot free, others go ahead, and it starts as one of them ends."""
    monkeypatch.setattr(datasets, "ROOT", tmp_path)
    monkeypatch.setattr(datasets, "MAX_DATASET", 1000)
    monkeypatch.setattr(datasets, "MAX_IN_ALL", 3000)
    monkeypatch.setattr(datasets, "LOOK_EVERY", 100)
    turn_on(*EVERY)
    runs = [queue.run_now(key, PAT, NOW) for key in (GROUPS, ROSTERS, CONTACTS)]
    queue.run_now(CALENDARS, PAT, NOW)
    for run in runs[:2]:
        assert start(3).run_id == run.pk
        place = datasets.directory(run.pk)
        place.mkdir(parents=True)
        (place / "parishsoft.core.jsonl").write_bytes(b"x" * 951)
        finish(step_of(run, DOWNLOAD))
        assert start(3).run_id == run.pk
    assert queue.key_of(start(3)) == CALENDARS
    waits = queue.line(runs[2], 4).reasons[step_of(runs[2], DOWNLOAD).pk]
    assert waits == (
        "Waits until other runs have ended: their data takes the room that it needs."
    )
    assert start(4) is None
    (datasets.directory(runs[1].pk) / "parishsoft.core.jsonl").write_bytes(b"x" * 949)
    assert start(4).run_id == runs[2].pk


@pytest.mark.parametrize("kind", [Kind.MANUAL, Kind.PREVIEW])
def test_a_producer_that_runs_counts_with_the_most_it_may_write(settings, kind):
    """It has written nothing yet. A job that makes no data doesn't count."""
    download, names, labels = install_chain(settings)
    step = planted(names, State.QUEUED)
    assert queue.no_room(step, [planted(labels)]) is None
    hold = queue.no_room(step, [planted(download, kind=kind)])
    assert hold.reason.startswith("Waits until other runs have ended")
    assert (hold.final, hold.by_preview) == (False, kind == Kind.PREVIEW)


def test_room_is_kept_for_each_dataset_of_a_producer(settings, monkeypatch, tmp_path):
    """Two full ones don't fit beside the margin, and one does."""
    monkeypatch.setattr(datasets, "ROOT", tmp_path)
    _, names, labels = install_chain(settings, middle="PAIR")
    step = planted(names, State.QUEUED)
    assert queue.no_room(step, [planted(labels)]) is not None
    assert queue.no_room(step, []) is None


def test_while_nothing_runs_nobody_waits_for_room(monkeypatch, tmp_path):
    """Nothing would ever make room. The producers that run count with the most
    they may write, and the one that asks doesn't count itself. A stuck step
    is no step that runs, as it may never end."""
    planted(CONTACTS, stuck=True)
    monkeypatch.setattr(datasets, "ROOT", tmp_path)
    monkeypatch.setattr(datasets, "MAX_IN_ALL", datasets.MAX_DATASET)
    turn_on(*EVERY)
    queue.run_now(GROUPS, PAT, NOW)
    other = planted(CALENDARS)
    assert start(3) is None
    finish(other)
    assert queue.key_of(start(3)) == DOWNLOAD


def test_a_preview_starts_without_ending_a_row_of_skips():
    """It is no turn of the job."""
    turn_on(CALENDARS)
    tick_from()
    queue.tick(NOW + 2 * HOUR)
    Step.objects.filter(state=State.QUEUED).update(state=State.CANCELLED)
    preview(CALENDARS)
    assert start().preview
    assert JobClock.objects.get().skips == 1


def test_a_previews_document_goes_when_its_run_ends():
    """Its own module reads the document, and its producers a revision."""
    storage.newest("parishsoft")
    storage.newest("google-groups")
    run = preview(GROUPS)
    download = start()
    assert download.config_revision == 1
    finish(download)
    step = start()
    assert step.config_revision is None
    assert PreviewDocument.objects.filter(run=run).exists()
    finish(step)
    assert not PreviewDocument.objects.exists()


# ---- The next step -----------------------------------------------------------


def test_the_queue_is_first_in_first_out_one_step_at_a_time():
    """Runs queued at the same moment go in the order they came, and a run
    is done before the next one starts."""
    turn_on(*EVERY)
    runs = [queue.run_now(key, "pat@example.org", NOW) for key in (ROSTERS, CALENDARS)]
    assert start() is not None
    assert start() is None  # the limit is reached
    finish(Step.objects.get(state="running"))
    assert run_all() == [(runs[0].pk, ROSTERS), (runs[1].pk, CALENDARS)]


def test_a_second_slot_goes_to_the_first_step_that_can_use_it():
    """Consumers wait for their producer, then run side by side."""
    turn_on(*EVERY)
    one = queue.run_now(GROUPS, "pat@example.org", NOW)
    two = queue.run_now(CALENDARS, "pat@example.org", NOW)
    download = start(2)
    assert queue.key_of(start(2)) == CALENDARS
    assert start(2) is None
    finish(download)
    assert queue.key_of(start(2)) == GROUPS
    assert start(2) is None
    for run in (one, two):
        finish(run.steps.get(state="running"))
        run.refresh_from_db()
        assert (run.outcome, run.started_at, run.ended_at) == ("succeeded", NOW, NOW)


def test_a_step_waits_for_its_job_to_end_in_another_run():
    """With free slots too: a job never overlaps itself."""
    turn_on(*EVERY)
    queue.run_now(GROUPS, "pat@example.org", NOW)
    second = queue.run_now(ROSTERS, "pat@example.org", NOW)
    download = start(3)
    assert start(3) is None
    waits = queue.line(second, 3).reasons[step_of(second, DOWNLOAD).pk]
    assert waits == (
        f"Waits for ParishSoft download in run {download.run_id} to finish."
    )
    finish(download)
    assert [queue.key_of(start(3)) for _ in range(2)] == [GROUPS, DOWNLOAD]


def test_a_stuck_step_frees_its_slot_but_not_its_job():
    """So the other jobs go on, and its own are skipped rather than left to
    wait for what may never end."""
    turn_on(CALENDARS, DOWNLOAD)
    stuck = planted(CALENDARS, stuck=True)
    planted(CALENDARS, State.QUEUED)
    queue.run_now(DOWNLOAD, "pat@example.org", NOW)
    assert queue.key_of(start()) == DOWNLOAD
    skipped = Step.objects.get(state="skipped")
    assert skipped.reason == (
        f"Calendars sync could not be stopped in run {stuck.run_id} and may still "
        "be running."
    )
    with pytest.raises(Refused, match="could not be stopped"):
        queue.run_now(CALENDARS, "pat@example.org", NOW)


def test_a_consumer_does_not_wait_for_a_producer_stuck_in_its_own_run():
    """In a Preview too: each waits for what may never end. ``stick`` skips
    them, and the queue would if only the mark were there."""
    turn_on(*EVERY)
    for ask in (lambda: queue.run_now(GROUPS, "pat@example.org", NOW), None):
        run = ask() if ask else preview(GROUPS)
        Step.objects.filter(pk=start().pk).update(stuck=True)
        waits = queue.line(run, 1).reasons[step_of(run, GROUPS).pk]
        assert waits == (
            "ParishSoft download could not be stopped and may still be running."
        )
        assert start() is None
        assert step_of(run, GROUPS).state == "skipped"
        assert step_of(run, GROUPS).reason == waits
        Step.objects.filter(stuck=True).update(state="interrupted", stuck=False)


def test_a_step_that_gets_stuck_lets_the_rest_of_its_run_go_on():
    """All but the jobs that need its data. The run has no end or outcome
    until the step has one."""
    turn_on(*EVERY)
    run = tick_from()
    download = start()
    why = "Stopped after 10 minutes, its time limit."
    queue.stick(download, State.TIMED_OUT, NOW, reason=why)
    assert dict(steps(run)) == {
        DOWNLOAD: "running",
        GROUPS: "skipped",
        ROSTERS: "skipped",
        CALENDARS: "queued",
        CONTACTS: "skipped",
        REPORT: "skipped",
    }
    assert step_of(run, GROUPS).reason == (
        f"ParishSoft download could not be stopped and may still be running: {why}"
    )
    assert [key for _, key in run_all()] == [CALENDARS]
    run.refresh_from_db()
    assert (run.ended_at, run.outcome) == (None, "")
    # As the next start of Sync will (task 6.2).
    finish(download, State.INTERRUPTED)
    download.refresh_from_db()
    assert (download.stuck, download.reason) == (False, why)
    run.refresh_from_db()
    assert (run.ended_at, run.outcome) == (NOW, "interrupted")


def test_a_step_that_succeeded_but_left_something_behind_has_failed():
    """What it left may still change the data its consumers would read."""
    turn_on(GROUPS, CALENDARS, DOWNLOAD)
    run = tick_from()
    download = start()
    queue.stick(download, State.SUCCEEDED, NOW)
    why = "Something it started could not be stopped."
    assert (download.state, download.stuck) == ("running", True)
    assert download.reason == why
    assert step_of(run, GROUPS).state == "skipped"
    assert step_of(run, GROUPS).reason.endswith(why)
    assert step_of(run, CALENDARS).state == "queued"


def test_a_cancelled_run_whose_step_gets_stuck_leaves_no_step_behind():
    """Or each later turn of their jobs would be skipped for them."""
    turn_on(GROUPS, ROSTERS, CALENDARS, DOWNLOAD)
    run = tick_from()
    download = start()
    queue.cancel(run, "sam@example.org", NOW)
    queue.stick(download, State.TIMED_OUT, NOW, reason="Cancelled.")
    assert [state for _, state in steps(run)] == ["running"] + ["cancelled"] * 3
    later = queue.tick(NOW + 2 * HOUR)
    assert step_of(later, CALENDARS).state == "queued"
    assert "could not be stopped" in step_of(later, GROUPS).reason


def test_a_cancelled_run_that_waits_ends_at_once():
    """No step of it will end and take the others along. A Preview's document
    goes too, and the job can run again."""
    turn_on(*EVERY)
    for run in (queue.run_now(GROUPS, "pat@example.org", NOW), preview(GROUPS)):
        queue.cancel(run, "sam@example.org", NOW + MINUTE)
        assert steps(run) == [(DOWNLOAD, "cancelled"), (GROUPS, "cancelled")]
        run.refresh_from_db()
        assert (run.cancel_actor, run.cancel_at) == ("sam@example.org", NOW + MINUTE)
        assert (run.ended_at, run.outcome) == (NOW + MINUTE, "cancelled")
    assert not PreviewDocument.objects.exists()
    assert start() is None
    queue.run_now(GROUPS, "pat@example.org", NOW)


def test_without_new_runs_only_one_that_has_started_goes_on():
    """As during an update: to its last step, and the others wait."""
    turn_on(*EVERY)
    first = queue.run_now(GROUPS, "pat@example.org", NOW)
    queue.run_now(CALENDARS, "pat@example.org", NOW)
    assert queue.start_next(NOW, 3, new_runs=False) is None
    finish(start())
    step = queue.start_next(NOW, 3, new_runs=False)
    assert (step.run_id, queue.key_of(step)) == (first.pk, GROUPS)
    assert queue.start_next(NOW, 3, new_runs=False) is None
    assert queue.key_of(start(3)) == CALENDARS


def test_a_cancel_between_two_steps_keeps_the_result_of_the_first():
    """The run has started, but no step of it runs."""
    turn_on(*EVERY)
    run = queue.run_now(GROUPS, "pat@example.org", NOW)
    finish(start())
    queue.cancel(run, "sam@example.org", NOW)
    assert steps(run) == [(DOWNLOAD, "succeeded"), (GROUPS, "cancelled")]
    assert run.outcome == "cancelled"


def test_a_cancel_after_a_step_got_stuck_ends_the_steps_that_wait():
    """The stuck step has no end to come, so the run has none yet either."""
    turn_on(GROUPS, CALENDARS, DOWNLOAD)
    run = tick_from()
    queue.stick(start(), State.TIMED_OUT, NOW, reason="Too slow.")
    assert step_of(run, CALENDARS).state == "queued"
    queue.cancel(run, "sam@example.org", NOW)
    assert dict(steps(run)) == {
        DOWNLOAD: "running",
        GROUPS: "skipped",
        CALENDARS: "cancelled",
    }
    assert (run.ended_at, run.outcome) == (None, "")


def test_the_first_cancel_stays_and_an_ended_run_is_left_alone():
    """Two people can press Cancel, or one as the run ends."""
    turn_on(CALENDARS)
    run = queue.run_now(CALENDARS, "pat@example.org", NOW)
    step = start()
    queue.cancel(run, "sam@example.org", NOW)
    queue.cancel(run, "kim@example.org", NOW + MINUTE)
    assert (run.cancel_actor, run.cancel_at) == ("sam@example.org", NOW)
    finish(step, State.CANCELLED)
    queue.cancel(run, "kim@example.org", NOW + MINUTE)
    assert (run.cancel_actor, run.ended_at) == ("sam@example.org", NOW)
    done = queue.run_now(CALENDARS, "pat@example.org", NOW)
    finish(start())
    queue.cancel(done, "sam@example.org", NOW + MINUTE)
    assert (done.cancel_actor, done.cancel_at) == ("", None)
    assert (done.ended_at, done.outcome) == (NOW, "succeeded")


def test_a_run_being_cancelled_starts_nothing_more():
    """Neither beside the step that runs, nor after it. That step can still
    succeed, if it ended before the cancel but its result was not saved."""
    turn_on(GROUPS, CALENDARS, DOWNLOAD)
    run = tick_from()
    download = start()
    queue.cancel(run, "sam@example.org", NOW)
    assert step_of(run, CALENDARS).state == "queued"
    assert start(limit=2) is None
    finish(download)
    assert dict(steps(run)) == {
        DOWNLOAD: "succeeded",
        GROUPS: "cancelled",
        CALENDARS: "cancelled",
    }
    run.refresh_from_db()
    assert run.outcome == "cancelled"


def test_a_job_an_update_removed_is_skipped_and_its_settings_kept(settings):
    """Its clock goes, its history and settings stay, and the queue goes on."""
    turn_on(*EVERY)
    gone = tick_from()
    settings.SYNC_MODULES = [path for path in PATHS if "ROSTERS" not in path]
    ran = [key for _, key in run_all()]
    assert ROSTERS not in ran and len(ran) == 5
    step = step_of(gone, ROSTERS)
    assert (step.state, step.reason) == (
        "skipped",
        "This job is no longer part of Sync.",
    )
    queue.tick(NOW + HOUR + MINUTE)
    assert not JobClock.objects.filter(module="rosters").exists()
    assert JobSetting.objects.filter(module="rosters").exists()


def test_a_job_turned_off_while_it_waits_does_not_run():
    """Nor do the jobs that need its data."""
    turn_on(*EVERY)
    run = queue.run_now(GROUPS, "pat@example.org", NOW)
    ModuleState.objects.filter(module="parishsoft").update(enabled=False)
    assert start() is None
    assert steps(run) == [(DOWNLOAD, "skipped"), (GROUPS, "skipped")]
    assert "turned off before it started" in step_of(run, GROUPS).reason
    run.refresh_from_db()
    assert run.outcome == "skipped"


def test_a_step_whose_producer_is_not_in_its_run_is_skipped():
    """As when an update gave the dataset another producer."""
    turn_on(*EVERY)
    queue.add(Kind.MANUAL, [GROUPS], [GROUPS], NOW)
    assert start() is None
    assert Step.objects.get().reason == (
        "Google Groups sync needs data from ParishSoft download, which this run "
        "doesn't have."
    )


def test_a_step_records_the_config_it_started_with():
    """Its module's newest revision then, made from the defaults if nobody
    saved one: the child reads that number (task 3.3)."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, "pat@example.org", NOW)
    step = start()
    step.refresh_from_db()
    assert (step.config_revision, step.started_at) == (1, NOW)


# ---- Place and reason --------------------------------------------------------


def test_a_queued_run_says_its_place_and_why_it_waits():
    """In the Runs prototype's sense: first in line, and for what."""
    turn_on(*EVERY)
    runs = [
        queue.run_now(key, "pat@example.org", NOW)
        for key in (CALENDARS, GROUPS, CONTACTS)
    ]

    def reasons(run):
        """A run's reasons, in its steps' order."""
        return list(queue.line(run, 1).reasons.values())

    assert [queue.line(run, 1).place for run in runs] == [1, 2, 3]
    assert reasons(runs[0]) == ["Starts next."]
    start()
    runs[0].refresh_from_db()
    assert [queue.line(run, 1).place for run in runs] == [None, 1, 2]
    assert reasons(runs[0]) == []
    assert reasons(runs[1]) == [
        "Waits for its turn: Sync runs one job at a time, and Calendars sync is "
        "running.",
        "Starts when ParishSoft download in this run finishes.",
    ]


def test_with_more_slots_the_reason_names_every_job_in_them():
    """Each once, without a stuck step, which holds none. Three are a list."""
    turn_on(*EVERY)
    planted(ROSTERS, stuck=True)
    for key in (CALENDARS, GROUPS, CONTACTS):
        last = queue.run_now(key, "pat@example.org", NOW)
    first, _ = start(2).run_id, start(2)
    Step.objects.filter(run=last, module="parishsoft").update(module="calendars")
    Step.objects.filter(run=first).update(module="rosters", job="other")
    waits = next(iter(queue.line(last, 2).reasons.values()))
    assert waits == (
        "Waits for its turn: Sync runs 2 jobs at a time, and rosters other and "
        "ParishSoft download are running."
    )
    planted(JobKey("labels", "sync"))
    waits = next(iter(queue.line(last, 3).reasons.values()))
    assert waits.endswith(
        "3 jobs at a time, and rosters other, ParishSoft download and labels sync "
        "are running."
    )


def test_while_the_scheduler_fails_no_reason_names_a_running_step():
    """It may have ended, and that can't be recorded. What will never start
    says so all the same."""
    turn_on(*EVERY)
    run = queue.run_now(GROUPS, "pat@example.org", NOW)
    waits = queue.run_now(CALENDARS, "pat@example.org", NOW)
    start()
    for each in (run, waits):
        reasons = queue.line(each, 1, failing=True).reasons
        assert list(reasons.values()) == [
            "Waits until Sync can use its database again."
        ]
    setting(CALENDARS, enabled=False)
    (reason,) = queue.line(waits, 1, failing=True).reasons.values()
    assert reason == "Calendars sync was turned off before it started."


def test_during_an_update_only_a_started_run_has_its_own_reasons():
    """The others wait for the update, whatever else is in their way."""
    turn_on(*EVERY)
    run = queue.run_now(GROUPS, "pat@example.org", NOW)
    waits = queue.run_now(CALENDARS, "pat@example.org", NOW)
    start()
    run.refresh_from_db()
    (reason,) = queue.line(run, 1, updating=True).reasons.values()
    assert reason == next(iter(queue.line(run, 1).reasons.values()))
    (reason,) = queue.line(waits, 1, updating=True).reasons.values()
    assert reason == "It waits until the update of Sync has ended."
    # What will never start says so.
    setting(CALENDARS, enabled=False)
    (reason,) = queue.line(waits, 1, updating=True).reasons.values()
    assert reason == "Calendars sync was turned off before it started."


def test_an_update_cuts_off_only_a_run_of_which_nothing_runs():
    """While a step runs, what comes after it ends with it. A stuck one may
    never end, so nothing waits for it."""
    turn_on(*EVERY)
    run = queue.run_now(GROUPS, "pat@example.org", NOW)
    waits = queue.run_now(CALENDARS, "pat@example.org", NOW)
    step = start()
    queue.cut_off(NOW)
    assert step_of(run, GROUPS).state == "queued"
    Step.objects.filter(pk=step.pk).update(stuck=True)
    queue.cut_off(NOW)
    assert step_of(run, GROUPS).state == "interrupted"
    assert step_of(waits, CALENDARS).state == "queued"


# ---- The end of a step -------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "words"),
    [("failed", "failed"), ("timed_out", "timed out"), ("stalled", "stalled")],
)
def test_a_producer_that_gave_no_data_skips_its_consumers(state, words):
    """The other jobs of the run go on, and the run takes the worst end."""
    turn_on(*EVERY)
    run = tick_from()
    finish(start(), State(state), reason="ParishSoft refused the key.")
    assert dict(steps(run)) == {
        DOWNLOAD: state,
        GROUPS: "skipped",
        ROSTERS: "skipped",
        CALENDARS: "queued",
        CONTACTS: "skipped",
        REPORT: "skipped",
    }
    assert step_of(run, GROUPS).reason == (
        f"ParishSoft download {words}: ParishSoft refused the key."
    )
    run.refresh_from_db()
    assert run.ended_at is None and run.outcome == ""
    run_all()
    run.refresh_from_db()
    assert run.outcome == state


@pytest.mark.parametrize("state", ["cancelled", "interrupted"])
def test_after_a_cancel_or_an_interruption_no_later_step_starts(state):
    """Those that finished keep their result."""
    turn_on(*EVERY)
    run = tick_from()
    finish(start())
    finish(start(), State(state))
    assert [found for _, found in steps(run)] == ["succeeded"] + [state] * 5
    assert step_of(run, CALENDARS).reason == "Not started."
    run.refresh_from_db()
    assert run.outcome == state


def test_a_steps_results_are_kept():
    """Its words, counts and peak memory."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, "pat@example.org", NOW)
    step = start()
    finish(
        step,
        now=NOW + MINUTE,
        summary="Checked 12 calendars",
        counts={"updated": 3},
        peak_memory=148 * 1024 * 1024,
    )
    step.refresh_from_db()
    assert (step.summary, step.counts, step.peak_memory, step.ended_at) == (
        "Checked 12 calendars",
        {"updated": 3},
        148 * 1024 * 1024,
        NOW + MINUTE,
    )
    assert step.progress == {}


def test_results_that_are_not_given_stay_as_recorded():
    """Such as those saved with the progress, when a step is settled after a
    restart."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, "pat@example.org", NOW)
    step = start()
    kept = {"counts": {"added": 2}, "peak_memory": 5, "summary": "Two added"}
    Step.objects.filter(pk=step.pk).update(**kept)
    finish(step, State.INTERRUPTED, reason="Sync restarted.")
    step.refresh_from_db()
    assert {name: getattr(step, name) for name in kept} == kept
    assert step.reason == "Sync restarted."


def test_a_runs_outcome_is_its_worst_end():
    """In the order the spec gives."""
    order = [
        "failed",
        "timed_out",
        "stalled",
        "interrupted",
        "cancelled",
        "succeeded",
        "skipped",
    ]
    for place, worst in enumerate(order):
        assert queue.outcome(set(order[place:])) == worst


def test_only_a_running_step_can_end_and_only_as_an_end():
    """A result that is recorded twice would rewrite history."""
    turn_on(CALENDARS)
    queue.run_now(CALENDARS, "pat@example.org", NOW)
    step = start()
    with pytest.raises(ValueError, match="not an end"):
        finish(step, State.QUEUED)
    finish(step)
    with pytest.raises(ValueError, match="not running"):
        finish(step, State.FAILED)
    with pytest.raises(ValueError, match="not running"):
        queue.stick(step, State.FAILED, NOW, reason="")
    with pytest.raises(ValueError, match="not an end"):
        queue.stick(step, State.QUEUED, NOW)
    step.refresh_from_db()
    assert step.state == "succeeded"


def test_deleting_an_old_run_takes_its_steps_and_document():
    """As the logs' age limit will."""
    run = preview(GROUPS)
    run.delete()
    assert not Step.objects.exists() and not PreviewDocument.objects.exists()
