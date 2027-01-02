"""A job that crashes three times in a row is paused until a person turns it
back on (jobs spec, Paused after three crashes; #2214 task 7a), against the
planned modules. Nothing here starts a process."""

from datetime import timedelta

import pytest

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.jobs import catalog, queue
from parishkit.sync.jobs.models import (
    JobClock,
    JobCrashes,
    Kind,
    Run,
    State,
    Step,
)
from parishkit.sync.modules.models import ModuleState
from parishkit.sync.modules.storage import Refused

from .planned_jobs import (
    CALENDARS,
    DOWNLOAD,
    GROUPS,
    NOW,
    ROSTERS,
    install_chain,
    planted,
    turn_on,
)

HOUR = timedelta(hours=1)
PAT = "pat@example.org"
pytestmark = pytest.mark.usefixtures("planned")


@pytest.fixture
def sent(monkeypatch):
    """The queue's alerts, as (subject, body)."""
    found = []
    monkeypatch.setattr(
        queue, "alert", lambda level, subject, body: found.append((subject, body))
    )
    return found


def end(key, state=State.FAILED, *, crashed=True, **values):
    """A run of a job by hand that ends so; whether the job is paused by it."""
    step = planted(key, **values)
    return queue.finish(step, state, NOW, reason="It broke.", crashed=crashed)


def succeed(key, **values):
    """A run of a job by hand that goes well."""
    assert not end(key, State.SUCCEEDED, crashed=False, **values)


def pause(key):
    """Have a job crash three times."""
    assert [end(key) for _ in range(3)] == [False, False, True]


def crashes(key):
    """How many crashes in a row are counted."""
    return sum(queue.crashes_of(key).values_list("crashes", flat=True))


def states(run):
    """A run's steps as (job, state), in order."""
    return [(queue.key_of(step), step.state) for step in run.steps.order_by("position")]


def words(key):
    """Why a job that is paused doesn't run."""
    return (
        f"{catalog.entries()[key].title} is paused, as it crashed three times in a row."
    )


# ---- What counts -------------------------------------------------------------


