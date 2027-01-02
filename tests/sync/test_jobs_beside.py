"""Sync crashes while several jobs run (jobs spec, Crashed beside others;
#2214): each runs alone the next time, so that none is paused for another.
Against the planned modules, and nothing here starts a process."""

from datetime import timedelta

import pytest

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import catalog, queue
from parishkit.sync.jobs.models import JobCrashes, Kind, SharedCrash, State, Step
from parishkit.sync.modules.models import ModuleState

from .planned_jobs import (
    CALENDARS,
    CONTACTS,
    DOWNLOAD,
    GROUPS,
    NOW,
    ROSTERS,
    planted,
    turn_on,
)

PAT = "pat@example.org"
DAY = timedelta(days=1)
ALONE = "It runs alone this time, as Sync went down while it ran beside other jobs."
pytestmark = pytest.mark.usefixtures("planned")


@pytest.fixture(autouse=True)
def sent(monkeypatch, planned):
    """Two at a time, all on, and the queue's alerts as (subject, body)."""
    turn_on(CALENDARS, CONTACTS, DOWNLOAD, GROUPS, ROSTERS)
    CoreSettings.load()
    CoreSettings.objects.update(concurrent_runs=2)
    found = []
    monkeypatch.setattr(
        queue, "alert", lambda level, subject, body: found.append((subject, body))
    )
    return found


def crash(*keys, now=NOW, rebooted=False, **values):
    """Sync crashes while these run, or the server restarts."""
    for key in keys:
        planted(key, **values)
    queue.settle(now, crashed=True, rebooted=rebooted)


def suspects():
    """The jobs that have to run alone."""
    return {key for key, entry in catalog.entries().items() if entry.alone}


def crashes(key):
    """How many crashes in a row are counted."""
    return sum(queue.crashes_of(key).values_list("crashes", flat=True))


def ask(key):
    """A run of a job by hand."""
    return queue.run_now(key, PAT, NOW)


def start(limit=3):
    """Start the next step: its job, or None."""
    step = queue.start_next(NOW, limit)
    return step and queue.key_of(step)


def end(key, state=State.SUCCEEDED, **values):
    """End the step of this job that runs."""
    step = Step.objects.get(module=key.module, job=key.job, state="running")
    queue.finish(step, state, NOW, **values)


def reason(run):
    """Why a run's first step that waits does so."""
    return next(iter(queue.line(run, 3).reasons.values()))


# ---- What a crash does -------------------------------------------------------


def test_a_crash_beside_others_counts_for_none_and_puts_each_under_suspicion():
    """Nobody knows which of them it was."""
    crash(CALENDARS, DOWNLOAD)
    assert suspects() == {CALENDARS, DOWNLOAD}
    assert crashes(CALENDARS) == crashes(DOWNLOAD) == 0


def test_a_healthy_job_is_never_paused_for_its_neighbour():
    """However often: it runs alone and succeeds in between. The guilty one is
    paused, after one crash more than if it had been alone at first."""
    crash(CALENDARS, DOWNLOAD)
    ask(DOWNLOAD)
    assert start() == DOWNLOAD
    end(DOWNLOAD)
    assert suspects() == {CALENDARS}
    for count in (1, 2, 3):
        assert not catalog.entries()[CALENDARS].paused
        crash(CALENDARS)
        assert crashes(CALENDARS) == count
    assert catalog.entries()[CALENDARS].paused
    assert not JobCrashes.objects.filter(module=DOWNLOAD.module).exists()


def test_a_crash_of_a_job_alone_counts_at_once():
    """As before there were two at a time."""
    crash(CALENDARS)
    assert crashes(CALENDARS) == 1 and not suspects()


def test_a_normal_stop_puts_nobody_under_suspicion():
    """Nor does an update."""
    planted(CALENDARS)
    planted(DOWNLOAD)
    queue.settle(NOW)
    assert not JobCrashes.objects.exists() and not SharedCrash.objects.exists()


def test_a_preview_may_be_the_cause_but_is_never_under_suspicion():
    """It doesn't count, as elsewhere."""
    planted(DOWNLOAD, kind=Kind.PREVIEW)
    crash(CALENDARS)
    assert suspects() == {CALENDARS} and crashes(CALENDARS) == 0


def test_beside_a_stuck_step_the_second_crash_counts():
    """What is left of it may be the cause, the first time. But it can't be
    waited for, so else a job could crash Sync without end."""
    planted(ROSTERS, stuck=True)
    crash(CALENDARS)
    assert suspects() == {CALENDARS} and crashes(CALENDARS) == 0
    planted(ROSTERS, stuck=True)
    crash(CALENDARS)
    assert crashes(CALENDARS) == 1


