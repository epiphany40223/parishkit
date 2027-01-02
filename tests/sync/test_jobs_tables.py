"""The job runner's tables, each job's values in force and the dataset graph
(jobs spec; #2214 tasks 2.1, 2.2 and 2.4)."""

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from parishkit.sync.jobs import catalog, graph
from parishkit.sync.jobs.models import (
    JobClock,
    JobSetting,
    Kind,
    State,
    Step,
)
from parishkit.sync.modules.models import ModuleState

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
)

pytestmark = pytest.mark.usefixtures("planned")


# ---- The tables --------------------------------------------------------------


def test_the_migration_matches_the_models():
    """A merged migration is never edited, so it must be right now."""
    call_command("makemigrations", "sync_jobs", check=True, dry_run=True, verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_what_was_there_before_missed_times_missed_nothing():
    """Migration 0002 keeps every row, a running and a queued step too. None
    was a catch-up, and no job was interrupted."""
    executor = MigrationExecutor(connection)
    executor.migrate([("sync_jobs", "0001_initial")])
    try:
        old = executor.loader.project_state(("sync_jobs", "0001_initial")).apps
        clock = old.get_model("sync_jobs", "JobClock").objects.create(
            module="rosters",
            job="sync",
            schedule="daily 07:00",
            settled_at=NOW,
            skips=2,
        )
        run = old.get_model("sync_jobs", "Run").objects.create(
            kind="schedule", queued_at=NOW
        )
        for position, state in enumerate(("running", "queued"), 1):
            old.get_model("sync_jobs", "Step").objects.create(
                run=run,
                position=position,
                module="rosters",
                job=f"job{position}",
                asked=True,
                preview=False,
                state=state,
            )
    finally:
        call_command("migrate", "sync_jobs", verbosity=0)
    found = JobClock.objects.get()
    assert (found.pk, found.settled_at, found.skips) == (clock.pk, NOW, 2)
    assert found.interrupted == "no"
    steps = Step.objects.filter(run_id=run.pk).order_by("position")
    assert list(steps.values_list("state", "catch_up")) == [
        ("running", False),
        ("queued", False),
    ]


def test_no_column_can_hold_a_process_or_a_secret():
    """Nothing may signal a process found in the database (PS-R-010). A new
    column has to be added here, and its name thought about."""
    columns = {
        model.__name__: {field.column for field in model._meta.concrete_fields}
        for model in apps.get_app_config("sync_jobs").get_models()
    }
    assert columns == {
        "JobSetting": {
            "id",
            "module",
            "job",
            "enabled",
            "schedule",
            "timeout",
            "stall_timeout",
        },
        "JobClock": {
            "id",
            "module",
            "job",
            "schedule",
            "settled_at",
            "skips",
            "alerted_at",
            "unreported",
            "interrupted",
        },
        "JobCrashes": {"id", "module", "job", "crashes", "paused_at", "alone"},
        "SharedCrash": {"id", "at"},
        "Run": {
            "id",
            "kind",
            "actor",
            "queued_at",
            "started_at",
            "ended_at",
            "cancel_actor",
            "cancel_at",
            "outcome",
        },
        "Step": {
            "id",
            "run_id",
            "position",
            "module",
            "job",
            "asked",
            "catch_up",
            "preview",
            "state",
            "reason",
            "summary",
            "config_revision",
            "started_at",
            "ended_at",
            "counts",
            "progress",
            "peak_memory",
            "stuck",
        },
        "PreviewDocument": {
            "id",
            "run_id",
            "module",
            "record",
            "document",
            "config_version",
        },
        "PreviewResult": {
            "id",
            "run_id",
            "module",
            "record",
            "number",
            "mark",
            "stuck_at",
            "changes",
            "dropped",
        },
    }


def test_the_database_refuses_a_second_running_step_of_a_job():
    """Behind the queue (Never twice at once). A Preview neither holds the
    job nor checks it, and any number may wait or have ended."""
    planted(GROUPS)
    with pytest.raises(IntegrityError), transaction.atomic():
        planted(GROUPS)
    planted(GROUPS, kind=Kind.PREVIEW)
    planted(GROUPS, kind=Kind.PREVIEW)
    planted(GROUPS, State.QUEUED)
    planted(GROUPS, State.SUCCEEDED)
    planted(ROSTERS)
    assert Step.objects.filter(state=State.RUNNING).count() == 4


@pytest.mark.parametrize(
    "values",
    [
        {"timeout": 0},
        {"timeout": 86_401},
        {"stall_timeout": 0},
        {"stall_timeout": 86_401},
        {"timeout": 60, "stall_timeout": 61},
    ],
)
def test_the_database_holds_the_timeouts_to_their_bounds(values):
    """1 to 86,400 seconds, the stall not above the total (PS-R-012)."""
    with pytest.raises(IntegrityError), transaction.atomic():
        setting(GROUPS, **values)


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ({"schedule": "hourly"}, "is not a schedule"),
        ({"timeout": 0}, "sync_job_timeout"),
        ({"timeout": 86_401}, "sync_job_timeout"),
        # Against the manifest's 120 s stall and 600 s total.
        ({"timeout": 119}, "can't be above"),
        ({"stall_timeout": 601}, "can't be above"),
        ({"job": "gone"}, "no such job"),
        ({"module": "gone"}, "no such job"),
        (
            {"module": "parishsoft", "schedule": "every 1h"},
            "runs when another job needs its data",
        ),
    ],
)
def test_settings_are_checked_before_they_are_saved(values, words):
    """An empty value is the manifest's, so it takes part in the checks."""
    row = JobSetting(**{"module": "google-groups", "job": "sync", **values})
    with pytest.raises(ValidationError, match=words):
        row.full_clean()


