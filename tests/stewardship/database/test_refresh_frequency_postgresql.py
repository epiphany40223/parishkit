"""Full ParishSoft refresh frequency and the last-full-refresh status line."""

from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from django.db import IntegrityError
from django.db.models.functions import Now

from parishkit.stewardship.accounts import source_cadence_schema
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.source import cadence, production
from parishkit.stewardship.source.attempts import begin_refresh_attempt
from parishkit.stewardship.source.cadence import due_slots
from parishkit.stewardship.source.leases import release_source
from parishkit.stewardship.source.models import SourceCurrent, SourceMutationLease
from parishkit.stewardship.source.outcomes import scope_fingerprint
from parishkit.stewardship.source.production import produce_refreshes
from parishkit.stewardship.source.refresh_models import SourceRefreshTick
from parishkit.stewardship.source.refresh_status import full_refresh_status
from parishkit.stewardship.source.snapshots import promote_snapshot

from .auth_builders import unguarded
from .campaign_builders import change
from .source_builders import command, configured, permit
from .test_source_attempts_postgresql import setup, stage
from .test_source_requests_postgresql import claim

pytestmark = pytest.mark.django_db(transaction=True)
NOW = datetime(2026, 9, 11, 17, 23, 42, tzinfo=UTC)


@pytest.fixture(autouse=True)
def source_singletons():
    """Restore idle source seeds after the disposable database flush."""
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)


def with_schedule(tmp_path, **settings):
    """Apply refresh schedule settings through an ordinary configuration change.

    Returns ``configured``'s credential, store, base version and actor.
    """
    credential, store, version, actor = configured(tmp_path)
    integration = version.document()["sections"]["integrations"][0]
    settings = integration["values"]["settings"] | settings
    patch = [
        {
            "operation": "update",
            "section": "integrations",
            "id": integration["id"],
            "values": {"settings": settings},
        }
    ]
    applied = change(store, version, actor, patch)
    assert applied.state == "applied"
    return credential, store, version, actor


@contextmanager
def stored_before_1147():
    """Accept quick rules and times as a schedule stored before #1147 has them.

    A new or changed schedule may not hold them; one carried unchanged may
    (``content_trust.is_carried_schedule``), but the change path decides
    what is carried from its own base, so an outer ``trusted_content()``
    does not reach it. Inside this block every schedule counts as carried,
    so a test can apply one, as such a version came to be stored. Later
    changes carry it unchanged through the real rule.
    """
    with patch.object(source_cadence_schema, "is_carried_schedule", lambda rules: True):
        yield


def with_stored_schedule(tmp_path, **settings):
    """``with_schedule`` for settings only a version stored before #1147 holds."""
    with stored_before_1147():
        return with_schedule(tmp_path, **settings)


def with_frequency(tmp_path, frequency, nightly_time="02:00"):
    """Apply a full-refresh frequency through an ordinary configuration change."""
    return with_schedule(tmp_path, full_refresh=frequency, nightly_time=nightly_time)


def forged_tick(tick, **slot):
    """A raw tick row for ``tick``'s configuration, with ``slot``'s due and key."""
    return {
        "configuration_id": tick.configuration_id,
        "due_at": slot["due_at"],
        "timezone": tick.timezone,
        "nightly_time": slot.get("nightly_time") or tick.nightly_time,
        "slot_key": slot["slot_key"],
    }


def scope_of(tick):
    """The scope fingerprint the tick's request was scheduled under."""
    request = tick.command.request
    return scope_fingerprint(request.organization_id, request.window_digest)


@pytest.mark.parametrize(
    "frequency,due,count",
    [
        ("hourly", datetime(2026, 9, 11, 17, tzinfo=UTC), 1),
        ("quarter_hour", datetime(2026, 9, 11, 17, 15, tzinfo=UTC), 1),
    ],
)
def test_frequent_full_refresh_ticks_pass_the_sql_cadence_guard(
    tmp_path, monkeypatch, frequency, due, count
):
    """The scheduler's hourly or quarter-hour slot is what SQL accepts."""
    with_frequency(tmp_path, frequency)
    monkeypatch.setattr(production, "database_now", lambda: NOW)
    with scheduler_session() as guard:
        assert len(produce_refreshes(guard)) == count
    tick = SourceRefreshTick.objects.get(command__cause="nightly")
    assert tick.due_at == due


def test_sql_refuses_a_full_tick_off_its_frequency_boundary(tmp_path, monkeypatch):
    """Under an hourly frequency, a daily-time slot is not a valid full tick."""
    with_frequency(tmp_path, "hourly", nightly_time="00:30")
    monkeypatch.setattr(production, "database_now", lambda: NOW)
    with scheduler_session() as guard:
        produce_refreshes(guard)
        tick = SourceRefreshTick.objects.select_related("command").get(
            command__cause="nightly"
        )
        with (
            pytest.raises(IntegrityError, match="applied frequency"),
            work_transaction(),
        ):
            receipt = command(cause="nightly", actor_id=None)
            SourceRefreshTick.objects.create(
                command_id=receipt.command_id,
                configuration_id=tick.configuration_id,
                due_at=tick.due_at.replace(minute=30),
                timezone=tick.timezone,
                nightly_time=tick.nightly_time,
                slot_key=tick.slot_key,
            )


