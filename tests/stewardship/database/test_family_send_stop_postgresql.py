"""Stop this send (#531): a stop takes effect no later than the next email.

Each test runs the real restricted logins (scheduler, worker, mail) against
several synthetic Families with a fake provider, as the bulk send's tests
do, and records the stop through frozen file 0208's guard and effect, from
a live Administrator session. The one email being handed over when the stop
lands keeps its outcome; no email is sent twice; the Families the stop
skipped get nothing more from that send, until a schedule edit makes a new
one. See the background-processing spec, "Stopping a Family send".
"""

import json
import re
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from threading import Event, Thread
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.db.models import F
from django.urls import reverse
from django.utils.html import escape

from parishkit.stewardship.accounts import family_send_stop_commands as stops
from parishkit.stewardship.accounts.authority import AuthorityChanging
from parishkit.stewardship.accounts.installation_lock import INSTALLER_LOCK
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.catchup_preparation import prepare_batch
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.family_send_stop import current_epoch
from parishkit.stewardship.campaigns.runtime import _now, campaign_transaction
from parishkit.stewardship.campaigns.runtime_models import (
    ActivationCatchUpDemand,
    CatchUpCheckpoint,
)
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    delivery_bulk,
    family_mail_delivery_tasks,
    family_mail_dispatch,
    mail_queue_views,
)
from parishkit.stewardship.jobs.delivery_reads import SEND_STOPPED_TEXT
from parishkit.stewardship.jobs.dispatch import claim_hint
from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE
from parishkit.stewardship.jobs.family_mail_tasks import TASK_TYPE as PREPARE
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.send_progress import read_send

from ..policy_factory import address
from .activation_builders import activation_window
from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .automation_builders import paired
from .campaign_builders import campaign_clock, change, complete_empty_catchup
from .response_builders import activate_response_service
from .task_logins import task_login
from .test_catchup_preparation_postgresql import execution_arguments
from .test_family_mail_bulk_postgresql import (
    EXTRA,
    Provider,
    _expire_leases,
    _never,
    _one_batch,
    _reconciling,
    due,
    families,  # noqa: F401
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_schedule_planning_postgresql import add_reminders

pytestmark = pytest.mark.django_db(transaction=True)

STOPPED = "send_stopped"


def demote(session):
    """Make ``session``'s Administrator Staff in the stored rules, as only the
    owner could, leaving the session live."""
    email = (
        "SELECT lower(email) FROM stewardship_portal_user WHERE id=%s",
        [session.principal_id],
    )
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(*email)
        (address,) = cursor.fetchone()
        cursor.execute(
            "UPDATE stewardship_address_rule SET roles='[\"staff\"]'::jsonb "
            "WHERE email=%s AND role IS NULL",
            [address],
        )
        cursor.execute(
            "UPDATE stewardship_address_rule SET role='staff',"
            'roles=\'["ministry_leader", "staff"]\'::jsonb '
            "WHERE email=%s AND role IS NOT NULL",
            [address],
        )


def impact(definition, mode, cycle):
    """The counts a stop of ``definition``'s current send applies now."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_family_send_stop_impact_v1(%s,%s,%s,%s)",
            [definition.pk, definition.current_revision_id, mode, cycle],
        )
        value = cursor.fetchone()[0]
    return json.loads(value) if isinstance(value, str) else value


def stop(campaign, *, definition=None, unreached=0, changed=None):
    """Stop the current send of ``definition`` (the invitation by default).

    Recorded as the web's confirm records it: in the campaign's own
    transaction, from the newest live Administrator session, with the
    counts the guard requires. ``changed`` overrides row values, for the
    guard's refusals. Returns the stop row.
    """
    definition = definition or ScheduleDefinition.objects.get(kind="initial")
    login = PortalSession.objects.order_by("-authenticated_at").first()
    with campaign_transaction(campaign.pk, correlation_id=uuid4()) as (
        current,
        runtime,
    ):
        mode = runtime.mode
        cycle = current.production_cycle if mode == "production" else 0
        now = _now()
        values = dict(
            id=uuid4(),
            campaign_id=current.pk,
            definition_id=definition.pk,
            revision_id=definition.current_revision_id,
            mode=mode,
            production_cycle=cycle,
            rehearsal_epoch_id=current_epoch(current.pk, mode),
            session_id=login.pk,
            authenticated_at=login.authenticated_at,
            preview_at=now,
            expires_at=now + timedelta(minutes=4),
            expected_runtime_version=runtime.version,
            impact=impact(definition, mode, cycle) | {"unreached": unreached},
            actor_id=login.principal_id,
            correlation_id=uuid4(),
        )
        return FamilySendStop.objects.create(**(values | (changed or {})))


def stop_as_admin(campaign, **options):
    """``stop`` from a mail login's idle connection, then back to the login.

    The stop is an Administrator's, not the mail login's: step out of the
    mail role for it, as the pause tests do.
    """
    with connection.cursor() as cursor:
        cursor.execute("RESET SESSION AUTHORIZATION")
    try:
        return stop(campaign, **options)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch")


def retry_now(messages):
    """Make each held message's task due now (its 30-second hold is real
    time on the database clock), as only the owner could."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_task_run SET not_before=clock_timestamp() "
            "WHERE root_id = ANY(%s) AND state='retry_wait'",
            [[message.task_id for message in messages]],
        )


def assert_stopped(message):
    """``message`` was cancelled unsent and its occurrence skipped, as stopped."""
    message.refresh_from_db()
    occurrence = ScheduleOccurrence.objects.get(pk=message.semantic_key)
    assert message.state == "cancelled"
    assert (occurrence.state, occurrence.reason) == ("skipped", STOPPED)


