"""Ministry leader email batches (#2417), under the real database logins.

A mail consumer hinted with a leader email claims a batch of them in one
lock transaction, sends them over one weekly helper session, and records
their outcomes before the next batch, with every check the per-task path
makes. A fake provider stands in for Google; the last test measures the
batch path's throughput against the per-task path's (a measurement: it
fails only past a generous bound, never on a close race).
"""

from threading import get_ident
from time import monotonic, sleep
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
from parishkit.stewardship.jobs import family_mail_bulk, family_mail_dispatch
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
from .test_family_mail_bulk_postgresql import _expire_leases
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


@pytest.fixture(autouse=True)
def roomy_batches(monkeypatch):
    """Give each batch transaction a generous hold budget and first deadline.

    The budget's clock starts when the lock is taken, so on a slow CI runner
    the setup inside the lock can use up the real 0.75 s budget before a
    batch has claimed every email, and a test that expects one batch to take
    them all fails by timing alone. No test here checks the budget itself
    (the Family batch tests do), so every test gets room.

    A longer hold needs a longer first deadline too. An email's provider
    deadline runs from its own "submitting" write, inside the transaction, so
    the batch's first email has spent the rest of the hold when its turn to
    launch comes. The real budget leaves it nearly all of its 30 s; a hold of
    over 5 s (20 emails on a loaded CI shard) leaves less than
    MIN_LAUNCH_SECONDS, and the email is released unsent, to be retried
    later, instead of sent by the drain under test (#2568).
    """
    monkeypatch.setattr(family_mail_bulk, "HOLD_SECONDS", 60)
    monkeypatch.setattr(family_mail_bulk, "FIRST_DEADLINE_SECONDS", 120)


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
    """A fake Google that records each email's recipients, session and thread."""

    def __init__(self, *, results=(), on_call=None, delay=0.0):
        """Answer each call from ``results`` in turn, then accept.

        ``on_call(n)`` runs before answer n (1-based); each call takes
        ``delay`` seconds.
        """
        self.calls, self.sessions, self.results = [], [], list(results)
        self.on_call, self.delay, self.threads = on_call, delay, []

    def __call__(self, value, settings, mail, *, seconds, check, session=None):
        """Record the email, as Google would receive it, then answer."""
        assert not connection.in_atomic_block and 0 < seconds <= 30
        assert value == KEY
        if self.delay:
            sleep(self.delay)
        check()
        self.calls.append(mail.recipients)
        self.sessions.append(session)
        self.threads.append(get_ident())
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


def timeouts(what):
    """Durable timeout entries the batches recorded for ``what``."""
    from parishkit.stewardship.audit.models import OperationalLog

    sleep(0.5)  # record_timeout_within writes on its own thread
    return [
        row.context
        for row in OperationalLog.objects.filter(event="task_timed_out")
        if row.context.get("what") == what
    ]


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
    from threading import Barrier, Event, Thread

    store, path = leaders
    both = Event()

    def until_both(count):
        """Hold the first sender until the other consumer sends too.

        Each consumer commits its own batch before it sends, so the other
        can claim one meanwhile; this proves both took part.
        """
        if len(set(provider.threads)) > 1:
            both.set()
        elif count == 1:
            both.wait(60)

    provider = Provider(on_call=until_both)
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
    # Both consumers sent some of them, and no email went twice.
    assert both.is_set() and len(set(provider.threads)) == 2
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


def test_a_switch_to_production_mid_batch_fails_the_rest_unsent(leaders, monkeypatch):
    """Go-live mid-batch: the rest of the batch was never sent, and is
    recorded so (failed, definitely unsent), never "Not sure it arrived".

    Go-live does not wait for leader emails (they belong to no campaign).
    SQL admits a retry of a Testing leader email only while the deployment
    is in Testing, so the hold a batch records for an unsent email must
    become a failure instead, as for Family mail; a refused retry would
    leave it "submitting" for recovery to mark delivery_unknown.
    """
    store, path = leaders

    def switch_after_first(count):
        """Go live as soon as the first email is sent."""
        if count == 1:
            as_owner("UPDATE stewardship_system_configuration SET mode='production'")

    provider = Provider(on_call=switch_after_first)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    drain(handler(store, path), emails()[0])
    assert len(provider.calls) == 1
    first, *rest = emails()
    assert first.state == "delivered"
    for message in rest:
        assert message.state == "permanent_failure"
        assert '"health":"unobserved"' in message.evidence_note
        assert TaskRun.objects.get(pk=message.task_id).state == "failed"
    # Nothing is left for recovery to mark uncertain.
    _expire_leases()
    for message in rest:
        single(handler(store, path, None), message)
    assert [m.state for m in emails()[1:]] == ["permanent_failure"] * 2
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