def test_the_third_crash_in_a_row_pauses_the_job(sent):
    """With one alert that says what to do and which jobs wait for it, and an
    audit record. Only jobs that are on wait."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CALENDARS)
    assert not end(DOWNLOAD) and not end(DOWNLOAD)
    assert sent == [] and not catalog.entries()[DOWNLOAD].paused
    assert end(DOWNLOAD)
    ((subject, body),) = sent
    run = Run.objects.latest("id")
    assert subject == "ParishSoft download is paused"
    assert body.startswith(
        f"Run {run.pk}: It broke. It has now crashed, or Sync went down while it "
        "ran, three times in a row. "
    )
    assert JobCrashes.objects.get().paused_at == NOW
    assert "until you turn it back on, on the Runs page" in body
    assert body.endswith("until then: Google Groups sync, Ministry rosters sync.")
    assert [key for key, entry in catalog.entries().items() if entry.paused] == [
        DOWNLOAD
    ]
    record = AuditRecord.objects.get(action="job.pause")
    assert (record.actor, record.target, record.module) == (
        "schedule",
        "parishsoft sync",
        "parishsoft",
    )
    assert record.details == {"run": run.pk, "crashes": 3}


def test_a_job_that_nobody_waits_for_says_nothing_of_others(sent):
    """Not that none do."""
    turn_on(CALENDARS)
    pause(CALENDARS)
    ((_, body),) = sent
    assert "need its data" not in body


@pytest.mark.parametrize(
    "state", [State.FAILED, State.INTERRUPTED, State.CANCELLED, State.TIMED_OUT]
)
def test_only_a_success_ends_the_row(state):
    """A failure that the job reports itself, a stop or a cancel neither counts
    nor ends it, whatever the state is called."""
    end(CALENDARS)
    end(CALENDARS)
    assert not end(CALENDARS, state, crashed=False)
    assert crashes(CALENDARS) == 2
    succeed(CALENDARS)
    assert not JobCrashes.objects.exists()
    pause(CALENDARS)


def test_each_job_has_its_own_row():
    """Also two jobs of one name."""
    end(CALENDARS)
    end(GROUPS)
    end(CALENDARS)
    succeed(GROUPS)
    assert (crashes(CALENDARS), crashes(GROUPS)) == (2, 0)


def test_a_preview_counts_neither_way():
    """It isn't the job's own work, and a person sees its end."""
    for _ in range(4):
        assert not end(CALENDARS, kind=Kind.PREVIEW)
    assert not JobCrashes.objects.exists()
    end(CALENDARS)
    succeed(CALENDARS, kind=Kind.PREVIEW)
    assert crashes(CALENDARS) == 1


@pytest.mark.parametrize("state", [State.CANCELLED, State.SUCCEEDED, State.STALLED])
def test_a_stuck_step_counts_once_when_it_is_found(state):
    """Whatever it was being stopped for, and not again when Sync, which it
    may keep from ending, starts the next time."""
    step = planted(CALENDARS)
    queue.stick(step, state, NOW)
    assert crashes(CALENDARS) == 1
    assert queue.settle(NOW, crashed=True) == [step]
    assert crashes(CALENDARS) == 1


def test_the_third_stuck_step_pauses_too():
    """Its caller is told, as for any other end."""
    end(CALENDARS)
    end(CALENDARS)
    assert queue.stick(planted(CALENDARS), State.STALLED, NOW)
    assert catalog.entries()[CALENDARS].paused


@pytest.mark.parametrize("crashed", [True, False])
def test_a_crash_of_sync_counts_for_what_was_running(crashed):
    """A normal stop or an update doesn't. Nor do steps that had not started.
    What ran beside others is in ``test_jobs_beside``."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS)
    queue.run_now(GROUPS, PAT, NOW)
    assert queue.key_of(queue.start_next(NOW, 1)) == DOWNLOAD
    assert len(queue.settle(NOW, crashed=crashed)) == 1
    assert crashes(DOWNLOAD) == crashed
    assert crashes(GROUPS) == 0


def test_a_crash_of_sync_during_a_preview_counts_for_no_job():
    """The person who asked for it sees its end."""
    planted(CALENDARS, kind=Kind.PREVIEW)
    queue.settle(NOW, crashed=True)
    assert not JobCrashes.objects.exists()


def test_an_end_that_is_not_recorded_is_not_counted(monkeypatch):
    """They are one transaction, or the next try would count it again."""
    step = planted(CALENDARS)
    with monkeypatch.context() as patch:
        patch.setattr(queue, "follow", lambda *args: 1 / 0)
        for write in (
            lambda: queue.finish(step, State.FAILED, NOW, crashed=True),
            lambda: queue.stick(step, State.FAILED, NOW),
        ):
            with pytest.raises(ZeroDivisionError):
                write()
    assert not JobCrashes.objects.exists()
    assert Step.objects.get().state == "running"


# ---- While it is paused ------------------------------------------------------


def test_a_paused_job_is_not_due_and_catches_up_on_nothing():
    """Here after Sync was brought down by it: the count goes up before the
    first tick, which would run it once more. Others go on."""
    turn_on(CALENDARS, ROSTERS, DOWNLOAD, schedule="daily 08:00")
    queue.tick(NOW)
    end(CALENDARS)
    end(CALENDARS)
    queue.tick(NOW + HOUR)
    while queue.key_of(step := queue.start_next(NOW + HOUR, 1)) != CALENDARS:
        queue.finish(step, State.SUCCEEDED, NOW + HOUR)
    queue.settle(NOW + 2 * HOUR, crashed=True)
    assert catalog.entries()[CALENDARS].paused
    assert queue.tick(NOW + 2 * HOUR) is None
    later = queue.tick(NOW + 25 * HOUR)
    assert CALENDARS not in dict(states(later))


