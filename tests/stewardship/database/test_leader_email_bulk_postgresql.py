"""Ministry leader email batches (#2417), under the real database logins.

A mail consumer hinted with a leader email claims a batch of them in one
lock transaction, sends them over one weekly helper session, and records
their outcomes before the next batch, with every check the per-task path
makes. A fake provider stands in for Google; the last test measures the
batch path's throughput against the per-task path's.
"""

from time import monotonic
from uuid import uuid4

import pytest
from django.db import connection, connections

from parishkit.stewardship import family_delivery_process
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
    ProviderHealth,
)
from parishkit.stewardship.family_delivery_process import FamilyMailSession
from parishkit.stewardship.jobs import family_mail_bulk
from parishkit.stewardship.jobs.dispatch import execute_hint, recover_hint
from parishkit.stewardship.jobs.family_mail_bulk import BulkSettings
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.phases import TaskPhase
from parishkit.stewardship.jobs.queues import WorkQueue

from .auth_builders import signed_in
from .leader_builders import leader
from .test_background_grants_postgresql import task_login
from .test_leader_emails_postgresql import (  # noqa: F401
    PAUSE,
    RESUME,
    add_users,
    mail_ready,
    prepared,
    production,
    seed,
)
from .test_leader_import_postgresql import leaders_source
from .user_builders import convert

pytestmark = pytest.mark.django_db(transaction=True)

ON = BulkSettings(20)
KEY = b"synthetic-workspace"
# Leaders in the measured send (one Apply takes at most 100).
COUNT = 40


def address(index):
    """The address of synthetic leader ``index``."""
    return f"leader{index:03d}@example.org"


@pytest.fixture
def leaders(request, google, tmp_path):
    """A draft campaign in Testing with COUNT leader users, and the mail key.

    Returns the store and the installed Workspace key's path.
    """
    from parishkit.stewardship.accounts.key_files import write_private

    request.getfixturevalue("mail_ready")
    store = request.getfixturevalue("auth_service").store
    convert(store)
    leaders_source(store, [leader(address(index), 9) for index in range(COUNT)])
    add_users(
        store,
        *(
            (address(index), f"Leader{index:03d}, Test", "ministry_leader")
            for index in range(COUNT)
        ),
    )
    _browser, login = signed_in()
    assert login.status_code == 302
    path = tmp_path / "workspace"
    write_private(path, KEY)
    return store, path


class Provider:
    """A fake Google that records each email's recipients and session."""

    def __init__(self, *, results=(), on_call=None):
        """Answer each call from ``results`` in turn, then accept.

        ``on_call(n)`` runs before answer n (1-based).
        """
        self.calls, self.sessions, self.results = [], [], list(results)
        self.on_call = on_call

    def __call__(self, value, settings, mail, *, seconds, check, session=None):
        """Record the email, as Google would receive it, then answer."""
        assert not connection.in_atomic_block and 0 < seconds <= 30
        assert value == KEY
        check()
        self.calls.append(mail.recipients)
        self.sessions.append(session)
        if self.on_call is not None:
            self.on_call(len(self.calls))
        if self.results:
            return self.results.pop(0)
        return FamilyDeliveryResult(FamilyDeliveryStatus.ACCEPTED, 1)


def handler(store, path, bulk=ON):
    """The composite MAIL handler, with or without the batches."""
    return delivery_handler(store, credential_path=path, bulk=bulk)


def drain(owner, message):
    """Run one mail consumer's bulk entry point for a hint, as the broker does."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        count = owner.bulk(message.task_id)
    connections.close_all()
    return count


def single(owner, message):
    """The per-task hint path for one email (execute, else recover)."""
    options = dict(
        queue=WorkQueue.MAIL,
        worker_id=uuid4(),
        handlers={"outbox_delivery": owner},
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        if not execute_hint(message.task_id, **options):
            recover_hint(message.task_id, **options)
    connections.close_all()


def as_owner(statement, *parameters):
    """Change runtime state mid-send, stepping out of the mail login and back."""
    with connection.cursor() as cursor:
        cursor.execute("RESET SESSION AUTHORIZATION")
    seed(statement, *parameters)
    with connection.cursor() as cursor:
        cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch")


def due(messages):
    """Make these emails' retries due now, as if their wait had passed."""
    seed(
        "UPDATE stewardship_task_run SET not_before=clock_timestamp() "
        "WHERE id = ANY(%s)",
        [message.task_id for message in messages],
    )
    seed(
        "UPDATE stewardship_outbox_message SET not_before=clock_timestamp() "
        "WHERE id = ANY(%s)",
        [message.pk for message in messages],
    )