@pytest.mark.parametrize("limit", ["rate", "daily"])
def test_a_mailbox_limit_stops_the_batch(leaders, monkeypatch, limit):
    """Once Google refuses one email at a mailbox limit, the batch launches
    no more; every one waits for the limit without spending its budget, and
    the next hint after it sends them in a batch."""
    store, path = leaders
    limited = FamilyDeliveryResult(
        FamilyDeliveryStatus.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit=limit
    )
    provider = Provider(results=[limited])
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    drain(handler(store, path), emails()[0])
    assert len(provider.calls) == 1
    for message in emails():
        assert message.state == "retry_wait" and held(message)
        assert message.attempt == 1
        task = TaskRun.objects.get(pk=message.task_id)
        # The limit's wait, not the ordinary 30-second backoff.
        assert (task.not_before - now()).total_seconds() > 800
    # Once the limit has passed (a new consumer's circuit), the next hint
    # sends them all in a batch over the weekly session.
    due(emails())
    assert drain(handler(store, path), emails()[1]) == 3
    assert {message.state for message in emails()} == {"delivered"}
    assert len(provider.calls) == 4
    assert {type(session) for session in provider.sessions} == {FamilyMailSession}


def test_a_mailbox_limit_ends_the_drain(leaders, monkeypatch):
    """With one email per batch, the limit's refusal ends the drain: no
    later batch offers Google another email until the limit passes."""
    store, path = leaders
    limited = FamilyDeliveryResult(
        FamilyDeliveryStatus.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit="daily"
    )
    provider = Provider(results=[limited])
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    owner = handler(store, path, BulkSettings(1))
    assert drain(owner, emails()[0]) == 1
    assert len(provider.calls) == 1
    first, *rest = emails()
    assert first.state == "retry_wait" and held(first)
    # The rest were never claimed by a batch.
    assert {(m.state, m.attempt) for m in rest} == {("pending", 0)}
    # Another hint to the same consumer takes nothing while the limit holds.
    assert drain(owner, rest[0]) == 0
    assert len(provider.calls) == 1


def test_refused_first_emails_do_not_end_the_drain(leaders, monkeypatch):
    """A batch whose first REFUSALS_TO_STOP emails are all refused takes
    nothing, but the drain goes on to the emails behind them."""
    from parishkit.stewardship.jobs import leader_email_bulk

    store, path = leaders
    provider = Provider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(6)])
    real, tries = leader_email_bulk.begin_submission, []

    def refusing(identifier, claim, **options):
        """Refuse the first three submissions tried (each rolled back)."""
        tries.append(identifier)
        if len(tries) <= 3:
            raise RuntimeError("refused for this test")
        return real(identifier, claim, **options)

    monkeypatch.setattr(leader_email_bulk, "begin_submission", refusing)
    assert drain(handler(store, path, BulkSettings(3)), emails()[0]) == 3
    refused = set(tries[:3])
    for message in emails():
        expected = "pending" if message.pk in refused else "delivered"
        assert message.state == expected
    assert len(provider.calls) == 3