def test_a_person_can_run_it_and_that_changes_nothing(sent):
    """A success doesn't turn it on, and another crash is no news."""
    turn_on(CALENDARS)
    pause(CALENDARS)
    before = JobCrashes.objects.values().get()
    for state in (State.SUCCEEDED, State.FAILED):
        run = queue.run_now(CALENDARS, PAT, NOW)
        step = queue.start_next(NOW, 1)
        assert step.run_id == run.pk
        assert not queue.finish(step, state, NOW, crashed=state == State.FAILED)
        assert JobCrashes.objects.values().get() == before
    assert len(sent) == 1


def test_jobs_that_need_its_data_are_skipped_and_say_why(settings):
    """Also through another job. Run now is refused with the same words."""
    first, second, third = install_chain(settings)
    queue.tick(NOW)
    pause(first)
    run = queue.tick(NOW + HOUR)
    assert states(run) == [
        (first, "skipped"),
        (second, "skipped"),
        (third, "skipped"),
    ]
    reasons = [step.reason for step in run.steps.order_by("position")]
    assert reasons[0] == words(first)
    assert all(words(first) in reason for reason in reasons)
    with pytest.raises(Refused) as refused:
        queue.run_now(third, PAT, NOW)
    assert refused.value.code == "blocked" and words(first) in str(refused.value)


def test_a_step_that_waits_as_its_job_is_paused():
    """A scheduled one is skipped at once, and so is one that is there only for
    its data, each with the steps that need it. What a person asked for runs,
    and so do the other jobs of those runs."""
    turn_on(DOWNLOAD, GROUPS, CALENDARS, ROSTERS)
    by_hand = queue.run_now(ROSTERS, PAT, NOW)
    queue.finish(queue.start_next(NOW, 1), State.SUCCEEDED, NOW)
    queue.tick(NOW)
    due = queue.tick(NOW + HOUR)
    pause(ROSTERS)
    assert dict(states(due)) == {
        DOWNLOAD: "queued",
        GROUPS: "queued",
        # Skipped before, as the person's run of it was in line.
        ROSTERS: "skipped",
        CALENDARS: "queued",
    }
    pause(DOWNLOAD)
    due.refresh_from_db()
    assert dict(states(due))[GROUPS] == "skipped" and due.ended_at is None
    assert due.steps.get(module="parishsoft").reason == words(DOWNLOAD)
    pause(CALENDARS)
    due.refresh_from_db()
    assert (due.ended_at, due.outcome) == (NOW, "skipped")
    step = queue.start_next(NOW, 1)
    assert (step.run_id, queue.key_of(step)) == (by_hand.pk, ROSTERS)
    queue.finish(step, State.SUCCEEDED, NOW)
    assert queue.start_next(NOW, 1) is None


def test_nothing_that_waited_holds_up_a_person_after_the_pause():
    """Run now works at once. Turned back on instead, the job starts at its
    next time, and not with a step from before."""
    turn_on(CALENDARS)
    queue.tick(NOW)
    queue.tick(NOW + HOUR)
    pause(CALENDARS)
    queue.cancel(queue.run_now(CALENDARS, PAT, NOW), PAT, NOW)
    queue.turn_on(CALENDARS, PAT)
    assert queue.start_next(NOW + HOUR, 1) is None


def test_a_run_by_hand_that_needs_the_data_of_a_paused_job():
    """Asked for before the pause: the person didn't ask for the download. A
    Preview that waits does run."""
    turn_on(DOWNLOAD, GROUPS)
    run = queue.run_now(GROUPS, PAT, NOW)
    preview = queue.add(Kind.PREVIEW, [GROUPS], [DOWNLOAD, GROUPS], NOW, actor=PAT)
    pause(DOWNLOAD)
    assert states(run) == [(DOWNLOAD, "skipped"), (GROUPS, "skipped")]
    assert queue.start_next(NOW, 1).run_id == preview.pk