def now():
    """PostgreSQL's wall clock."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0]


def emails():
    """Every leader email, oldest first."""
    return list(OutboxMessage.objects.filter(purpose="leader_email").order_by("id"))


def held(message):
    """Whether the message's Task waits in the RECONCILING phase (a hold)."""
    return TaskRunEvent.objects.filter(
        run_id=message.task_id, action="progress", phase=TaskPhase.RECONCILING
    ).exists()


def test_the_leader_drain_is_built_where_it_can_run(leaders):
    """Batched mail consumers get it; the scheduler and per_message do not."""
    store, path = leaders
    from parishkit.stewardship.jobs import outbox_dispatch

    alerts = {}
    real = outbox_dispatch.alert_handler

    def recording(*args, owner, **options):
        """Keep each owner's handler, to look at the leader one."""
        alerts[owner.purpose] = real(*args, owner=owner, **options)
        return alerts[owner.purpose]

    outbox_dispatch.alert_handler = recording
    try:
        assert handler(store, path).bulk is not None
        assert alerts["leader_email"].bulk is not None
        assert alerts["operational"].bulk is alerts["security_event"].bulk is None
        # No settings, the per_message transport or the scheduler: no batches.
        assert handler(store, path, None).bulk is None
        per_message = delivery_handler(
            store, credential_path=path, batched=False, bulk=ON
        )
        assert per_message.bulk is None and alerts["leader_email"].bulk is None
        delivery_handler(store, scheduler=True, bulk=None)
        assert alerts["leader_email"].bulk is None
    finally:
        outbox_dispatch.alert_handler = real


def test_a_batch_sends_each_leader_email_exactly_once(leaders, monkeypatch):
    """One hint drains every email in batches over one session, each once."""
    store, path = leaders
    provider = Provider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    rows = prepared(store, [address(index) for index in range(COUNT)])
    owner = handler(store, path)
    assert drain(owner, emails()[0]) == COUNT
    # Another hint finds nothing left; the per-task path neither.
    assert drain(owner, emails()[-1]) == 0
    single(owner, emails()[-1])
    messages = emails()
    assert {message.state for message in messages} == {"delivered"}
    assert {message.attempt for message in messages} == {1}
    assert len(provider.calls) == COUNT
    # Testing routes every email to the Testing recipient only.
    testing = rows[address(0)].cohort.testing_recipient
    assert set(provider.calls) == {(testing,)}
    # One weekly helper session carried them all.
    (session,) = set(provider.sessions)
    assert isinstance(session, FamilyMailSession)
    assert session.helper == "weekly_delivery_worker"
    assert set(
        TaskRun.objects.filter(
            pk__in=[message.task_id for message in messages]
        ).values_list("state", flat=True)
    ) == {"succeeded"}
    # Each email carries the batch's send statistics.
    assert all('"transport":"batched"' in m.evidence_note for m in messages)


def test_batch_and_single_paths_finish_each_others_work(leaders, monkeypatch):
    """An email sent on the per-task path is not sent again by a batch."""
    store, path = leaders
    provider = Provider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    first, *rest = emails()
    single(handler(store, path, None), first)
    assert drain(handler(store, path), rest[0]) == 2
    assert {message.state for message in emails()} == {"delivered"}
    assert len(provider.calls) == 3