def cancelled():
    """A newer full refresh that the system cancelled before it ran."""
    run = TaskRun.objects.filter(pk=command().task_root_id)
    with unguarded():
        assert run.update(state="cancelled", updated_at=Now()) == 1


def test_full_refresh_status_reports_success_then_a_later_failure(tmp_path):
    """The status line names the last success and a failure only if newer."""
    assert full_refresh_status().succeeded_at is None
    credential, execution, source_claim, *_ = setup(tmp_path)
    assert full_refresh_status().running
    attempt = begin_refresh_attempt(execution, source_claim, credential)
    snapshot = stage(attempt, execution, source_claim)
    with execution.effect():
        promote_snapshot(snapshot.pk, source_claim, admit=permit, reconcile=permit)
    release_source(source_claim)
    execution.transition("complete")
    status = full_refresh_status()
    assert status.succeeded_at is not None
    assert status.failed_at is None and not status.running
    # One cancelled since, because the campaign needs other data, is no failure
    # (#4198), and it hides none below.
    cancelled()
    status = full_refresh_status()
    assert status.failed_at is None and status.failed_task_id is None
    # A later full refresh that fails is reported after the success.
    failing = claim(command())
    failing.transition("permanent_failure")
    status = full_refresh_status()
    assert status.failed_at is not None and status.failed_at > status.succeeded_at
    # The banner links straight to the failed run's task page.
    assert status.failed_task_id == failing.claim.run_id
    cancelled()
    assert full_refresh_status() == status


def test_daytime_full_refresh_tick_records_its_listed_time(tmp_path, monkeypatch):
    """At 13:23 parish time the 12:00 refresh is due, and SQL accepts its time (#465).

    The full tick names the listed time it fell due at.
    """
    with_schedule(tmp_path, full_refresh_times=["02:00", "12:00", "20:00"])
    monkeypatch.setattr(production, "database_now", lambda: NOW)
    with scheduler_session() as guard:
        assert len(produce_refreshes(guard)) == 1
    (tick,) = SourceRefreshTick.objects.all()
    assert tick.command.cause == "nightly" and tick.nightly_time == "12:00"
    assert tick.due_at == datetime(2026, 9, 11, 16, tzinfo=UTC)


def test_sql_refuses_a_full_tick_at_an_unlisted_time(tmp_path, monkeypatch):
    """A resolvable local time outside the applied list is not a full tick."""
    with_schedule(tmp_path, full_refresh_times=["02:00", "12:00"])
    monkeypatch.setattr(production, "database_now", lambda: NOW)
    with scheduler_session() as guard:
        produce_refreshes(guard)
        tick = SourceRefreshTick.objects.select_related("command__request").get(
            command__cause="nightly"
        )
        forged = due_slots(
            now=NOW,
            timezone=tick.timezone,
            nightly_time="02:00",
            scope_fingerprint=scope_of(tick),
            full_refresh_times=["02:00", "09:00"],
        )[0]
        assert forged.nightly_time == "09:00"
        with (
            pytest.raises(IntegrityError, match="not due under its applied cadence"),
            work_transaction(),
        ):
            receipt = command(cause="nightly", actor_id=None)
            SourceRefreshTick.objects.create(
                command_id=receipt.command_id,
                **forged_tick(
                    tick,
                    due_at=forged.due_at,
                    slot_key=forged.slot_key,
                    nightly_time="09:00",
                ),
            )


@pytest.mark.parametrize("delta_refresh", [None, "quarter_hour", "hourly"])
def test_no_stored_delta_cadence_creates_a_delta_tick(
    tmp_path, monkeypatch, delta_refresh
):
    """Quick updates were removed (#1147): whatever delta cadence a stored
    schedule names, or the old quarter-hour default, only the full slot runs."""
    with_schedule(
        tmp_path, **({} if delta_refresh is None else {"delta_refresh": delta_refresh})
    )
    monkeypatch.setattr(production, "database_now", lambda: NOW)
    with scheduler_session() as guard:
        assert len(produce_refreshes(guard)) == 1
    (tick,) = SourceRefreshTick.objects.all()
    assert tick.command.cause == "nightly"


def test_sql_still_refuses_a_delta_tick_its_cadence_does_not_schedule(
    tmp_path, monkeypatch
):
    """The guard is unchanged (no migration, #1147): with deltas off no delta
    tick is valid, so an older row's rules still hold."""
    with_schedule(tmp_path, delta_refresh="off")
    monkeypatch.setattr(production, "database_now", lambda: NOW)
    with scheduler_session() as guard:
        produce_refreshes(guard)
        tick = SourceRefreshTick.objects.select_related("command__request").get(
            command__cause="nightly"
        )
        quarter = cadence._slot(
            "delta",
            datetime(2026, 9, 11, 17, 15, tzinfo=UTC),
            None,
            timezone=tick.timezone,
            scope_fingerprint=scope_of(tick),
        )
        with (
            pytest.raises(IntegrityError, match="applied delta cadence"),
            work_transaction(),
        ):
            receipt = command(cause="delta", actor_id=None)
            SourceRefreshTick.objects.create(
                command_id=receipt.command_id,
                **forged_tick(tick, due_at=quarter.due_at, slot_key=quarter.slot_key),
            )
