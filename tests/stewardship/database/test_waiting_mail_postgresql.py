"""Receipts and other emails go out while a send lasts (#4104).

The real scheduler scan publishes the hints, and one mail process takes an
invitation's hint through the real broker entry point. A fake provider stands
in for Gmail. The hints of the other emails are never taken, as in a long
send: they expire unread behind the invitations' hints.
"""

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Thread
from time import monotonic
from uuid import uuid4

import pytest
from django.db import connections

from parishkit.stewardship import family_delivery_process
from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
    ProviderHealth,
)
from parishkit.stewardship.jobs import (
    family_mail_bulk,
    family_mail_delivery_tasks,
    operational_mail_tasks,
)
from parishkit.stewardship.jobs.broker import HINT_TASK, build_broker
from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage
from parishkit.stewardship.jobs.scanning import RecentHints
from parishkit.stewardship.jobs.scheduler import (
    scan_newest,
    scan_once,
    scheduler_session,
)

from .auth_builders import unguarded
from .campaign_builders import campaign_clock
from .family_mail_builders import claim
from .task_logins import task_login
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    EXTRA,
    ON,
    Provider,
    due,
    families,
    plan,
    prepare_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_leader_email_bulk_postgresql import Provider as LeaderProvider
from .test_leader_email_bulk_postgresql import (  # noqa: F401
    address,
    leaders,
    mail_ready,
    prepared,
)
from .test_operational_fanout_postgresql import consume, schedule
from .test_receipt_dispatch_postgresql import begin, receipt

pytestmark = pytest.mark.django_db(transaction=True)
UNKNOWN = FamilyDeliveryStatus.UNKNOWN


def alerts(store):
    """The alert emails of a new problem, prepared by the real worker."""
    record_observation(
        IncidentKind.STORAGE_INTEGRITY,
        level=IncidentLevel.CRITICAL,
        policy=IncidentPolicy(),
    )
    (identifier,) = schedule()
    assert consume(identifier, store)
    messages = list(OutboxMessage.objects.filter(purpose="operational"))
    assert messages
    return messages


def published(store):
    """The hints of one real scheduler loop, in the queue's order."""
    owner = delivery_handler(store, scheduler=True)
    options = dict(
        handlers={TASK_TYPE: owner},
        recent=RecentHints(drained=frozenset({TASK_TYPE})),
    )
    hints = []
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        scan_newest(guard, publish=hints.append, **options)
        scan_once(guard, publish=hints.append, **options)
    return [hint.run_id for hint in hints]


def process(store, path, private=None):
    """One mail process, as its container builds it."""
    owner = delivery_handler(
        store,
        private=private,
        public_origin="http://localhost:8000",
        credential_path=path,
        bulk=ON,
    )
    return build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-password",
        service=ServiceRole.MAIL_DISPATCH,
        handlers={TASK_TYPE: owner},
    )


def take(runtime, run_id):
    """The process takes one hint from the queue."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        runtime.app.tasks[HINT_TASK].run(str(run_id))
    connections.close_all()


def behind(statement, *values):
    """Change the database from another connection, as somebody else would."""
    other = connections["default"].copy(alias="somebody-else")
    try:
        with other.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute("SET session_replication_role = replica")
            cursor.execute(statement, values)
    finally:
        other.close()


def together(harness, path, hints):
    """As many processes as there are ``hints`` take one each, all at once."""
    start, errors = Barrier(len(hints)), []

    def run(runtime, hint):
        """One process takes its hint, together with the others."""
        try:
            start.wait(60)
            runtime.app.tasks[HINT_TASK].run(str(hint))
        except Exception as error:  # noqa: BLE001
            errors.append(error)
        finally:
            connections.close_all()

    store = harness.service.store
    threads = [
        Thread(target=run, args=(process(store, path, harness.rings.private), hint))
        for hint in hints
    ]
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        connections.close_all()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
    assert not errors


def purposes(hints):
    """What each hinted email is."""
    kinds = dict(OutboxMessage.objects.values_list("task_id", "purpose"))
    return [kinds[run_id] for run_id in hints]


def states(purpose):
    """How the emails of one kind stand."""
    return Counter(
        OutboxMessage.objects.filter(purpose=purpose).values_list("state", flat=True)
    )


def sent_once(provider):
    """No email went to the provider twice."""
    assert len(provider.keys) == len(set(provider.keys))


@pytest.fixture
def send(families, monkeypatch):  # noqa: F811
    """Prepared invitations and a Family's receipt, all due, in Testing."""
    harness, path = families
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        message = receipt(harness)
        yield harness, path, provider, message