@pytest.mark.parametrize(
    ("state", "crashed"), [(State.FAILED, False), (State.FAILED, True)]
)
def test_only_a_success_or_a_person_ends_the_suspicion(state, crashed):
    """A failure may have come before the part that brings Sync down. Its own
    crash counts as any."""
    crash(CALENDARS, DOWNLOAD)
    ask(CALENDARS)
    start()
    end(CALENDARS, state, crashed=crashed)
    assert CALENDARS in suspects() and crashes(CALENDARS) == crashed
    JobCrashes.objects.filter(module=CALENDARS.module).update(paused_at=NOW)
    queue.turn_on(CALENDARS, PAT)
    assert suspects() == {DOWNLOAD}


def test_a_paused_job_that_a_person_runs_runs_alone_too():
    """After it has crashed beside others. So it does them no more harm."""
    for _ in range(3):
        crash(CALENDARS)
    crash(CALENDARS, DOWNLOAD)
    queue.crashes_of(DOWNLOAD).delete()
    assert crashes(CALENDARS) == 3 and suspects() == {CALENDARS}
    planted(ROSTERS)
    ask(CALENDARS)
    assert start() is None


def test_the_earlier_crashes_of_a_job_stay():
    """Suspicion is no fresh start."""
    crash(CALENDARS)
    crash(CALENDARS, DOWNLOAD)
    assert crashes(CALENDARS) == 1 and CALENDARS in suspects()
    crash(CALENDARS)
    assert crashes(CALENDARS) == 2


# ---- Running alone -----------------------------------------------------------


def test_it_waits_until_nothing_runs_and_nothing_behind_it_goes_ahead():
    """Else jobs that come all the time could keep it from its turn."""
    crash(CALENDARS, ROSTERS)
    queue.crashes_of(ROSTERS).delete()
    planted(ROSTERS)
    first, second = ask(CALENDARS), ask(DOWNLOAD)
    assert start() is None
    assert reason(first) == (
        f"Waits for {catalog.entries()[ROSTERS].title} to finish. {ALONE}"
    )
    assert reason(
        second
    ) == f"Waits until Calendars sync in run {first.pk} has run. " + (ALONE)
    end(ROSTERS)
    assert start() == CALENDARS


def test_nothing_starts_beside_it_a_preview_neither():
    """Until it has ended. Then the others run beside each other again."""
    crash(CALENDARS, DOWNLOAD)
    queue.crashes_of(DOWNLOAD).delete()
    run = ask(CALENDARS)
    assert start() == CALENDARS
    planted(DOWNLOAD, State.QUEUED, kind=Kind.PREVIEW)
    later = ask(ROSTERS)
    assert start() is None
    assert reason(later) == f"Waits for Calendars sync in run {run.pk}. {ALONE}"
    end(CALENDARS)
    assert start() == DOWNLOAD and Step.objects.get(state="running").preview


def test_what_is_before_it_in_line_still_goes_first():
    """It only keeps back what is behind it."""
    crash(CALENDARS, DOWNLOAD)
    queue.crashes_of(DOWNLOAD).delete()
    planted(ROSTERS)
    first = ask(DOWNLOAD)
    ask(CALENDARS)
    assert reason(first) == "Starts next."
    assert start() == DOWNLOAD and start() is None


def test_it_does_not_wait_for_a_stuck_step():
    """That may never end."""
    crash(CALENDARS, DOWNLOAD)
    planted(ROSTERS, stuck=True)
    ask(CALENDARS)
    assert start() == CALENDARS


def test_while_it_waits_for_its_data_others_go_on():
    """Its turn hasn't come yet. The download may run beside others."""
    crash(ROSTERS, CALENDARS)
    queue.crashes_of(CALENDARS).delete()
    ask(ROSTERS)
    ask(CALENDARS)
    assert (start(), start()) == (DOWNLOAD, CALENDARS)
    end(DOWNLOAD)
    assert start() is None
    end(CALENDARS)
    assert start() == ROSTERS


def test_the_first_of_two_that_run_alone_is_the_one_waited_for():
    """Not the one behind it, nor what is before both and can start. Here by a
    Preview, which could start otherwise."""
    crash(CALENDARS, DOWNLOAD)
    planted(ROSTERS)
    planted(DOWNLOAD, State.QUEUED, kind=Kind.PREVIEW)
    first = ask(CALENDARS)
    ask(DOWNLOAD)
    last = planted(CALENDARS, State.QUEUED, kind=Kind.PREVIEW).run
    words = f"Waits until Calendars sync in run {first.pk} has run. {ALONE}"
    assert reason(last) == words


def test_a_preview_of_its_settings_need_not_run_alone():
    """Only its own work is under suspicion."""
    crash(CALENDARS, DOWNLOAD)
    queue.crashes_of(DOWNLOAD).delete()
    planted(DOWNLOAD)
    planted(CALENDARS, State.QUEUED, kind=Kind.PREVIEW)
    assert start() == CALENDARS