def test_good_settings_pass():
    """Every value, each bound, or none."""
    for values in (
        {},
        {"enabled": False, "schedule": "daily 07:00"},
        {"timeout": 86_400, "stall_timeout": 86_400},
        {"timeout": 120},
    ):
        JobSetting(module="google-groups", job="sync", **values).full_clean()


def test_the_values_in_force_are_the_manifests_until_changed():
    """And a job is on only if its module is."""
    entry = catalog.entries()[GROUPS]
    assert (entry.title, entry.on) == ("Google Groups sync", False)
    assert (entry.schedule.text, entry.timeout, entry.stall_timeout) == (
        "every 1h",
        600,
        120,
    )
    ModuleState.objects.create(module="google-groups", enabled=True)
    assert catalog.entries()[GROUPS].on
    setting(GROUPS, enabled=False, schedule="daily 07:00", timeout=900)
    entry = catalog.entries()[GROUPS]
    assert (entry.on, entry.schedule.text, entry.timeout, entry.stall_timeout) == (
        False,
        "daily 07:00",
        900,
        120,
    )


def test_a_job_that_makes_a_dataset_has_no_schedule():
    """Not even one saved before an update made it a producer."""
    assert catalog.entries()[DOWNLOAD].schedule is None
    setting(DOWNLOAD, schedule="every 1h", timeout=900)
    entry = catalog.entries()[DOWNLOAD]
    assert (entry.schedule, entry.timeout) == (None, 900)


def test_settings_an_update_made_unfit_do_not_stop_the_scheduler():
    """A schedule no longer read gives way to the manifest's, and a stall
    timeout above the total is cut to it."""
    setting(GROUPS, schedule="fortnightly", timeout=60)
    entry = catalog.entries()[GROUPS]
    assert (entry.schedule.text, entry.timeout, entry.stall_timeout) == (
        "every 1h",
        60,
        60,
    )


# ---- The graph ---------------------------------------------------------------


def test_a_producer_comes_once_before_all_its_consumers():
    """In one fixed order, however the jobs are asked for."""
    assert graph.every_job() == EVERY
    assert graph.plan([GROUPS]) == [DOWNLOAD, GROUPS]
    assert graph.plan([CALENDARS]) == [CALENDARS]
    assert graph.plan([REPORT, CONTACTS, GROUPS]) == [
        DOWNLOAD,
        GROUPS,
        CONTACTS,
        REPORT,
    ]
    assert graph.plan(set(EVERY)) == graph.plan(EVERY[::-1]) == EVERY


def test_a_producer_comes_first_wherever_its_module_is_listed(settings):
    """Here SYNC_MODULES lists the modules the other way round."""
    settings.SYNC_MODULES = PATHS[::-1]
    assert graph.plan([ROSTERS, GROUPS]) == [DOWNLOAD, ROSTERS, GROUPS]


def test_producers_of_producers_come_first(settings):
    """Each once, though the last needs the first in two ways."""
    chained = install_chain(settings)
    assert graph.plan(chained[2:]) == chained