def test_a_late_position_is_held_and_its_timeout_names_the_weekly_helper(
    leaders, monkeypatch
):
    """An email whose deadline leaves under MIN_LAUNCH_SECONDS is held, the
    shortfall's durable timeout entry names the weekly helper, and the next
    drain sends it, once.

    The first send takes 50 s on the batch's own clock, so however fast the
    runner, every later position (60 s deadlines, a second apart) has less
    than 25 s left, and the first launches unless the commit itself takes
    over 35 s.
    """
    from parishkit.stewardship.jobs import leader_email_bulk

    store, path = leaders
    monkeypatch.setattr(family_mail_bulk, "FIRST_DEADLINE_SECONDS", 60)
    monkeypatch.setattr(family_mail_bulk, "DEADLINE_STEP_SECONDS", 1)
    # A failure that did count would end each email's budget at once.
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 1)
    skipped = [0]
    monkeypatch.setattr(
        leader_email_bulk, "monotonic", lambda: monotonic() + skipped[0]
    )

    def slow_first(count):
        """The first send takes 50 s of the batch's clock."""
        skipped[0] = 50 if count == 1 else 0

    provider = Provider(on_call=slow_first)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    drain(handler(store, path), emails()[0])
    first, *late = emails()
    assert first.state == "delivered" and len(provider.calls) == 1
    # Never offered to Google: each waits for a retry and spent no attempt.
    assert {message.state for message in late} == {"retry_wait"}
    assert all(held(message) and message.attempt == 1 for message in late)
    (entry,) = timeouts("mail_helper")
    assert entry["helper"] == "weekly_delivery_worker"
    assert entry["limit_seconds"] == 25 and entry["count"] == len(late)
    skipped[0] = 0
    due(late)
    assert drain(handler(store, path), late[0]) == len(late)
    assert {message.state for message in emails()} == {"delivered"}
    assert len(provider.calls) == 3


def test_the_launch_cutoff_is_logged(leaders, monkeypatch):
    """Past SEND_CUTOFF_SECONDS no email is launched; the cut is logged."""
    store, path = leaders
    monkeypatch.setattr(family_mail_bulk, "SEND_CUTOFF_SECONDS", 1)
    provider = Provider(delay=1.2)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    drain(handler(store, path), emails()[0])
    assert len(provider.calls) == 1
    late = [message for message in emails() if message.state == "retry_wait"]
    assert len(late) == 2 and all(held(message) for message in late)
    (entry,) = timeouts("lease")
    assert entry["limit_seconds"] == 1 and entry["count"] == 2


def test_a_role_removed_mid_batch_cancels_only_that_email(leaders, monkeypatch):
    """A leader who is no longer one mid-batch: that email is held unsent,
    the batch sends the rest, and its next hint leaves it to the per-task
    path, which cancels it."""
    store, path = leaders

    def demote_after_first(count):
        """A leader not yet emailed stops being one after the first send."""
        if count == 1:
            as_owner(
                "UPDATE stewardship_address_rule SET role='staff', "
                'roles=\'["ministry_leader", "staff"]\'::jsonb '
                "WHERE email=%s AND role='ministry_leader'",
                target,
            )

    provider = Provider(on_call=demote_after_first)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    rows = prepared(store, [address(index) for index in range(3)])
    # The hinted email is sent first; demote one of the others.
    hinted = emails()[0]
    target = next(a for a, row in rows.items() if row.outbox_id != hinted.pk)
    owner = handler(store, path)
    drain(owner, hinted)
    demoted = rows[target].outbox
    demoted.refresh_from_db()
    assert demoted.state == "retry_wait" and held(demoted)
    others = [m for m in emails() if m.pk != demoted.pk]
    assert {message.state for message in others} == {"delivered"}
    assert len(provider.calls) == 2
    due([demoted])
    assert drain(owner, demoted) == 0
    single(handler(store, path, None), demoted)
    demoted.refresh_from_db()
    assert demoted.state == "cancelled" and demoted.reason == "recipient_revoked"
    assert len(provider.calls) == 2


def test_an_open_circuit_mid_batch_holds_the_rest(leaders, monkeypatch):
    """A configuration fault opens the leader circuit: nothing more is
    launched, and what was held spends no attempt."""
    store, path = leaders
    fault = FamilyDeliveryResult(
        FamilyDeliveryStatus.SYSTEMIC, 1, health=ProviderHealth.SYSTEMIC
    )
    provider = Provider(results=[fault])
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    owner = handler(store, path)
    drain(owner, emails()[0])
    assert len(provider.calls) == 1
    first, *rest = emails()
    assert first.state == "permanent_failure"
    for message in rest:
        assert message.state == "retry_wait" and held(message)
    # The open circuit also ends the drain and keeps later hints idle.
    due(rest)
    assert drain(owner, rest[0]) == 0
    assert len(provider.calls) == 1