def test_a_run_that_waits_through_an_update_keeps_nothing_back():
    """Only runs that had started go on then, and they don't wait for it."""
    crash(CALENDARS, ROSTERS)
    queue.crashes_of(ROSTERS).delete()
    planted(ROSTERS)
    ask(CALENDARS)
    begun = ask(DOWNLOAD)
    begun.started_at = NOW
    begun.save()
    assert queue.line(begun, 3, updating=True).reasons[
        begun.steps.get(position=1).pk
    ] == ("Starts next.")
    assert queue.key_of(queue.start_next(NOW, 3, new_runs=False)) == DOWNLOAD


@pytest.mark.parametrize("kind", [Kind.PREVIEW, Kind.MANUAL])
def test_a_job_kept_back_by_a_preview_keeps_its_place(kind):
    """Here through the job before it, which waits for the Preview to end. If
    that one waits for another job, this one is skipped as any is."""
    crash(CALENDARS, DOWNLOAD)
    queue.crashes_of(DOWNLOAD).delete()
    planted(ROSTERS, kind=kind)
    ask(CALENDARS)
    waits = ask(DOWNLOAD).steps.get()
    kept = queue.keeps_its_place(waits, catalog.entries(), 3)
    assert kept is (kind == Kind.PREVIEW)


def test_a_job_whose_module_was_removed_is_no_trouble(settings):
    """Its row stays, and holds nobody up."""
    crash(CALENDARS, CONTACTS)
    settings.SYNC_MODULES = [
        path for path in settings.SYNC_MODULES if "CONTACTS" not in path.upper()
    ]
    queue.crashes_of(CALENDARS).delete()
    ModuleState.objects.filter(module=CONTACTS.module).delete()
    planted(ROSTERS)
    ask(CALENDARS)
    assert start() == CALENDARS


# ---- Jobs that are too much together -----------------------------------------


def test_the_third_shared_crash_within_a_week_goes_back_to_one_at_a_time(sent):
    """As each is fine alone, none would ever be paused."""
    for day in range(2):
        crash(CALENDARS, ROSTERS, now=NOW + day * DAY)
        JobCrashes.objects.all().delete()  # both succeeded alone
    assert CoreSettings.run_limit() == 2 and sent == []
    crash(CALENDARS, ROSTERS, now=NOW + 6 * DAY)
    assert CoreSettings.run_limit() == 1
    ((subject, body),) = sent
    assert subject == "Sync runs one job at a time again"
    assert "three times within a week" in body and "in Settings, under Jobs" in body
    record = AuditRecord.objects.get(action="settings.set")
    assert (record.actor, record.details) == ("schedule", {"concurrent_runs": 1})
    # A person who chooses two again has three more.
    CoreSettings.objects.update(concurrent_runs=2)
    crash(CALENDARS, ROSTERS, now=NOW + 6 * DAY)
    assert CoreSettings.run_limit() == 2


def test_shared_crashes_over_more_than_a_week_change_nothing(sent):
    """They are forgotten as they pass."""
    for day in (0, 4, 8, 12):
        crash(CALENDARS, ROSTERS, now=NOW + day * DAY)
        JobCrashes.objects.all().delete()
    assert CoreSettings.run_limit() == 2 and sent == []
    assert SharedCrash.objects.count() == 2


@pytest.mark.parametrize(("days", "limit"), [(6.5, 1), (7.5, 2)])
def test_a_week_is_counted_in_time_not_in_dates(days, limit):
    """Up to its very end."""
    for day in (0, 3, days):
        crash(CALENDARS, ROSTERS, now=NOW + day * DAY)
        JobCrashes.objects.all().delete()
    assert CoreSettings.run_limit() == limit


def test_a_restart_of_the_server_is_no_shared_crash(sent):
    """A power cut says nothing of the jobs. Yet they run alone once, as one of
    them may have taken the server down."""
    for _ in range(4):
        JobCrashes.objects.all().delete()
        crash(CALENDARS, ROSTERS, rebooted=True)
    assert not SharedCrash.objects.exists() and sent == []
    assert CoreSettings.run_limit() == 2
    assert suspects() == {CALENDARS, ROSTERS} and crashes(CALENDARS) == 0


@pytest.mark.parametrize("rebooted", [False, None])
def test_the_alert_names_a_power_cut_only_if_sync_cannot_tell(sent, rebooted):
    """It counts then, and the person who reads it may know better."""
    for _ in range(3):
        crash(CALENDARS, ROSTERS, rebooted=rebooted)
    ((_, body),) = sent
    words = " Or the server itself went down, in a power cut or a restart: Sync "
    assert (words in body) is (rebooted is None)
    assert CoreSettings.run_limit() == 1


def test_only_what_ran_at_the_same_time_counts_as_shared():
    """Not one job alone, also beside a stuck step: one at a time wouldn't
    have helped. Nor once one at a time was chosen."""
    crash(CALENDARS)
    planted(ROSTERS, stuck=True)
    crash(CALENDARS)
    CoreSettings.objects.update(concurrent_runs=1)
    crash(CALENDARS, ROSTERS)
    assert not SharedCrash.objects.exists()