def test_one_invitation_hint_sends_the_waiting_emails_first(send, monkeypatch):
    """A receipt and an alert go before the first batch, on their own path."""
    harness, path, provider, message = send
    store = harness.service.store
    mailed = []

    def alert(value, settings, mail, **options):
        """Accept the alert, and note how many Family emails went before it."""
        mailed.append(len(provider.keys))
        return FamilyDeliveryResult(FamilyDeliveryStatus.ACCEPTED, 1)

    monkeypatch.setattr(operational_mail_tasks, "submit_operational_mail", alert)
    warned = alerts(store)
    hints = published(store)
    kinds = purposes(hints)
    assert {"initial", "receipt", "operational"} <= set(kinds)
    # Only the invitation's hint is taken, though its own email may be sent.
    take(process(store, path, harness.rings.private), hints[kinds.index("initial")])
    message.refresh_from_db()
    assert message.state == "delivered"
    assert provider.keys[0] == message.semantic_key
    assert mailed == [1] * len(warned)
    assert states("operational") == {"delivered": len(warned)}
    # The Family that answered gets no invitation any more; all others do.
    assert states("initial")["delivered"] == len(provider.keys) - 1 >= EXTRA
    sent_once(provider)
    assert not TaskRun.objects.filter(task_type=TASK_TYPE, state="running").exists()


def test_an_email_that_comes_during_the_send_goes_before_the_next_batch(
    send, monkeypatch
):
    """It waits for one batch only, not for the drain or the send."""
    harness, path, provider, message = send
    # Not due yet, then due once the first invitation is sent.
    held = TaskRun.objects.filter(pk=message.task_id)
    due_at = held.get().not_before
    with unguarded():
        held.update(not_before=due_at + timedelta(days=1))

    def arrive(count):
        """The Family submits while the first invitation is being sent."""
        if count == 1:
            behind(
                "UPDATE stewardship_task_run SET not_before=%s WHERE id=%s",
                due_at,
                message.task_id,
            )

    provider.on_call = arrive
    monkeypatch.setattr(family_mail_bulk._Size, "limit", lambda self: 2)
    store = harness.service.store
    hints = [run_id for run_id in published(store) if run_id != message.task_id]
    take(process(store, path, harness.rings.private), hints[0])
    assert provider.keys.index(message.semantic_key) in (1, 2)
    assert len(provider.keys) >= EXTRA + 1
    sent_once(provider)


@pytest.mark.parametrize("fault", ["hang", "error", "limit", "outage"])
def test_a_faulty_email_beside_a_send_harms_no_other(send, monkeypatch, fault):
    """Its own outcome is recorded as ever, and no email goes out twice.

    The receipt and the invitations share one circuit: what the receipt meets
    pauses the invitations at once, as when an invitation meets it.
    """
    harness, path, provider, message = send
    real = provider.first

    def first(count):
        """The answer to the receipt, the first email of the drain."""
        if fault == "error":
            raise RuntimeError("synthetic helper failure")
        if fault == "limit":
            return FamilyDeliveryResult(
                FamilyDeliveryStatus.TRANSIENT, count, limit="rate"
            )
        if fault == "outage":
            return FamilyDeliveryResult(
                FamilyDeliveryStatus.TRANSIENT, count, health=ProviderHealth.UNAVAILABLE
            )
        # The helper was stopped at its deadline after the hand-over.
        return FamilyDeliveryResult(UNKNOWN, count, health=ProviderHealth.UNAVAILABLE)

    assert real is None
    provider.first = first
    store = harness.service.store
    runtime = process(store, path, harness.rings.private)
    hints = published(store)
    hint = hints[purposes(hints).index("initial")]
    take(runtime, hint)
    message.refresh_from_db()
    expected = {"hang": "delivery_unknown", "error": "delivery_unknown"}
    assert message.state == expected.get(fault, "retry_wait")
    assert states("initial")["delivered"] == 0 and len(provider.keys) == 1
    # Once the pause is over the invitations go, and nothing goes twice.
    monkeypatch.setattr(
        family_mail_delivery_tasks, "monotonic", lambda: monotonic() + 1000
    )
    take(runtime, hint)
    # At a limit the hinted invitation was put off too, by its own path.
    assert states("initial")["delivered"] >= EXTRA - (fault == "limit")
    sent_once(provider)
    message.refresh_from_db()
    assert message.state == expected.get(fault, "retry_wait")