def production(harness):
    """Switch the fixture to Production, with its catch-up done."""
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    return harness


@pytest.mark.parametrize("mode", ["testing", "production"])
def test_a_stop_mid_batch_sends_nothing_more(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    mode,
):
    """A stop after the batch's first send: the rest of the batch is not sent.

    The batch committed every message "submitting" before the first send.
    The pre-launch check reads the stop, so each later message is recorded
    definitely unsent (a hold that spends no attempt), and the per-task path
    then cancels it as send_stopped. The sent one keeps its outcome. In
    Testing every email went to the Testing recipient only.
    """
    harness, path = families
    if mode == "production":
        harness = production(harness)
    signed_in()
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as the first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = Provider(on_call=stop_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        assert len(provider.calls) == 1
        held = list(OutboxMessage.objects.exclude(state="delivered"))
        assert len(held) == EXTRA
        assert {message.state for message in held} == {"retry_wait"}
        assert all(_reconciling(message) for message in held)
        # The stop counted the whole batch as being sent: the first one was
        # still with the provider when it landed.
        recorded = FamilySendStop.objects.get()
        assert recorded.impact["sending"] == EXTRA + 1
        assert recorded.impact["skipped"] == recorded.impact["cancelled"] == 0
    # The per-task path, once each hold is due, cancels them; another bulk
    # pass and the hold retries send nothing.
    retry_now(held)
    with campaign_clock(due() + timedelta(hours=1)):
        for message in held:
            single(harness, path, message.task_id)
        send_all(harness, path)
    assert len(provider.calls) == 1
    for message in held:
        assert_stopped(message)
    sent = OutboxMessage.objects.get(state="delivered")
    assert ScheduleOccurrence.objects.get(pk=sent.semantic_key).state == "succeeded"
    if mode == "testing":
        assert set(provider.calls) == {("test@example.org",)}


def test_a_stop_cancels_prepared_messages_at_once(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Prepared, unused messages: the stop itself cancels each one and its
    task, and skips its occurrence, in the stop's own transaction; the
    counts it records are exactly those."""
    harness, path = families
    signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        assert OutboxMessage.objects.filter(state="pending").count() == EXTRA + 1
        recorded = stop(harness.campaign)
        assert recorded.impact == {
            "skipped": EXTRA + 1,
            "cancelled": EXTRA + 1,
            "sending": 0,
            "unknown": 0,
            "busy": 0,
            "unreached": 0,
        }
        for message in OutboxMessage.objects.all():
            assert_stopped(message)
        assert set(
            TaskRun.objects.filter(task_type=TASK_TYPE).values_list("state", flat=True)
        ) == {"cancelled"}
        send_all(harness, path)
        plan()
        # The panel's counts: everything stopped, nothing owed, not in
        # progress.
        counts = read_send(harness.campaign.pk, "testing", 0, _now())
    assert provider.calls == []
    assert counts.stopped == EXTRA + 1 and counts.stopped_at is not None
    assert counts.unplanned == 0 and not counts.in_progress


def test_a_stop_during_planning_plans_nothing_more(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Before any Family is planned, and again with preparation queued: the
    stop skips the queued work, and later sweeps, preparation and the
    database itself create nothing more for the stopped send."""
    harness, path = families
    signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    definition = ScheduleDefinition.objects.get(kind="initial")
    with campaign_clock(due()):
        # Planned, with preparation tickets queued but not run.
        plan()
        assert FamilyMailPreparation_count() == EXTRA + 1
        recorded = stop(harness.campaign)
        assert recorded.impact["skipped"] == EXTRA + 1
        assert recorded.impact["cancelled"] == 0
        assert set(ScheduleOccurrence.objects.values_list("state", "reason")) == {
            ("skipped", STOPPED)
        }
        assert set(
            TaskRun.objects.filter(task_type=PREPARE).values_list("state", flat=True)
        ) == {"cancelled"}
        prepare_all(harness)
        plan()
        send_all(harness, path)
    assert not OutboxMessage.objects.exists()
    assert provider.calls == []
    assert ScheduleOccurrence.objects.count() == EXTRA + 1
    # Beneath every planner: the database refuses a new occurrence of the
    # stopped send, and a claim of one of its occurrences.
    occurrence = ScheduleOccurrence.objects.first()
    with (
        pytest.raises(DatabaseError, match="was stopped"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "INSERT INTO stewardship_schedule_occurrence SELECT (r).* FROM "
            "(SELECT o AS r FROM stewardship_schedule_occurrence o "
            "WHERE o.id=%s) s",
            [occurrence.pk],
        )
    assert definition.current_revision_id == occurrence.revision_id


def FamilyMailPreparation_count():  # noqa: N802
    """How many preparation tickets planning queued."""
    from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation

    return FamilyMailPreparation.objects.count()


def test_a_stop_before_planning_owes_nothing(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Due, nobody planned yet: every Family is unreached, and stays so.

    In Production, where planning owes the send as soon as it is due (a
    Testing send owes nothing before its rehearsal starts).
    """
    harness, path = families
    harness = production(harness)
    signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        cycle = harness.campaign.production_cycle
        before = read_send(harness.campaign.pk, "production", cycle, _now())
        assert before.unplanned == EXTRA + 1 and before.in_progress
        recorded = stop(harness.campaign, unreached=before.unplanned)
        assert recorded.impact["skipped"] == 0
        plan()
        prepare_all(harness)
        send_all(harness, path)
        after = read_send(harness.campaign.pk, "production", cycle, _now())
    assert not ScheduleOccurrence.objects.exists()
    assert provider.calls == []
    # Nothing is in progress and no Family was emailed, but the panel still
    # shows the stopped send, so it can be sent to the rest (#2546).
    assert after is not None and not after.in_progress
    assert after.stopped_at is not None
    assert (after.sent, after.remaining) == (0, 0)


def test_a_stop_racing_a_send_never_sends_twice(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A stop on its own connection while a bulk send runs: every email is
    sent once or not at all, and after the stop commits at most the one
    email already being handed over is sent."""
    harness, path = families
    signed_in()
    _one_batch(monkeypatch)
    started, committed, after, errors = Event(), Event(), [], []

    def watch(count):
        """Note each send that reaches the provider after the stop committed."""
        started.set()
        if committed.is_set():
            after.append(count)

    def stopper():
        """Stop the send from another connection once the batch is sending.

        Its connection starts as the mail login (the test login's hook);
        the Administrator's stop steps out of it first.
        """
        try:
            assert started.wait(30)
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")
            stop(harness.campaign)
            committed.set()
        except Exception as error:  # noqa: BLE001
            errors.append(error)
        finally:
            connections.close_all()

    provider = Provider(on_call=watch, delay=0.3)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        thread = Thread(target=stopper)
        thread.start()
        send_all(harness, path)
        thread.join(60)
    assert not errors and committed.is_set()
    assert len(after) <= 1
    assert len(provider.keys) == len(set(provider.keys))
    delivered = OutboxMessage.objects.filter(state="delivered").count()
    assert delivered == len(provider.calls) < EXTRA + 1
    rest = list(OutboxMessage.objects.exclude(state="delivered"))
    retry_now(rest)
    with campaign_clock(due() + timedelta(hours=1)):
        for message in rest:
            single(harness, path, message.task_id)
    assert len(provider.calls) == delivered
    for message in rest:
        assert_stopped(message)


def test_a_crash_after_a_stop_never_resends(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A batch dies after its "submitting" commit and its first send; the
    stop lands meanwhile. Recovery records the batch delivery_unknown, as
    after any crash: nothing is resent, and the stop cancelled only work no
    worker held."""
    harness, path = families
    signed_in()
    provider = Provider()

    class Killed(BaseException):
        """Stands in for the process being killed mid-send."""

    def killed(*args, **kwargs):
        """Kill the consumer after sending, before any outcome is recorded."""
        provider(*args, **kwargs)
        raise Killed

    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", killed)
    real_finish = family_mail_dispatch.finish_submission
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", _never)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        with pytest.raises(Killed):
            send_all(harness, path)
        submitting = list(OutboxMessage.objects.filter(state="submitting"))
        assert submitting
        recorded = stop(harness.campaign)
    assert recorded.impact["sending"] == len(submitting)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", real_finish)
    _expire_leases()
    with campaign_clock(due()):
        for message in OutboxMessage.objects.exclude(state="delivered"):
            single(harness, path, message.task_id)
        send_all(harness, path)
    assert len(provider.calls) == 1
    unknown = {message.pk for message in submitting}
    for message in OutboxMessage.objects.all():
        message.refresh_from_db()
        if message.pk in unknown:
            assert message.state == "delivery_unknown"
        else:
            assert_stopped(message)


def test_a_schedule_edit_after_a_stop_emails_the_skipped_families(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Only a deliberate schedule edit emails the Families a stop skipped:
    its new revision is a new send, owed to every Family whose slot is not
    fulfilled; the one the stopped send reached is not emailed again."""
    harness, path = families
    signed_in()
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as the first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = Provider(on_call=stop_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    retry_now(OutboxMessage.objects.exclude(state="delivered"))
    with campaign_clock(due() + timedelta(hours=1)):
        for message in OutboxMessage.objects.exclude(state="delivered"):
            single(harness, path, message.task_id)
    reached = OutboxMessage.objects.get(state="delivered").family_id
    provider.on_call = None
    definition = ScheduleDefinition.objects.select_related("current_revision").get(
        kind="initial"
    )
    moved = definition.current_revision.values["date"]
    from datetime import date

    result = change(
        harness.service.store,
        harness.service.store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "schedules",
                "id": str(definition.pk),
                "values": {
                    "date": (date.fromisoformat(moved) + timedelta(days=1)).isoformat()
                },
            }
        ],
    )
    assert result.state == "applied"
    definition.refresh_from_db()
    with campaign_clock(definition.current_revision.due_at):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    again = OutboxMessage.objects.filter(
        semantic_key__in=ScheduleOccurrence.objects.filter(
            revision_id=definition.current_revision_id
        ).values("pk")
    )
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    assert reached not in {message.family_id for message in again}
    assert len(provider.calls) == 1 + EXTRA


def test_the_stop_guard_admits_only_an_exact_live_administrator_stop(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """Without the locks, from another actor or session, with other counts,
    an expired or overlong preview, another mode or cycle, or a second time,
    the guard refuses the stop and nothing changes. A stop is never changed
    or removed."""
    harness, _ = families
    signed_in()
    with campaign_clock(due()):
        plan()
        definition = ScheduleDefinition.objects.get(kind="initial")
        login = PortalSession.objects.order_by("-authenticated_at").first()
        with (
            pytest.raises(DatabaseError, match="ordered web owner"),
            transaction.atomic(),
        ):
            FamilySendStop.objects.create(
                id=uuid4(),
                campaign_id=harness.campaign.pk,
                definition_id=definition.pk,
                revision_id=definition.current_revision_id,
                mode="testing",
                production_cycle=0,
                session_id=login.pk,
                authenticated_at=login.authenticated_at,
                preview_at=_now(),
                expires_at=_now() + timedelta(minutes=4),
                expected_runtime_version=1,
                impact={},
                actor_id=login.principal_id,
                correlation_id=uuid4(),
            )
        now = _now()
        for changed, message in (
            ({"actor_id": uuid4()}, "live Admin session"),
            ({"session_id": uuid4()}, "live Admin session"),
            ({"impact": {"skipped": 0, "unreached": 0}}, "changed"),
            ({"preview_at": now - timedelta(minutes=6)}, "stale or blocked"),
            ({"expires_at": now + timedelta(minutes=6)}, "stale or blocked"),
            ({"mode": "production"}, "stale or blocked"),
            ({"production_cycle": 1, "mode": "production"}, "stale or blocked"),
            ({"expected_runtime_version": 999}, "stale or blocked"),
            ({"revision_id": uuid4()}, "stale or blocked"),
            ({"rehearsal_epoch_id": None}, "stale or blocked"),
        ):
            with pytest.raises(DatabaseError, match=message):
                stop(harness.campaign, changed=changed)
        assert set(ScheduleOccurrence.objects.values_list("state", flat=True)) == {
            "pending"
        }
        recorded = stop(harness.campaign)
        with pytest.raises(DatabaseError, match="family_send_stop_once"):
            stop(harness.campaign)
        for statement in (
            "UPDATE stewardship_family_send_stop SET impact='{}' WHERE id=%s",
            "DELETE FROM stewardship_family_send_stop WHERE id=%s",
        ):
            with (
                pytest.raises(DatabaseError, match="immutable"),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(statement, [recorded.pk])
        # A live session whose actor is no longer an Administrator: the
        # guard's own refusal, which the page answers as the closed one
        # rather than as signed out (#531 review).
        demote(login)
        with pytest.raises(DatabaseError, match="requires an Administrator"):
            stop(harness.campaign)
    assert not AuditEvent.objects.filter(event_type="family_send_stopped").exists()


PAGE = "/admin/mail/queue/"
HISTORY = "/admin/mail/family-history/"


def post(client, **fields):
    """Post one Stop this send step to the Mail queue page, as its forms do."""
    return client.post(
        PAGE, {"csrfmiddlewaretoken": client.cookies["pk_admin_csrf"].value, **fields}
    )


def token_of(response):
    """The preview's signed binding, from its Confirm form."""
    return re.search(r'name="token" value="([^"]+)"', response.content.decode())[1]


def test_the_mail_queue_previews_and_stops_a_send_in_place(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The button, the preview and its counts, Cancel, Confirm, the panel's
    Stopped line and count, the audit event, a replay and the refusals.

    Nothing moves between the preview and the confirmation, so the counts
    the stop applies are exactly the preview's, and they are what it
    cancelled.
    """
    harness, path = families
    admin, _ = signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    offer = 'value="stop_preview"'
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        page = admin.get(PAGE)
        assert page.status_code == 200 and offer in page.content.decode()
        preview = post(admin, action="stop_preview")
        assert preview.status_code == 200
        body = preview.content.decode()
        assert "data-stop-preview" in body and str(stops.CAUTION) in body
        # An invitation's reminders wait too (#531 review).
        assert escape(str(stops.REMINDERS_WAIT)) in body
        token = token_of(preview)
        counted = stops.binding(token)["impact"]
        assert counted == {
            "skipped": EXTRA + 1,
            "cancelled": EXTRA + 1,
            "sending": 0,
            "unknown": 0,
            "busy": 0,
            "unreached": 0,
        }
        # Cancel only closes the preview.
        cancelled = post(admin, action="stop_cancel")
        assert cancelled.status_code == 200
        assert "data-stop-preview" not in cancelled.content.decode()
        assert not FamilySendStop.objects.exists()
        # A malformed form or token is refused in place; nothing is stopped.
        assert post(admin, action="stop_confirm", token=token + "x").status_code == 400
        assert post(admin, action="stop_nothing").status_code == 400
        assert post(admin, action="stop_preview", token=token).status_code == 400
        assert not FamilySendStop.objects.exists()
        done = post(admin, action="stop_confirm", token=token)
        assert done.status_code == 200 and "data-stop-done" in done.content.decode()
        recorded = FamilySendStop.objects.get()
        assert recorded.impact == counted
        assert (
            OutboxMessage.objects.filter(state="cancelled").count()
            == (counted["cancelled"])
        )
        assert (
            ScheduleOccurrence.objects.filter(state="skipped", reason=STOPPED).count()
            == (counted["skipped"])
        )
        [event] = AuditEvent.objects.filter(event_type="family_send_stopped")
        assert event.subject_id == recorded.pk
        assert event.actor_id == recorded.actor_id
        assert event.auditcontext.context == {
            "outcome": "succeeded",
            "count": counted["skipped"],
        }
        # The panel says who stopped it and counts the stopped emails; the
        # button is gone.
        after = admin.get(PAGE).content.decode()
        assert "data-send-stopped" in after and offer not in after
        assert "admin@example.org" in after
        # An exact replay returns the stop it made and records nothing.
        assert post(admin, action="stop_confirm", token=token).status_code == 200
        assert FamilySendStop.objects.count() == 1
        assert AuditEvent.objects.filter(event_type="family_send_stopped").count() == 1
        # Nothing is left to stop.
        refused = post(admin, action="stop_preview")
        assert refused.status_code == 409
        assert 'data-stop-refused="changed"' in refused.content.decode()
        send_all(harness, path)
    assert provider.calls == []


def test_a_stop_beside_another_change_says_that_the_site_is_busy(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """Confirmed while the installer applies a change (#4091): refused in place,
    with the button still there, and the next try stops the send."""
    admin, _ = signed_in()
    other = connection.copy()
    with campaign_clock(due()):
        plan()
        token = token_of(post(admin, action="stop_preview"))
        try:
            with other.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s,%s)", INSTALLER_LOCK)
            busy = post(admin, action="stop_confirm", token=token)
        finally:
            other.close()
        body = busy.content.decode()
        assert busy.status_code == 409 and 'data-stop-refused="changed"' in body
        assert f"{escape(stops.SITE_BUSY)} Nothing was stopped." in body
        assert 'value="stop_preview"' in body
        assert not FamilySendStop.objects.exists()
        again = token_of(post(admin, action="stop_preview"))
        assert post(admin, action="stop_confirm", token=again).status_code == 200
    assert FamilySendStop.objects.count() == 1


def test_a_stop_while_the_settings_file_is_ahead_says_so_too(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Between the installer's switch and its activation (#4091) no page can be
    drawn: the refusal waits until the change is applied, and is not lost."""
    harness, _ = families
    store, met = harness.service.store, []
    admin, _ = signed_in()
    with campaign_clock(due()):
        plan()
        token = token_of(post(admin, action="stop_preview"))
        base, admit = store.active(), mail_queue_views._principal

        def admitted(*args, **kwargs):
            """The change is applied once the first admission has met it."""
            try:
                return admit(*args, **kwargs)
            except AuthorityChanging:
                met.append(True)
                store.select(base)
                raise

        monkeypatch.setattr(mail_queue_views, "_principal", admitted)
        with activation_window(store):
            busy = post(admin, action="stop_confirm", token=token)
    assert met == [True] and busy.status_code == 409
    assert f"{escape(stops.SITE_BUSY)} Nothing was stopped." in busy.content.decode()
    assert not FamilySendStop.objects.exists()


def test_an_expired_or_overtaken_preview_stops_nothing(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A preview older than its five minutes, or one whose send a schedule
    edit replaced, is refused in place (409) and stops nothing."""
    harness, _ = families
    admin, _ = signed_in()
    with campaign_clock(due()):
        plan()
        token = token_of(post(admin, action="stop_preview"))
        later = _now() + timedelta(minutes=6)
        monkeypatch.setattr(stops, "_now", lambda: later)
        expired = post(admin, action="stop_confirm", token=token)
        assert expired.status_code == 409
        assert 'data-stop-refused="changed"' in expired.content.decode()
        monkeypatch.undo()
        definition = ScheduleDefinition.objects.select_related("current_revision").get(
            kind="initial"
        )
        moved = definition.current_revision.values["date"]
        from datetime import date

        result = change(
            harness.service.store,
            harness.service.store.active(),
            uuid4(),
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(definition.pk),
                    "values": {
                        "date": (
                            date.fromisoformat(moved) + timedelta(days=1)
                        ).isoformat()
                    },
                }
            ],
        )
        assert result.state == "applied"
        overtaken = post(admin, action="stop_confirm", token=token)
        assert overtaken.status_code == 409
    assert not FamilySendStop.objects.exists()


def test_only_an_administrator_may_stop_a_send(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """Staff, who may not pause live delivery, are refused the page's steps
    (403) and stop nothing."""
    harness, _ = families
    store = auth_service.store
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address("reader@example.org", roles=("staff",)),
            }
        ],
    )
    google[0]["email"] = "reader@example.org"
    reader, _ = signed_in()
    with campaign_clock(due()):
        plan()
        for action in ("stop_preview", "stop_confirm", "stop_cancel"):
            fields = {"token": "x"} if action == "stop_confirm" else {}
            assert post(reader, action=action, **fields).status_code == 403
    assert not FamilySendStop.objects.exists()


def test_pk_admin_post_stops_a_send_as_the_page_does(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """``pk-admin get mail_queue`` offers Stop this send; posting it draws
    the page's review with its counts, changing nothing; its Stop needs
    ``--yes`` (a privileged action) and records the stop and the page's
    event once, and the same form again records nothing more (#2780)."""
    from .admin_cli_helpers.generic import form
    from .admin_cli_helpers.generic import runner as generic_runner
    from .test_admin_generic_postgresql import page_out

    harness, _ = families
    run = generic_runner(auth_service, monkeypatch, tmp_path, harness.rings)
    _, secret, _ = paired(auth_service)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        code, queue, summary = page_out(run, "get", "mail_queue", secret=secret)
        assert code == 0, summary
        assert form(queue, "stop_preview")["available"]
        code, review, summary = page_out(
            run,
            "post",
            "--from",
            run.save(queue, "queue"),
            "--form",
            "stop_preview",
            secret=secret,
        )
        assert code == 0, summary
        assert form(review, "stop_confirm")["available"]
        assert not FamilySendStop.objects.exists()
        saved = run.save(review, "review")
        argv = ("post", "--from", saved, "--form", "stop_confirm")
        code, _, summary = page_out(run, *argv, secret=secret)
        assert code == 4 and summary["error"]["code"] == "confirmation_required"
        assert not FamilySendStop.objects.exists()
        for _ in range(2):
            code, _, summary = page_out(run, *argv, "--yes", secret=secret)
            assert code == 0, summary
        recorded = FamilySendStop.objects.get()
        assert recorded.impact["skipped"] == EXTRA + 1
        assert AuditEvent.objects.filter(event_type="family_send_stopped").count() == 1


def stop_after_first_send(harness, monkeypatch):
    """A provider whose first send lands, then the invitation is stopped."""
    _one_batch(monkeypatch)

    def stop_after_first(count):
        """Stop the send as soon as the first message is sent."""
        if count == 1:
            stop_as_admin(harness.campaign)

    provider = Provider(on_call=stop_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    return provider


def first_reminder(harness):
    """Add three reminders; return the first one's due time."""
    rows = add_reminders(harness.service.store, harness.campaign, uuid4())
    return ScheduleDefinition.objects.get(
        pk=UUID(rows[0]["id"])
    ).current_revision.due_at


def test_reminders_behind_an_invitation_stopped_before_planning_wait(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A stopped invitation that never reached a Family holds its reminders.

    In Production, the invitation is stopped before any Family is planned.
    At the first reminder's due time planning holds every Family's reminder
    (the invitation was never delivered), so the reminder send counts them
    as waiting, not remaining, and is not in progress (#531 review).
    """
    harness, path = families
    harness = production(harness)
    signed_in()
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    invitation = due()
    reminder = first_reminder(harness)
    cycle = harness.campaign.production_cycle
    with campaign_clock(invitation):
        before = read_send(harness.campaign.pk, "production", cycle, _now())
        stop(harness.campaign, unreached=before.unplanned)
    with campaign_clock(reminder):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        counts = read_send(harness.campaign.pk, "production", cycle, _now())
    assert provider.calls == []
    assert counts.kind == "reminder"
    assert (counts.remaining, counts.waiting) == (0, EXTRA + 1)
    assert not counts.in_progress


def test_reminders_behind_an_invitation_stopped_mid_send_wait(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Stopped after one Family was emailed: only that Family's reminder is
    owed.

    The other Families' invitations were cancelled as send_stopped, so
    planning holds their reminders; the reminder send counts them as
    waiting, and only the reached Family's reminder as remaining.
    """
    harness, path = families
    signed_in()
    invitation = due()
    reminder = first_reminder(harness)
    provider = stop_after_first_send(harness, monkeypatch)
    with campaign_clock(invitation):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    held = list(OutboxMessage.objects.exclude(state="delivered"))
    retry_now(held)
    with campaign_clock(invitation + timedelta(hours=1)):
        for message in held:
            single(harness, path, message.task_id)
    for message in held:
        assert_stopped(message)
    provider.on_call = None
    with campaign_clock(reminder):
        plan()
        counts = read_send(harness.campaign.pk, "testing", 0, _now())
        assert counts.kind == "reminder"
    # Planning made every Family's reminder, and holds the five whose
    # invitation the stop cancelled: only the reached Family's is
    # remaining, so the send finishes once that one is sent.
    assert (counts.remaining, counts.unprepared, counts.waiting) == (1, 1, EXTRA)
    assert counts.in_progress
    reminders = ScheduleOccurrence.objects.filter(definition__kind="reminder")
    assert reminders.count() == EXTRA + 1
    assert len(provider.calls) == 1


def test_a_testing_stop_ends_with_its_rehearsal(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """A Testing stop holds only during the rehearsal it was made in.

    Stopped before planning, the rehearsal plans nothing. A go-live that is
    cancelled or withdrawn starts a new rehearsal (the go-live clears the
    old one, and its cleanup deletes the old rehearsal's occurrences, never
    a stop): planning then owes the send again, the old stop is kept as a
    record, and the new rehearsal can be stopped on its own (#531 review).
    """
    from parishkit.stewardship.campaigns.rehearsals import (
        invalidate_rehearsal,
        release_rehearsal_gate,
    )

    harness, _ = families
    signed_in()
    campaign = harness.campaign
    with campaign_clock(due()):
        old = stop(campaign)
        assert old.rehearsal_epoch_id is not None
        plan()
        assert not ScheduleOccurrence.objects.exists()
        invalidate_rehearsal(campaign_id=campaign.pk, admit=lambda _: True)
        release_rehearsal_gate(campaign_id=campaign.pk, admit=lambda _: True)
        epoch = RehearsalEpoch.objects.create(campaign=campaign)
        CampaignCredentialState.objects.update(
            rehearsal_epoch=epoch, version=F("version") + 1
        )
        # The new rehearsal owes the send again; it is not stopped.
        owed = read_send(campaign.pk, "testing", 0, _now())
        assert owed.stopped_at is None and owed.unplanned == EXTRA + 1
        plan()
        assert ScheduleOccurrence.objects.count() == EXTRA + 1
        assert FamilySendStop.objects.get() == old
        again = stop(campaign)
        assert again.rehearsal_epoch_id == epoch.pk
        assert (again.impact["skipped"], again.impact["unreached"]) == (EXTRA + 1, 0)
    # A Production stop never names a rehearsal, whatever the credentials do.
    assert current_epoch(campaign.pk, "production") is None


def test_an_unknown_count_of_families_not_reached_is_not_known_yet(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """While the Family list is refreshed, the page says "not known yet" for
    the Families not reached, never 0, and the stop records that count as
    null (#531 review)."""
    harness, _ = families
    admin, _ = signed_in()
    for name in ("read_send", "count_send"):
        real = getattr(stops, name)

        def unknown(*args, _real=real, **kwargs):
            """The real counts, with the Families planning owes unknown."""
            counts = _real(*args, **kwargs)
            return None if counts is None else replace(counts, unplanned=None)

        monkeypatch.setattr(stops, name, unknown)
    with campaign_clock(due()):
        plan()
        preview = post(admin, action="stop_preview")
        body = preview.content.decode()
        assert "Families with no email planned yet: not known yet" in body
        assert "Families with no email planned yet: 0" not in body
        token = token_of(preview)
        assert stops.binding(token)["impact"]["unreached"] is None
        done = post(admin, action="stop_confirm", token=token)
        assert done.status_code == 200 and "data-stop-done" in done.content.decode()
        # Family email history can then only say the least it was (#3741).
        history = admin.get(HISTORY).content.decode()
        assert f"<dt>Stopped</dt><dd>At least {EXTRA + 1}</dd>" in history
    assert FamilySendStop.objects.get().impact["unreached"] is None


def test_family_email_history_shows_a_stopped_send(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """Its row says Stopped, counts the Families skipped and links to the
    Mail queue's Send to the rest line (#3741), all as the web login."""
    harness, _ = families
    admin, _ = signed_in()

    def history():
        """The history page, as the web login serves it."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = admin.get(HISTORY)
        assert page.status_code == 200
        return page.content.decode()

    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        assert "<dt>Stopped</dt>" not in history()
        stop(harness.campaign)
        after = history()
    assert '<span class="cell-detail">Stopped <time' in after
    assert f"<dt>Stopped</dt><dd>{EXTRA + 1}</dd>" in after
    assert f'href="{PAGE}#send-stop"' in after
    assert "In progress" not in after


def test_a_stop_refusal_names_another_administrator_only_for_their_preview(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Only another Administrator's preview is "belongs to another
    Administrator"; any other permission refusal, including the guard's own
    finding that the actor is no longer an Administrator, is the closed
    refusal; a session the guard finds ended mid-way is the signed-out
    refusal (#531 review). Nothing is stopped by any of them."""
    harness, _ = families
    admin, _ = signed_in()
    with campaign_clock(due()):
        plan()
        token = token_of(post(admin, action="stop_preview"))
        real = stops.principal
        monkeypatch.setattr(
            stops, "principal", lambda *_: SimpleNamespace(identity=uuid4())
        )
        foreign = post(admin, action="stop_confirm", token=token)
        assert foreign.status_code == 403
        assert 'data-stop-refused="denied"' in foreign.content.decode()

        def refused(*_):
            """A permission refusal that is not about the preview's owner."""
            raise PermissionError("Not this one.")

        monkeypatch.setattr(stops, "principal", refused)
        closed = post(admin, action="stop_confirm", token=token)
        assert closed.status_code == 403
        assert "data-stop-refused" not in closed.content.decode()
        monkeypatch.setattr(stops, "principal", real)
        real_instant = stops.sign_in_instant
        # The guard's own live-session check: the sign-in it is given is not
        # the session's, as after a sign-in ended between check and write.
        monkeypatch.setattr(
            stops, "sign_in_instant", lambda caller: _now() - timedelta(days=1)
        )
        ended = post(admin, action="stop_confirm", token=token)
        assert ended.status_code == 403
        assert 'data-stop-refused="signed_out"' in ended.content.decode()
        monkeypatch.setattr(stops, "sign_in_instant", real_instant)
        # The guard's other permission refusal, an actor no longer an
        # Administrator after the page's checks passed, is the closed
        # refusal, not the signed-out one.
        token = token_of(post(admin, action="stop_preview"))
        refusals = []
        real_refusal = mail_queue_views._guard_refusal

        def guard_refusal(error):
            """The real classification, recorded."""
            refusals.append(real_refusal(error))
            return refusals[-1]

        monkeypatch.setattr(mail_queue_views, "_guard_refusal", guard_refusal)
        demoted = []

        def demoting(*args, **kwargs):
            """The real sign-in instant, read as the demotion lands."""
            if not demoted:
                demoted.append(True)
                demote(PortalSession.objects.order_by("-authenticated_at").first())
            return real_instant(*args, **kwargs)

        monkeypatch.setattr(stops, "sign_in_instant", demoting)
        lost = post(admin, action="stop_confirm", token=token)
        assert refusals == ["denied"]
        assert lost.status_code == 403
        assert "data-stop-refused" not in lost.content.decode()
    assert not FamilySendStop.objects.exists()
    assert not AuditEvent.objects.filter(event_type="family_send_stopped").exists()


def test_a_stopped_sends_email_is_not_sent_again(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Sent mail offers no resend of a stopped send's email, says why, and
    refuses one on the page (``pk-admin post`` posts the same form); Send
    again leaves it out (#531 review; pending the Administrator's
    decision)."""
    from parishkit.stewardship.jobs.delivery_resolution_models import (
        DeliveryResolution,
    )

    harness, path = families
    admin, _ = signed_in()
    _one_batch(monkeypatch)
    failed = Provider(Status.PERMANENT)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", failed)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        # One Family's invitation fails for good before the stop.
        first = OutboxMessage.objects.order_by("created_at", "id").first()
        single(harness, path, first.task_id)
        first.refresh_from_db()
        assert first.state == "permanent_failure"
        assert first.pk in {
            row["id"] for row in delivery_bulk.candidates("retry_failed")
        }
        offer = 'name="action" value="retry_failed"'
        assert offer in admin.get(f"/admin/mail/sent/{first.pk}/").content.decode()
        stop(harness.campaign)
        page = admin.get(f"/admin/mail/sent/{first.pk}/").content.decode()
        assert escape(str(SEND_STOPPED_TEXT)) in page
        assert offer not in page
        assert delivery_bulk.candidates("retry_failed") == []
        response = admin.post(
            f"/admin/mail/sent/{first.pk}/resolution/",
            {
                "command_id": str(uuid4()),
                "expected_version": str(first.version),
                "action": "retry_failed",
                "note": "checked",
            },
            HTTP_X_CSRFTOKEN=admin.cookies["pk_admin_csrf"].value,
        )
        assert response.status_code == 409
        assert escape(str(SEND_STOPPED_TEXT)) in response.content.decode()
    first.refresh_from_db()
    assert first.state == "permanent_failure"
    assert not DeliveryResolution.objects.exists()


def test_the_inspection_login_reads_the_resume_plan_with_a_stop(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """The inspection login (#2148) reads the paused-delivery resume plan and
    its summary, both granted to it, while a stopped Production send is in
    them. A view checks EXECUTE on the stop predicate it calls against the
    login querying it, so PUBLIC keeps EXECUTE on that invoker (#531
    review); the stop and credentials tables' own grants decide what it
    reads."""
    from parishkit.stewardship import inspect_login

    harness = production(families[0])
    signed_in()
    login = inspect_login.INSPECT_LOGIN
    with campaign_clock(due()):
        plan()
        recorded = stop(harness.campaign)
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_campaign SET delivery_paused=true,"
                "pause_version=pause_version+1,paused_at=now(),pause_actor_id=%s "
                "WHERE id=%s",
                [recorded.actor_id, harness.campaign.pk],
            )
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            inspect_login.ensure_inspect_login(
                cursor, "test inspection login", connection.settings_dict["NAME"]
            )
            inspect_login.grant_inspect(cursor)
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SET SESSION AUTHORIZATION {login}")
                cursor.execute(
                    "SELECT reason,disposition "
                    "FROM stewardship_delivery_family_recovery"
                )
                rows = cursor.fetchall()
                cursor.execute(
                    "SELECT count(*) FROM stewardship_delivery_family_recovery_summary"
                )
                summaries = cursor.fetchone()[0]
        finally:
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")
                cursor.execute(f"DROP OWNED BY {login}")
                cursor.execute(f"DROP ROLE {login}")
    # Every Family's invitation is in the plan: the stop already skipped
    # it, so the plan leaves it unchanged, as stopped.
    assert rows and set(rows) == {(STOPPED, "unchanged")}
    assert summaries == 1


@contextmanager
def catching_up(harness):
    """Go live at the invitation's due time, its catch-up one Family in.

    Yields ``finish``, which runs the rest of the same claimed catch-up as
    the real worker login does.
    """
    activate_response_service(harness)
    demand = ActivationCatchUpDemand.objects.get(completed_at__isnull=True)
    execution = claim_hint(**execution_arguments(demand))

    def finish():
        """Prepare every other Family, then complete the catch-up."""
        with task_login(ServiceRole.WORKER, exact=True):
            execution.handler.execute(execution)
        demand.refresh_from_db()
        assert demand.completed_at is not None

    with maintain_execution(execution):
        with execution.effect():
            prepare_batch(demand, execution.claim)
        assert CatchUpCheckpoint.objects.count() == 1
        yield finish


def test_a_stop_waits_for_go_lives_catch_up(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Half way through go-live's catch-up a stop is refused, on the page and
    for a preview already made; once the catch-up completes, the button is
    offered and the stop is recorded (#3722)."""
    harness, _ = families
    with campaign_clock(due()), catching_up(harness) as finish:
        admin, _ = signed_in()
        page = admin.get(PAGE).content.decode()
        # In its place, greyed, with the reason.
        assert 'value="stop_preview"' in page and 'id="send-stop-reason"' in page
        refused = post(admin, action="stop_preview")
        assert refused.status_code == 409
        assert escape(str(stops.STILL_PREPARING)) in refused.content.decode()
        # The confirmation checks it too, whatever preview it is given.
        with monkeypatch.context() as patch:
            patch.setattr(stops, "stop_waits", lambda *args: False)
            token = token_of(post(admin, action="stop_preview"))
        refused = post(admin, action="stop_confirm", token=token)
        assert refused.status_code == 409
        assert escape(str(stops.STILL_PREPARING)) in refused.content.decode()
        assert not FamilySendStop.objects.exists()
        finish()
        fragment = admin.get(PAGE + "status/").content.decode()
        assert "send-stop-reason" not in fragment
        assert 'value="stop_preview"' in fragment
        planned = ScheduleOccurrence.objects.filter(state="pending").count()
        assert planned
        token = token_of(post(admin, action="stop_preview"))
        done = post(admin, action="stop_confirm", token=token)
        assert done.status_code == 200
        recorded = FamilySendStop.objects.get()
        assert recorded.mode == "production"
        assert recorded.impact["skipped"] == planned
        assert not ScheduleOccurrence.objects.filter(state="pending").exists()


def test_live_delivery_can_be_paused_during_go_lives_catch_up(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
):
    """What the refused stop points to works meanwhile: a pause is recorded
    half way through the catch-up, which still completes; Resume is offered
    only then (#3722)."""
    harness, _ = families
    path = reverse("admin:delivery_control")
    with campaign_clock(due()), catching_up(harness) as finish:
        admin, _ = signed_in()

        def step(**fields):
            """Post one step to Pause and resume mail."""
            token = admin.cookies["pk_admin_csrf"].value
            return admin.post(path, {"csrfmiddlewaretoken": token, **fields})

        preview = step(action="preview_pause", reason="Wrong content")
        assert preview.status_code == 200
        [token] = re.findall(
            r'name="preview" value="([^"]+)"', preview.content.decode()
        )
        assert step(action="confirm", preview=token).status_code in {200, 302, 303}
        harness.campaign.refresh_from_db()
        assert harness.campaign.delivery_paused
        # Resume waits too, drawn unavailable with its reason until then.
        page = admin.get(path)
        assert page.context["resume_waits"] and not page.context["resume_available"]
        assert 'id="resume-unavailable-reason"' in page.content.decode()
        # Sent anyway, the preview is refused in the same words (#4111).
        refused = step(action="preview_resume", reason="Too early")
        assert refused.status_code == 409
        said = "Resume is available once all mail is prepared after going live."
        assert refused.content.decode().count(said) == 2
        assert "This information changed" not in refused.content.decode()
        finish()
        page = admin.get(path)
        assert page.context["resume_available"] and not page.context["resume_waits"]