@pytest.mark.parametrize("last", ["finish", "stick"])
def test_the_crash_that_pauses_a_job_counts_no_skip(last):
    """The steps that its own run skips for it, whichever way it ends: the
    pause is noted first."""
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW)
    end(DOWNLOAD)
    end(DOWNLOAD)
    run = queue.tick(NOW + HOUR)
    step, later = queue.start_next(NOW, 1), NOW + HOUR
    if last == "finish":
        assert queue.finish(step, State.FAILED, later, reason="Why.", crashed=True)
    else:
        assert queue.stick(step, State.FAILED, later)
    assert JobCrashes.objects.get().paused_at == later
    assert dict(states(run))[GROUPS] == "skipped"
    assert JobClock.objects.get(module=GROUPS.module).skips == 0


def test_a_preview_runs_all_the_same():
    """With the data of a job that is paused too."""
    turn_on(DOWNLOAD, GROUPS)
    pause(DOWNLOAD)
    pause(GROUPS)
    queue.add(Kind.PREVIEW, [GROUPS], [DOWNLOAD, GROUPS], NOW, actor=PAT)
    for key in (DOWNLOAD, GROUPS):
        step = queue.start_next(NOW, 1)
        assert queue.key_of(step) == key
        queue.finish(step, State.SUCCEEDED, NOW)


def test_skips_for_a_pause_raise_no_alert(sent):
    """Not with the third crash itself, nor at any time after it: the pause has
    raised its own. They don't add to others either."""
    turn_on(DOWNLOAD, GROUPS)
    queue.tick(NOW)
    end(DOWNLOAD)
    end(DOWNLOAD)
    for hours in range(1, 7):
        queue.tick(NOW + hours * HOUR)
        if step := queue.start_next(NOW, 1):
            assert hours == 1 and queue.finish(
                step, State.FAILED, NOW, reason="It broke.", crashed=True
            )
    assert Step.objects.filter(module=GROUPS.module, state="skipped").count() == 6
    assert JobClock.objects.get(module=GROUPS.module).skips == 0
    assert [subject for subject, _ in sent] == ["ParishSoft download is paused"]


def test_turning_its_module_off_and_on_leaves_it_paused():
    """Only ``turn_on`` ends a pause."""
    turn_on(CALENDARS)
    pause(CALENDARS)
    for on in (False, True):
        ModuleState.objects.filter(module=CALENDARS.module).update(enabled=on)
        queue.tick(NOW)
    assert catalog.entries()[CALENDARS].paused


# ---- Turned back on ----------------------------------------------------------


@pytest.mark.parametrize("ticked", [True, False])
def test_turned_on_again_it_starts_afresh(ticked):
    """It missed nothing, whether or not a tick has seen the pause, and runs
    at its next time. Three more crashes pause it again."""
    turn_on(CALENDARS)
    queue.tick(NOW)
    pause(CALENDARS)
    if ticked:
        assert queue.tick(NOW + 5 * HOUR) is None
    assert queue.turn_on(CALENDARS, PAT)
    assert not JobCrashes.objects.exists() and not JobClock.objects.exists()
    record = AuditRecord.objects.get(action="job.turn_on")
    assert (record.actor, record.target, record.module) == (
        PAT,
        "calendars sync",
        "calendars",
    )
    assert queue.tick(NOW + 5 * HOUR) is None
    assert states(queue.tick(NOW + 6 * HOUR)) == [(CALENDARS, "queued")]
    pause(CALENDARS)


def test_a_job_that_is_not_paused_is_not_turned_on():
    """A second click changes nothing, and crashes that were counted stay."""
    end(CALENDARS)
    assert not queue.turn_on(CALENDARS, PAT) and not queue.turn_on(GROUPS, PAT)
    assert crashes(CALENDARS) == 1
    assert not AuditRecord.objects.filter(action="job.turn_on").exists()