def test_two_consumers_never_send_an_email_twice(leaders, monkeypatch):
    """Both mail consumers draining at once still send each email once."""
    from threading import Barrier, Thread

    store, path = leaders
    provider = Provider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(COUNT)])
    owners = [handler(store, path) for _ in range(2)]
    hints = [emails()[0], emails()[-1]]
    start, errors = Barrier(2), []

    def run(owner, message):
        """One consumer's drain, started together with the other's."""
        try:
            start.wait()
            owner.bulk(message.task_id)
        except Exception as error:  # noqa: BLE001
            errors.append(error)
        finally:
            connections.close_all()

    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        connections.close_all()
        threads = [
            Thread(target=run, args=pair) for pair in zip(owners, hints, strict=True)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
    assert not errors
    assert len(provider.calls) == COUNT
    assert {message.state for message in emails()} == {"delivered"}
    assert {message.attempt for message in emails()} == {1}


def test_a_changed_testing_recipient_mid_batch_sends_nothing_more(leaders, monkeypatch):
    """The rest of the batch is held unsent, then cancelled, never redirected."""
    store, path = leaders

    def change_after_first(count):
        """A new Testing recipient as soon as the first email is sent."""
        if count == 1:
            as_owner(
                "UPDATE stewardship_system_configuration SET testing_recipient=%s",
                "other-tester@example.org",
            )

    provider = Provider(on_call=change_after_first)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    owner = handler(store, path)
    drain(owner, emails()[0])
    assert len(provider.calls) == 1
    first, *rest = emails()
    assert first.state == "delivered"
    for message in rest:
        # Definitely unsent, as a hold: its attempt is not counted.
        assert message.state == "retry_wait" and held(message)
        assert '"health":"unobserved"' in message.evidence_note
    # Its retry takes the per-task path, which cancels it.
    due(rest)
    for message in rest:
        single(handler(store, path, None), message)
    for message in emails()[1:]:
        assert message.state == "cancelled" and message.reason == "recipient_revoked"
    assert len(provider.calls) == 1


def test_pause_mid_batch_holds_the_rest_until_resume(request, monkeypatch, tmp_path):
    """Pause and resume mail: a Production batch sends nothing more once
    paused, spends no attempt on what it held, and sends it after Resume."""
    from parishkit.stewardship.accounts.key_files import write_private

    harness, _browser = request.getfixturevalue("production")
    store = harness.service.store
    path = tmp_path / "workspace"
    write_private(path, KEY)

    def pause_after_first(count):
        """Pause Production delivery as soon as the first email is sent."""
        if count == 1:
            as_owner(PAUSE)

    provider = Provider(on_call=pause_after_first)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, ["leader-9@example.org", "leader-4-9@example.org"])
    owner = handler(store, path)
    drain(owner, emails()[0])
    first, second = emails()
    assert first.state == "delivered" and len(provider.calls) == 1
    assert second.state == "retry_wait" and held(second)
    # While paused another hint takes nothing: the claim is refused.
    due([second])
    assert drain(owner, second) == 0
    assert len(provider.calls) == 1
    seed(RESUME)
    assert drain(owner, second) == 1
    second.refresh_from_db()
    assert second.state == "delivered"
    assert provider.calls == [(first.render.routed_recipients[0],)] + [
        (second.render.routed_recipients[0],)
    ]


def test_a_mailbox_limit_stops_the_batch(leaders, monkeypatch):
    """Once Google refuses one email at its rate limit, the batch launches no
    more; every one waits for the limit without spending its budget."""
    store, path = leaders
    limited = FamilyDeliveryResult(
        FamilyDeliveryStatus.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit="rate"
    )
    provider = Provider(results=[limited])
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    drain(handler(store, path), emails()[0])
    assert len(provider.calls) == 1
    for message in emails():
        assert message.state == "retry_wait" and held(message)
        task = TaskRun.objects.get(pk=message.task_id)
        # The limit's 15 minutes, not the ordinary 30-second backoff.
        assert (task.not_before - now()).total_seconds() > 800