def test_a_refused_email_waits_and_the_send_goes_on(send, monkeypatch):
    """A claim that is refused stays queued and is not tried at each batch."""
    harness, path, provider, message = send
    monkeypatch.setattr(family_mail_bulk._Size, "limit", lambda self: 1)
    store = harness.service.store
    owner = delivery_handler(
        store,
        private=harness.rings.private,
        public_origin="http://localhost:8000",
        credential_path=path,
        bulk=ON,
    )
    tries = []

    def admit(action, status):
        """Refuse the receipt's claim, as a pause of its own would."""
        if status.run_id == message.task_id and action == "claim":
            tries.append(action)
            return False
        return owner.admit(action, status)

    runtime = build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-password",
        service=ServiceRole.MAIL_DISPATCH,
        handlers={TASK_TYPE: replace(owner, admit=admit)},
    )
    hints = published(store)
    take(runtime, hints[purposes(hints).index("initial")])
    assert tries == ["claim"]
    assert states("initial")["delivered"] >= EXTRA
    message.refresh_from_db()
    assert message.state == "pending"
    assert TaskRun.objects.get(pk=message.task_id).state == "queued"


def test_three_processes_send_every_email_once(send):
    """All three find the same receipt waiting; one of them sends it."""
    harness, path, provider, message = send
    provider.delay = 0.05
    store = harness.service.store
    hints = published(store)
    hint = hints[purposes(hints).index("initial")]
    together(harness, path, [hint] * 3)
    message.refresh_from_db()
    assert message.state == "delivered"
    sent_once(provider)
    assert (
        OutboxEvent.objects.filter(message=message, previous_state="submitting").count()
        == 1
    )


def taken(message, *, submitted, lease):
    """A mail process claimed this email; its lease ends ``lease`` from now.

    ``submitted``: it had also recorded that it hands the email to Gmail.
    """
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        if submitted:
            begin(message, execution)
    behind(
        "UPDATE stewardship_task_run SET lease_expires_at=clock_timestamp()+%s"
        " WHERE id=%s",
        lease,
        message.task_id,
    )


DEAD, ALIVE = timedelta(seconds=-1), timedelta(minutes=10)


@pytest.mark.parametrize(
    "submitted,lease,deadline_over,state,task_state,sent",
    [
        # Never handed over: it is recovered, waits, and goes out.
        (False, DEAD, True, "delivered", "succeeded", 1),
        # Gmail may have it: nobody knows, so it never goes out again.
        (True, DEAD, True, "delivery_unknown", "failed", 0),
        # The helper may still be at work: nothing is decided yet.
        (True, DEAD, False, "submitting", "abandoned", 0),
        # The process lives, in either state.
        (False, ALIVE, True, "pending", "running", 0),
        (True, ALIVE, True, "submitting", "running", 0),
    ],
)
def test_an_email_whose_process_died_is_settled_during_the_send(
    send, monkeypatch, submitted, lease, deadline_over, state, task_state, sent
):
    """By the rules of its own hint, and never twice (#4121)."""
    harness, path, provider, message = send
    monkeypatch.setattr(family_mail_bulk._Size, "limit", lambda self: 1)
    taken(message, submitted=submitted, lease=lease)
    if submitted and deadline_over:
        behind(
            "UPDATE stewardship_outbox_message SET provider_deadline=submitted_at"
            " WHERE id=%s",
            message.pk,
        )

    def pass_time(count):
        """The recovered receipt's half minute passes during an invitation."""
        behind(
            "UPDATE stewardship_task_run SET not_before=clock_timestamp()"
            " WHERE id=%s AND state='retry_wait'",
            message.task_id,
        )

    provider.on_call = pass_time
    store = harness.service.store
    hints = published(store)
    take(
        process(store, path, harness.rings.private),
        hints[purposes(hints).index("initial")],
    )
    message.refresh_from_db()
    assert message.state == state
    assert TaskRun.objects.get(pk=message.task_id).state == task_state
    assert provider.keys.count(message.semantic_key) == sent
    assert states("initial")["delivered"] >= EXTRA
    sent_once(provider)