def test_a_restore_review_mid_batch_holds_the_rest_until_cleared(leaders, monkeypatch):
    """A restore under review mid-batch holds the rest unsent; once cleared,
    their next hint sends them in a batch."""
    store, path = leaders

    def restore_after_first(count):
        """A restore begins its review as soon as the first email is sent."""
        if count == 1:
            as_owner(
                "UPDATE stewardship_system_configuration "
                "SET restore_review_required=true"
            )

    provider = Provider(on_call=restore_after_first)
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    owner = handler(store, path)
    drain(owner, emails()[0])
    first, *rest = emails()
    assert first.state == "delivered" and len(provider.calls) == 1
    for message in rest:
        assert message.state == "retry_wait" and held(message)
    seed("UPDATE stewardship_system_configuration SET restore_review_required=false")
    due(rest)
    assert drain(owner, rest[0]) == 2
    assert {message.state for message in emails()} == {"delivered"}
    assert len(provider.calls) == 3


def test_a_crash_after_submitting_never_resends(leaders, monkeypatch):
    """A batch that dies after its "submitting" commit becomes unknown."""
    store, path = leaders
    from parishkit.stewardship.jobs import operational_dispatch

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
    _expire_leases()
    owner = handler(store, path, None)
    for message in submitting:
        single(owner, message)
    # Every email of the dead batch is uncertain; none is sent again.
    assert {message.state for message in emails()} == {"delivery_unknown"}
    assert len(provider.calls) == 1


def test_batches_send_faster_than_one_at_a_time(leaders, monkeypatch, capsys):
    """Throughput: COUNT emails in batches against COUNT on the per-task path.

    With an instant fake provider this measures only the database work per
    email (the lock turns), which is what bounded Production at about 15
    emails a minute; in Production the per-task path also starts a helper,
    fetches a token and opens an SMTP connection for every email, which a
    batch does once. The numbers are printed for the record; the test is a
    measurement and asserts only a generous bound, so a loaded host cannot
    turn it into a timing race (locally the batches take about half the
    per-task path's time).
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
    # Generous: about 2 s locally for this many.
    assert batch_seconds < 60


def test_family_and_leader_mail_due_together(request, monkeypatch, tmp_path):
    """Family invitations and leader emails due at once on one consumer: a
    Family hint drains only Family mail, a leader hint only leader emails,
    each over its own helper's session, and each email is sent once."""
    from parishkit.stewardship.accounts.key_files import write_private
    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )
    from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
    from parishkit.stewardship.jobs import family_mail_delivery_tasks

    from . import response_builders
    from . import test_ministry_reports_postgresql as reports
    from .campaign_builders import campaign_clock, complete_empty_catchup
    from .test_family_mail_bulk_postgresql import plan, prepare_all
    from .test_leader_emails_postgresql import LEADER_USERS

    # Two more mailable Families than the corpus's one (which responds).
    for module, name in (
        (response_builders, "response_source"),
        (reports, "ministry_source"),
    ):
        monkeypatch.setattr(module, name, _with_families(getattr(module, name)))
    request.getfixturevalue("mail_ready")
    request.getfixturevalue("google")
    harness = request.getfixturevalue("response_service")
    _family_content(harness)
    harness = reports.setup(harness)
    store = harness.service.store
    convert(store)
    add_users(
        store, *((email, name, "ministry_leader") for email, name in LEADER_USERS)
    )
    _browser, login = signed_in()
    assert login.status_code == 302
    initialize_key_inventories(harness.rings.private)
    complete_empty_catchup(harness.campaign, uuid4())
    path = tmp_path / "workspace"
    write_private(path, KEY)
    leaders_mail, family_mail = Provider(), Provider()
    monkeypatch.setattr(family_delivery_process, "submit_weekly", leaders_mail)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", family_mail)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        plan()
        prepare_all(harness)
        prepared(store, ["leader-9@example.org", "leader-4-9@example.org"])
        family = list(OutboxMessage.objects.filter(purpose="initial", state="pending"))
        assert len(family) == 2
        owner = delivery_handler(
            store,
            private=harness.rings.private,
            public_origin="http://localhost:8000",
            credential_path=path,
            bulk=ON,
        )
        assert drain(owner, family[0]) == len(family)
        # The Family drain took no leader email, and sent none.
        assert not leaders_mail.calls
        assert {m.state for m in emails()} == {"pending"}
        assert drain(owner, emails()[0]) == 2
    assert {m.state for m in emails()} == {"delivered"}
    assert len(leaders_mail.calls) == 2 and len(family_mail.calls) == len(family)
    assert {
        m.state for m in OutboxMessage.objects.filter(pk__in=[f.pk for f in family])
    } == {"delivered"}
    # Neither drain takes other mail: the submission receipt is left alone.
    assert OutboxMessage.objects.get(purpose="receipt").state == "pending"
    (weekly,) = set(leaders_mail.sessions)
    assert weekly.helper == "weekly_delivery_worker"
    assert {session.helper for session in family_mail.sessions} == {
        "family_delivery_worker"
    }