def test_a_crash_after_submitting_never_resends(leaders, monkeypatch):
    """A batch that dies after its "submitting" commit becomes unknown."""
    store, path = leaders
    from parishkit.stewardship.jobs import operational_dispatch

    monkeypatch.setattr(family_mail_bulk, "SEND_LEASE_SECONDS", 5)
    monkeypatch.setattr(family_mail_bulk, "LEASE_MARGIN_SECONDS", 1)
    monkeypatch.setattr(family_mail_bulk, "FIRST_DEADLINE_SECONDS", 4)
    monkeypatch.setattr(family_mail_bulk, "DEADLINE_STEP_SECONDS", 0)
    monkeypatch.setattr(family_mail_bulk, "MIN_LAUNCH_SECONDS", 1)
    provider = Provider()

    class Killed(BaseException):
        """Stands in for the process being killed mid-send."""

    def killed(*args, **kwargs):
        """Kill the consumer after sending, before any outcome is recorded."""
        provider(*args, **kwargs)
        raise Killed

    monkeypatch.setattr(family_delivery_process, "submit_weekly", killed)
    real = operational_dispatch.finish_submission

    def never(*args, **kwargs):
        """An outcome commit that never happens (the process is gone)."""
        raise AssertionError("unreachable after the kill")

    from parishkit.stewardship.jobs import leader_email_bulk

    monkeypatch.setattr(leader_email_bulk, "finish_submission", never)
    prepared(store, [address(index) for index in range(3)])
    with pytest.raises(Killed):
        drain(handler(store, path), emails()[0])
    connections.close_all()
    assert len(provider.calls) == 1
    submitting = [m for m in emails() if m.state == "submitting"]
    assert len(submitting) == 3
    monkeypatch.setattr(leader_email_bulk, "finish_submission", real)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    _wait_for_lease_expiry()
    owner = handler(store, path, None)
    for message in submitting:
        single(owner, message)
    # Every email of the dead batch is uncertain; none is sent again.
    assert {message.state for message in emails()} == {"delivery_unknown"}
    assert len(provider.calls) == 1


def _wait_for_lease_expiry(limit=15):
    """Wait until every running delivery Task's lease and deadline have passed."""
    from time import sleep

    deadline = monotonic() + limit
    while monotonic() < deadline:
        clock = now()
        if (
            not TaskRun.objects.filter(
                task_type="outbox_delivery", state="running", lease_expires_at__gt=clock
            ).exists()
            and not OutboxMessage.objects.filter(
                state="submitting", provider_deadline__gt=clock
            ).exists()
        ):
            return
        sleep(0.2)
    pytest.fail("Delivery leases did not expire in time.")


def test_batches_send_faster_than_one_at_a_time(leaders, monkeypatch, capsys):
    """Throughput: COUNT emails in batches against COUNT on the per-task path.

    With an instant fake provider this measures only the database work per
    email (the lock turns), which is what bounded Production at about 15
    emails a minute; in Production the per-task path also starts a helper,
    fetches a token and opens an SMTP connection for every email, which a
    batch does once. The numbers are printed for the record.
    """
    store, path = leaders
    provider = Provider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    half = COUNT // 2
    prepared(store, [address(index) for index in range(half)])
    one_at_a_time = handler(store, path, None)
    started = monotonic()
    for message in emails():
        single(one_at_a_time, message)
    single_seconds = monotonic() - started
    before = {message.pk for message in emails()}
    prepared(store, [address(index) for index in range(half, COUNT)])
    batch = [message for message in emails() if message.pk not in before]
    started = monotonic()
    assert drain(handler(store, path), batch[0]) == len(batch)
    batch_seconds = monotonic() - started
    assert {message.state for message in emails()} == {"delivered"}
    assert len(provider.calls) == COUNT
    with capsys.disabled():
        print(
            f"\nleader emails, {half} each: per-task {single_seconds:.2f} s "
            f"({half / single_seconds * 60:.0f}/min), batched {batch_seconds:.2f} s "
            f"({half / batch_seconds * 60:.0f}/min)"
        )
    assert batch_seconds < single_seconds