@pytest.mark.parametrize("own", [True, False])
def test_processes_recovering_one_email_at_once_do_it_once(send, own):
    """All three in their turns, or one of them by the email's ``own`` hint."""
    harness, path, provider, message = send
    taken(message, submitted=False, lease=DEAD)
    hints = published(harness.service.store)
    assert message.task_id in hints
    hint = hints[purposes(hints).index("initial")]
    together(harness, path, [message.task_id if own else hint, hint, hint])
    events = Counter(
        TaskRunEvent.objects.filter(run_id=message.task_id).values_list(
            "action", flat=True
        )
    )
    assert events["lease_expired"] == events["recovery_retry"] == 1
    # Its half minute is not over, so nobody took it again.
    assert events["claim"] == 1
    assert message.semantic_key not in provider.keys
    sent_once(provider)


def test_a_leader_send_lets_an_alert_go_first_too(leaders, monkeypatch):  # noqa: F811
    """The leaders' batches take turns alike, and keep their one session."""
    store, path = leaders
    provider = LeaderProvider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    before = []

    def alert(value, settings, mail, **options):
        """Accept the alert, and note how many leader emails went before it."""
        before.append(len(provider.calls))
        return FamilyDeliveryResult(FamilyDeliveryStatus.ACCEPTED, 1)

    monkeypatch.setattr(operational_mail_tasks, "submit_operational_mail", alert)
    prepared(store, [address(index) for index in range(6)])
    warned = alerts(store)
    hints = published(store)
    take(process(store, path), hints[purposes(hints).index("leader_email")])
    assert before == [0] * len(warned)
    assert states("leader_email") == {"delivered": 6}
    assert states("operational") == {"delivered": len(warned)}
    # The leaders' batches took them all, over one session.
    assert len(provider.calls) == 6 and None not in provider.sessions
    assert len(set(provider.sessions)) == 1


def test_the_oldest_of_each_kind_goes_first(send):
    """Many emails of one kind don't hold up another; the drained never show."""
    from parishkit.stewardship.jobs.waiting_mail import waiting

    harness, _path, _provider, message = send
    warned = alerts(harness.service.store)
    # A template's test email has no outbox row, only its Task.
    test = TaskRun.objects.get(pk=message.task_id)
    test.pk = test.root_id = uuid4()
    test.task_type, test.domain_request_id = "campaign_mail_test", uuid4()
    test.idempotency_key = str(uuid4())
    with unguarded():
        test.save(force_insert=True)
    drained = ("initial", "reminder")

    def ids(*options):
        """The ids alone."""
        return [row[0] for row in waiting(*options)]

    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        rows = waiting(drained)
        assert {row[0] for row in rows} == {
            message.task_id,
            test.pk,
            *(row.task_id for row in warned),
        }
        # One of each kind comes before the second of any.
        assert {row[1] for row in rows[:3]} == {
            "receipt",
            "operational",
            "campaign_mail_test",
        }
        assert [row[2] for row in rows] == sorted(row[2] for row in rows)
        assert message.task_id not in ids(drained, [message.task_id])
        assert message.task_id not in ids((*drained, "receipt"))