def _family_content(harness):
    """Give the scheduled invitation real content, as the Family mail suite does."""
    from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition

    from ..content_factory import content
    from .campaign_builders import change

    definition = ScheduleDefinition.objects.get()
    template = content(
        str(harness.campaign.pk),
        kind="email",
        slot="initial",
        html="<p>Hello {{ family_name }}: {{ family_code }} {{ family_url }}</p>",
        text="Hello {{ family_name }}: {{ family_code }} {{ family_url }}",
    )
    store = harness.service.store
    result = change(
        store,
        store.active(),
        uuid4(),
        [
            {"operation": "add", "section": "content", **template},
            {
                "operation": "update",
                "section": "schedules",
                "id": str(definition.pk),
                "values": {
                    "template_version": template["id"],
                    "subject": template["values"]["subject"],
                },
            },
        ],
    )
    assert result.state == "applied"


def _with_families(original, count=2):
    """Wrap a source builder to add ``count`` mailable Families, one head each."""

    def source():
        """The original source plus the extra Families."""
        data = original()
        family, member = data.families[1], data.members[3]
        for index in range(count):
            duid = 10000 + index
            data.families[duid] = family | {
                "familyDUID": duid,
                "familyID": duid,
                "lastName": f"Household{index}",
                "eMailAddress": f"family{index}@example.org",
            }
            head = 100000 + 2 * index
            data.members[head] = member | {
                "memberDUID": head,
                "familyDUID": duid,
                "firstName": f"Head{index}",
                "emailAddress": f"head{index}@example.org",
            }
        return data

    return source


def test_a_mailbox_limit_hold_stops_per_task_leader_emails(leaders, monkeypatch):
    """While the drain's limit hold is active, the per-task path launches no
    leader email either: it defers the claimed email (no provider call, no
    spent attempt) for about the remaining wait."""
    store, path = leaders
    limited = FamilyDeliveryResult(
        FamilyDeliveryStatus.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit="daily"
    )
    provider = Provider(results=[limited])
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(index) for index in range(3)])
    owner = handler(store, path, BulkSettings(1))
    assert drain(owner, emails()[0]) == 1
    assert len(provider.calls) == 1
    pending = emails()[1:]
    for message in pending:
        # Each hint reaches the per-task path, sharing the held circuit.
        single(owner, message)
    assert len(provider.calls) == 1
    for message in emails()[1:]:
        assert (message.state, message.attempt) == ("pending", 0)
        assert held(message)
        task = TaskRun.objects.get(pk=message.task_id)
        assert (task.not_before - now()).total_seconds() > 800


def test_a_switch_to_production_fails_a_per_task_leader_email_unsent(
    leaders, monkeypatch
):
    """The per-task path's side of go-live: an email whose send was refused
    (TRANSIENT, unobserved) after the switch ends failed, definitely
    unsent, never delivery_unknown."""
    store, path = leaders

    def switch(count):
        """Go live while the email is being offered to Google."""
        as_owner("UPDATE stewardship_system_configuration SET mode='production'")

    provider = Provider(
        on_call=switch,
        results=[
            FamilyDeliveryResult(
                FamilyDeliveryStatus.TRANSIENT, 1, health=ProviderHealth.UNOBSERVED
            )
        ],
    )
    monkeypatch.setattr(family_delivery_process, "submit_weekly", provider)
    prepared(store, [address(0)])
    message = emails()[0]
    single(handler(store, path, None), message)
    assert len(provider.calls) == 1
    (message,) = emails()
    assert message.state == "permanent_failure"
    assert TaskRun.objects.get(pk=message.task_id).state == "failed"
