"""Bulk Family send (#430, the only path since #2520): batched planning,
preparation and sending.

Each test runs the real restricted logins (scheduler, worker, mail) against
several synthetic Families, with a fake provider standing in for Gmail.
"""

import json
from datetime import timedelta
from functools import partial
from itertools import count
from threading import Barrier, Thread
from time import sleep
from uuid import uuid4

import pytest
from django.db import connection, connections, transaction

from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.schedule_production import (
    FamilyScheduleProducer,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    family_mail_bulk,
    family_mail_delivery_tasks,
    family_mail_dispatch,
    family_mail_dispatch_content,
)
from parishkit.stewardship.jobs.dispatch import execute_hint, recover_hint
from parishkit.stewardship.jobs.family_mail_bulk import BulkSettings
from parishkit.stewardship.jobs.family_mail_delivery_tasks import delivery_handler
from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE
from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
from parishkit.stewardship.jobs.family_mail_tasks import TASK_TYPE as PREPARE
from parishkit.stewardship.jobs.family_mail_tasks import preparation_handler
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scheduler import scheduler_session

from ..family_mail_session_fakes import FakeGmailHelpers
from . import response_builders
from .auth_builders import unguarded
from .campaign_builders import campaign_clock, complete_empty_catchup
from .response_builders import activate_response_service
from .task_logins import task_login
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import (  # noqa: F401
    KEY,
    dispatch_worker,
    wait_until_due,
)
from .test_outbox_boundaries_postgresql import control

pytestmark = pytest.mark.django_db(transaction=True)
# Synthetic Families added to the response corpus's one mailable Family.
EXTRA = 5
ON = BulkSettings(20)


@pytest.fixture
def families(request, monkeypatch):
    """The dispatch fixture with EXTRA more mailable Families, in Testing mode."""
    original = response_builders.response_source

    def source():
        """The response corpus plus EXTRA Families with one email head each."""
        data = original()
        family, member = data.families[1], data.members[3]
        for index in range(EXTRA):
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

    monkeypatch.setattr(response_builders, "response_source", source)
    # One pass per call: every due item is tried once, with no idle wait for
    # work that will never come here. (IDLE_SECONDS = 0 would also end the pass
    # at the first batch that finishes nothing, and a slow machine's batch may
    # hold only items to skip, with others still due: #3933.)
    monkeypatch.setattr(
        family_mail_bulk, "_drain", partial(family_mail_bulk._drain, idle_seconds=0)
    )
    harness, path = request.getfixturevalue("dispatch_worker")
    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )

    initialize_key_inventories(harness.rings.private)
    return harness, path


class Provider:
    """A fake Gmail that records each message's recipients."""

    def __init__(self, status=Status.ACCEPTED, *, on_call=None, delay=0.0, first=None):
        """Answer ``status`` after ``delay`` s; ``on_call(n)`` runs before answer n.

        ``first(count)``, if given, builds the first answer instead, for a
        message of ``count`` recipients.
        """
        self.first = first
        self.calls, self.status, self.on_call = [], status, on_call
        self.keys, self.delay, self.seconds = [], delay, []

    def __call__(self, value, settings, mail, *, seconds, check, session):
        """Record the message, as Gmail would receive it, then answer."""
        assert not connection.in_atomic_block and 0 < seconds <= 30
        assert value == KEY
        self.seconds.append(seconds)
        if self.delay:
            sleep(self.delay)
        check()
        self.calls.append(mail.recipients)
        self.keys.append(mail.semantic_key)
        if self.on_call is not None:
            self.on_call(len(self.calls))
        if self.first is not None and len(self.calls) == 1:
            return self.first(len(mail.recipients))
        return FamilyDeliveryResult(self.status, len(mail.recipients))


def plan():
    """Run one scheduler Family sweep under the real scheduler login."""
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        FamilyScheduleProducer(uuid4())(guard)


def prepare_owner(harness, bulk=ON):
    """The worker's preparation handler, with or without the bulk path."""
    return preparation_handler(
        general=harness.rings.general,
        public=harness.rings.public,
        public_origin="http://localhost:8000",
        bulk=bulk,
    )


def prepare_all(harness, bulk=ON):
    """Run the worker's bulk preparation once, as a hint would."""
    owner = prepare_owner(harness, bulk)
    hint = TaskRun.objects.filter(task_type=PREPARE).values_list("pk", flat=True)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        owner.bulk(hint.first())
    connections.close_all()


def family_hint():
    """A due scheduled-Family delivery task, as the scheduler would hint it."""
    return (
        TaskRun.objects.filter(
            task_type=TASK_TYPE,
            state__in=("queued", "retry_wait"),
            domain_request_id__in=OutboxMessage.objects.filter(
                purpose__in=("initial", "reminder")
            ).values("pk"),
        )
        .values_list("pk", flat=True)
        .first()
    )


def mail_owner(harness, path, bulk=ON):
    """The Family MAIL handler, with or without the bulk path."""
    return delivery_handler(
        harness.service.store,
        private=harness.rings.private,
        public_origin="http://localhost:8000",
        credential_path=path,
        bulk=bulk,
    )


def send_all(harness, path, owner=None):
    """Run one mail consumer's bulk send once, as a hint would."""
    owner = owner or mail_owner(harness, path)
    hint = family_hint()
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        if hint is not None:
            owner.bulk(hint)
    connections.close_all()
    return owner


def single(harness, path, run_id, owner=None):
    """The per-task hint path for one task (execute, else recover)."""
    owner = owner or mail_owner(harness, path, bulk=None)
    options = dict(queue=WorkQueue.MAIL, worker_id=uuid4(), handlers={TASK_TYPE: owner})
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        if not execute_hint(run_id, **options):
            recover_hint(run_id, **options)
    connections.close_all()


def due():
    """The first scheduled invitation's due time (the campaign clock)."""
    return ScheduleDefinition.objects.get().current_revision.due_at


def test_the_bulk_entry_points_are_built_where_they_can_run(families):
    """Worker and batched mail consumers get them; scheduler and per_message not."""
    harness, path = families
    assert prepare_owner(harness).bulk is not None
    assert mail_owner(harness, path).bulk is not None
    assert preparation_handler(scheduler=True, bulk=ON).bulk is None
    # The per_message transport has no SMTP session to batch over: every
    # Family message takes the per-task path with its own helper (#2520).
    per_message = delivery_handler(
        harness.service.store,
        private=harness.rings.private,
        public_origin="http://localhost:8000",
        credential_path=path,
        batched=False,
        bulk=ON,
    )
    assert per_message.bulk is None
    # A direct caller without settings gets only the per-task path.
    assert prepare_owner(harness, None).bulk is None
    assert mail_owner(harness, path, None).bulk is None
    with pytest.raises(ValueError):
        BulkSettings(0)
    with pytest.raises(ValueError):
        BulkSettings(101)


@pytest.mark.parametrize("production", [False, True])
def test_bulk_send_delivers_each_family_exactly_once(families, monkeypatch, production):
    """Plan, prepare and send in batches: one accepted message per Family."""
    harness, path = families
    if production:
        harness = activate_response_service(harness)
        complete_empty_catchup(harness.campaign, uuid4())
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        assert FamilyMailPreparation.objects.count() == EXTRA + 1
        prepare_all(harness)
        assert OutboxMessage.objects.filter(state="pending").count() == EXTRA + 1
        assert set(
            TaskRun.objects.filter(task_type=PREPARE).values_list("state", flat=True)
        ) == {"succeeded"}
        send_all(harness, path)
        # A second pass (another hint) finds nothing left to send.
        send_all(harness, path)
    messages = OutboxMessage.objects.all()
    assert {message.state for message in messages} == {"delivered"}
    assert len(provider.calls) == len(messages) == EXTRA + 1
    assert len({message.family_id for message in messages}) == EXTRA + 1
    if not production:
        # Testing routes every message to the Testing recipient only.
        assert set(provider.calls) == {("test@example.org",)}
    assert set(
        TaskRun.objects.filter(task_type=TASK_TYPE).values_list("state", flat=True)
    ) == {"succeeded"}
    assert ScheduleFulfillment.objects.filter(disposition="delivered").count() == (
        EXTRA + 1
    )


def test_a_send_item_reads_its_dispatch_checks_once(families, monkeypatch):
    """Each message's checks are read once per item until it writes (#3194).

    An item runs disposition at its claim, effect, PREPARING progress,
    submission and both guarded writes' admissions. The claim and progress
    write only Task rows, so it reads once until its first guarded write and
    once more before the "submitting" write, which follows the occurrence
    and render writes. The message binding is read once in the commit half;
    the outcome half (finish_submission and the completion) reads it twice,
    outside any item.
    """
    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Provider())
    reads = {"disposition": 0, "message": 0}
    for name, label in (
        ("_scheduled_disposition", "disposition"),
        ("_bound_message", "message"),
    ):
        original = getattr(family_mail_dispatch, name)

        def counted(*args, original=original, label=label):
            reads[label] += 1
            return original(*args)

        monkeypatch.setattr(family_mail_dispatch, name, counted)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    messages = EXTRA + 1
    assert set(OutboxMessage.objects.values_list("state", flat=True)) == {"delivered"}
    assert reads == {"disposition": 2 * messages, "message": 3 * messages}


def test_a_lock_free_source_change_mid_item_is_still_refused(
    families, monkeypatch, caplog
):
    """The SQL dispatch guard backs up the remembered checks (#3194).

    The source generation is the one table the remembered checks read that
    other transactions leave alone by convention only (its writer holds the
    work-order lock; no SQL enforces it). Should a writer ever skip the
    lock and commit a new generation while an item runs, the item's
    remembered disposition would not see it, but each guarded write's SQL
    check reads it again: nothing is sent and nothing is left submitting.
    """
    import logging

    harness, path = families
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    # Another session as the owner, triggers off: the lock-free writer.
    other = connections["default"].copy(alias="lock-free-source-writer")
    original = family_mail_dispatch_content.current_content
    bumped = []

    def content(*args, **kwargs):
        """Render (which reads the source itself), then commit a bump: after
        the item's checks and render, before its guarded writes."""
        built = original(*args, **kwargs)
        if not bumped:
            with other.cursor() as cursor:
                # The mail login's connection hook applies to it too.
                cursor.execute("RESET SESSION AUTHORIZATION")
                cursor.execute("SET session_replication_role = replica")
                # Should the item ever lock this row, fail rather than hang.
                cursor.execute("SET lock_timeout = '5s'")
                cursor.execute(
                    "UPDATE stewardship_source_current"
                    " SET generation=generation+1, version=version+1"
                )
            bumped.append(True)
        return built

    monkeypatch.setattr(family_mail_dispatch_content, "current_content", content)
    try:
        with (
            caplog.at_level(logging.DEBUG, logger="parishkit.stewardship.debug"),
            campaign_clock(due()),
        ):
            plan()
            prepare_all(harness)
            send_all(harness, path)
    finally:
        other.close()
    assert bumped and provider.calls == []
    # The first item's remembered checks admitted it (they cannot see the
    # other session's commit); the SQL guard on its render write refused.
    refusals = [
        record.getMessage()
        for record in caplog.records
        if "left for the single path" in record.getMessage()
    ]
    assert "rendering is not admitted" in refusals[0]
    assert not OutboxMessage.objects.filter(
        state__in=("submitting", "delivered", "delivery_unknown")
    ).exists()


def test_bulk_and_single_paths_finish_each_others_work(families, monkeypatch):
    """Bulk and per-task paths finish each other's work (#430, #2520).

    The per-task path is what a batch leaves an item to, and what an earlier
    release's one-at-a-time work looks like: the same Tasks and rows.
    """
    harness, path = families
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        first, *rest = OutboxMessage.objects.order_by("id")
        # One message goes the per-task way, as one a batch left would.
        single(harness, path, first.task_id)
        send_all(harness, path)
    assert set(OutboxMessage.objects.values_list("state", flat=True)) == {"delivered"}
    assert len(provider.calls) == EXTRA + 1


def test_a_refused_family_does_not_hold_up_the_batch(families, monkeypatch):
    """One Family whose preparation fails rolls back alone; the rest proceed."""
    harness, path = families
    from parishkit.stewardship.jobs import family_mail_inputs, family_mail_preparation

    real = family_mail_preparation.load_family_mail_source
    bad = []

    def refuse_one(family):
        """Fail the first Family asked for, every time."""
        if not bad:
            bad.append(family.pk)
        if family.pk == bad[0]:
            raise PermissionError("synthetic refusal")
        return real(family)

    monkeypatch.setattr(family_mail_preparation, "load_family_mail_source", refuse_one)
    # Its build outside the lock is refused alike, so it is tried under it.
    read = family_mail_inputs.read_family_mail_source

    def refuse_build(family):
        """Fail the same Family's build."""
        if not bad:
            bad.append(family.pk)
        if family.pk == bad[0]:
            raise PermissionError("synthetic refusal")
        return read(family)

    monkeypatch.setattr(family_mail_inputs, "read_family_mail_source", refuse_build)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
    assert OutboxMessage.objects.count() == EXTRA
    assert not OutboxMessage.objects.filter(family_id=bad[0]).exists()
    # The refused task is untouched, left queued for the per-task path.
    states = list(
        TaskRun.objects.filter(task_type=PREPARE).values_list("state", flat=True)
    )
    assert sorted(states) == ["queued"] + ["succeeded"] * EXTRA


def test_two_bulk_senders_never_send_a_message_twice(families, monkeypatch):
    """Both mail consumers batching at once still send each message once."""
    harness, path = families
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owners = [mail_owner(harness, path) for _ in range(2)]
        start, errors, hint = Barrier(2), [], family_hint()

        def run(owner):
            """One consumer's bulk pass, started together with the other."""
            try:
                start.wait()
                owner.bulk(hint)
            except Exception as error:  # noqa: BLE001
                errors.append(error)
            finally:
                connections.close_all()

        with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
            connections.close_all()
            threads = [Thread(target=run, args=(owner,)) for owner in owners]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(120)
    assert not errors
    assert len(provider.calls) == EXTRA + 1
    assert set(OutboxMessage.objects.values_list("state", flat=True)) == {"delivered"}


def test_pause_mid_batch_sends_nothing_more(families, monkeypatch):
    """A pause during a batch: messages not yet sent are recorded unsent."""
    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    _one_batch(monkeypatch)

    def pause_after_first(count):
        """Pause Production delivery as soon as the first message is sent."""
        if count == 1:
            # The pause is an Administrator's, not the mail login's: step out
            # of the mail role on this idle connection for it, then back.
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")
            control(harness.campaign, "pause")
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch")

    provider = Provider(on_call=pause_after_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert len(provider.calls) == 1
    states = sorted(OutboxMessage.objects.values_list("state", flat=True))
    # One sent; the rest of its batch definitely unsent (retry after the
    # pause), and later batches left untouched for the single path's hold.
    assert states[0] == "delivered" and "retry_wait" in states
    assert set(states[1:]) <= {"retry_wait", "pending"}
    # Another pass while paused sends nothing: the batch leaves held mail
    # to the single path, which holds it as it always has.
    with campaign_clock(due() + timedelta(hours=1)):
        send_all(harness, path)
    assert len(provider.calls) == 1


def test_crash_after_submitting_never_resends(families, monkeypatch):
    """A batch that dies after its "submitting" commit becomes unknown, not resent."""
    harness, path = families
    provider = Provider()

    class Killed(BaseException):
        """Stands in for the process being killed mid-send."""

    def killed(*args, **kwargs):
        """Kill the consumer after sending, before any outcome is recorded."""
        provider(*args, **kwargs)
        raise Killed

    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", killed)
    # The outcome commit never runs: the kill happens before it.
    real_finish = family_mail_dispatch.finish_submission
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", _never)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        with pytest.raises(Killed):
            send_all(harness, path)
    assert len(provider.calls) == 1
    submitting = list(OutboxMessage.objects.filter(state="submitting"))
    assert submitting
    # Restart: after the lease, recovery records every message of the dead
    # batch delivery_unknown, and the rest are sent; none is sent twice.
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", real_finish)
    _expire_leases()
    with campaign_clock(due()):
        for message in submitting:
            single(harness, path, message.task_id)
        send_all(harness, path)
    assert len(provider.keys) == len(set(provider.keys))
    unknown = {message.pk for message in submitting}
    for message in OutboxMessage.objects.all():
        assert message.state == (
            "delivery_unknown" if message.pk in unknown else "delivered"
        )
    assert len(provider.keys) == 1 + (EXTRA + 1 - len(unknown))
    assert not ScheduleOccurrence.objects.filter(state="pending").exists()


def _never(*args, **kwargs):
    """An outcome commit that never happens (the process is gone)."""
    raise AssertionError("unreachable after the kill")


def _expire_leases():
    """Age a dead batch's leases and provider deadlines, so recovery is due now.

    The batch itself runs with its real (long) lease and deadlines: short
    ones that run out within the test leave a loaded runner too little time
    to launch the first message (#2568).
    """
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_task_run "
            "SET lease_expires_at=clock_timestamp()-interval '1 second' "
            "WHERE task_type=%s AND state='running'",
            [TASK_TYPE],
        )
        cursor.execute(
            "UPDATE stewardship_outbox_message SET provider_deadline=submitted_at "
            "WHERE state='submitting'"
        )


def test_a_mode_switch_before_sending_sends_no_testing_mail(families, monkeypatch):
    """Testing mail prepared before go-live is never sent once Production starts."""
    harness, path = families
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        assert set(OutboxMessage.objects.values_list("mode", flat=True)) == {"testing"}
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(due()):
        send_all(harness, path)
        for message in OutboxMessage.objects.filter(mode="testing"):
            single(harness, path, message.task_id)
    assert provider.calls == []
    assert not OutboxMessage.objects.filter(
        mode="testing", state__in=("delivered", "submitting", "delivery_unknown")
    ).exists()


def _as_owner(statements):
    """Run SQL as the test owner with triggers off, then resume the mail login.

    Simulates a lifecycle transition landing mid-batch (the real transitions
    need an Administrator session): only rows the bulk send reads before its
    next launch change. The mail role's connection is idle between sends.
    """
    with connection.cursor() as cursor:
        cursor.execute("RESET SESSION AUTHORIZATION")
        cursor.execute("SET session_replication_role = replica")
        for statement in statements:
            cursor.execute(statement)
        cursor.execute("SET session_replication_role = origin")
        cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch")


def _one_batch(monkeypatch):
    """Let one send batch take every message (a long hold budget).

    The batch's first message spends the rest of the hold before it can
    launch, so its provider deadline is longer too: otherwise a hold of over
    5 s on a loaded runner leaves it less than MIN_LAUNCH_SECONDS, and it is
    released unsent instead of sent (#2568).
    """
    monkeypatch.setattr(family_mail_bulk, "HOLD_SECONDS", 60)
    monkeypatch.setattr(family_mail_bulk, "FIRST_DEADLINE_SECONDS", 120)


def _reconciling(message):
    """Whether the message's task waits as an unspent hold (RECONCILING)."""
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import (
        preparation_attempts,
    )
    from parishkit.stewardship.jobs.storage import _status

    task = TaskRun.objects.get(root_id=message.task_id)
    return task.phase == "reconciling" and preparation_attempts(_status(task)) == 0


def _timeouts(what):
    """Durable timeout entries the bulk send recorded for ``what``."""
    from parishkit.stewardship.audit.models import OperationalLog

    sleep(0.5)  # record_timeout_within writes on its own thread
    return [
        row.context
        for row in OperationalLog.objects.filter(event="task_timed_out")
        if row.context.get("what") == what
    ]


@pytest.mark.parametrize("change", ["go_live", "close", "mode"])
def test_a_transition_mid_batch_sends_nothing_more(families, monkeypatch, change):
    """Go-live, close or a mode switch after the first send: no later send.

    Unlaunched messages are recorded definitely unsent. A close is a hold
    that spends no attempt; a mode switch or a closed go-live gate makes the
    Testing messages definitively unsendable, recorded failed (never sent,
    never unknown), as finish_submission records a changed mode.
    """
    harness, path = families
    _one_batch(monkeypatch)
    # The close moves the campaign clock a day past the campaign's own end,
    # never relative to today: the fixture campaign lies far in the future
    # (tests/stewardship/fixture_calendar.py), so a real-clock offset would
    # still fall before it opens.
    harness.campaign.refresh_from_db()
    closed = harness.campaign.active_configuration.ends_at + timedelta(days=1)
    statements = {
        "go_live": ["UPDATE stewardship_campaign_credentials SET go_live_gate=true"],
        "close": [
            "CREATE OR REPLACE FUNCTION stewardship_campaign_now_v1() "
            "RETURNS timestamptz LANGUAGE sql STABLE AS "
            f"$$SELECT '{closed.isoformat()}'::timestamptz$$"
        ],
        "mode": ["UPDATE stewardship_system_configuration SET mode='production'"],
    }[change]

    def transition(count):
        """Apply the transition right after the first message is sent."""
        if count == 1:
            _as_owner(statements)

    provider = Provider(on_call=transition)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert len(provider.calls) == 1
    rest = list(OutboxMessage.objects.exclude(state="delivered"))
    assert len(rest) == EXTRA
    if change in {"mode", "go_live"}:
        assert {message.state for message in rest} == {"permanent_failure"}
    else:
        assert {message.state for message in rest} == {"retry_wait"}
        assert all(_reconciling(message) for message in rest)


def by_policy(count):
    """Every address refused by a policy that says nothing about it (#3747)."""
    return FamilyDeliveryResult(
        Status.TRANSIENT, count, transient=tuple(range(count)), by_policy=True
    )


@pytest.mark.parametrize(
    "first,state,stops",
    [
        # The organization's daily limit: all other mail waits it out.
        (
            lambda count: FamilyDeliveryResult(Status.TRANSIENT, count, limit="daily"),
            "retry_wait",
            True,
        ),
        # The relay denies the sender: a halt.
        (
            lambda count: FamilyDeliveryResult(Status.SYSTEMIC, count),
            "permanent_failure",
            True,
        ),
        # A policy: this email waits, and the send goes on.
        (by_policy, "retry_wait", False),
    ],
    ids=["limit", "halt", "policy"],
)
def test_a_refusal_mid_batch_costs_no_address(
    families, monkeypatch, first, state, stops
):
    """A limit, a halt and a policy refusal on the path that sends a campaign
    (#3747): no address is set aside, nothing is left unsure, and only the
    first two release the rest of the batch, unsent and with no try spent."""
    from parishkit.stewardship.jobs.recipient_models import RecipientRefusal

    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    _one_batch(monkeypatch)
    provider = Provider(first=first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert len(provider.calls) == (1 if stops else EXTRA + 1)
    # Only the invitations: a halt may also have raised an alert.
    invitations = OutboxMessage.objects.filter(purpose="initial")
    refused = invitations.get(semantic_key=provider.keys[0])
    rest = list(invitations.exclude(pk=refused.pk))
    assert refused.state == state and len(rest) == EXTRA
    assert {message.state for message in rest} == (
        {"retry_wait"} if stops else {"delivered"}
    )
    assert not RecipientRefusal.objects.exists()
    if stops:
        assert all(_reconciling(message) for message in rest)
    # A limit spends no try; a policy does, and is tried again in 15 minutes.
    assert _reconciling(refused) == (stops and state == "retry_wait")
    if not stops:
        wait = refused.not_before - refused.updated_at
        assert timedelta(minutes=14) < wait < timedelta(minutes=16)


def test_a_helper_killed_before_data_is_unsent_and_the_send_goes_on(
    families, monkeypatch, tmp_path
):
    """An internet outage in the middle of a send (#4267). The limit ends the
    helper before DATA: that Family's email waits, the others go out, and in
    the next pass it goes out too. Each Family's email is made once."""
    harness, path = families
    _one_batch(monkeypatch)
    monkeypatch.setattr(family_mail_dispatch, "RETRY_BASE_SECONDS", 1)
    # Every look at the circuit's clock is past the minute's pause.
    clock = count(1000, 100)
    monkeypatch.setattr(family_mail_delivery_tasks, "monotonic", lambda: next(clock))
    gmail = FakeGmailHelpers(tmp_path / "gmail")
    gmail.script(("rcpt", ["hang"]))
    real, results = family_mail_delivery_tasks.submit_family, []

    def submit(value, settings, mail, *, seconds, **options):
        """The real transport, with a limit this test can wait for."""
        results.append(real(value, settings, mail, seconds=8, **options))
        return results[-1]

    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", submit)
    owner = mail_owner(harness, path)
    session = owner.execute.keywords["session"]
    session.spawn = gmail.spawn
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path, owner)
        killed = OutboxMessage.objects.exclude(state="delivered").get()
        assert killed.state == "retry_wait" and _reconciling(killed)
        assert gmail.count("hang") == 1 and gmail.data(killed) == 0
        wait_until_due(killed)
        send_all(harness, path, owner)
        send_all(harness, path, owner)
    session.close()
    assert [result.status for result in results] == [Status.UNAVAILABLE] + [
        Status.ACCEPTED
    ] * (EXTRA + 1)
    messages = OutboxMessage.objects.all()
    assert {message.state for message in messages} == {"delivered"}
    assert [gmail.data(message) for message in messages] == [1] * (EXTRA + 1)


def test_a_refusal_after_the_go_live_gate_closed_is_never_unsure(families, monkeypatch):
    """Testing email refused for now while go-live closes the gate: SQL admits
    no retry, so it is recorded failed, not "not sure it arrived" (#3747)."""
    harness, path = families
    _one_batch(monkeypatch)

    def close_gate(count):
        """Close the gate while the first email is at the provider."""
        if count == 1:
            _as_owner(["UPDATE stewardship_campaign_credentials SET go_live_gate=true"])

    provider = Provider(on_call=close_gate, first=by_policy)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert len(provider.calls) == 1
    states = set(OutboxMessage.objects.values_list("state", flat=True))
    assert states == {"permanent_failure"}


def test_late_positions_are_released_unsent_not_rushed(families, monkeypatch):
    """A message whose deadline leaves under MIN_LAUNCH_SECONDS is not launched.

    Per-position deadlines step by DEADLINE_STEP_SECONDS (here 1 s from
    60 s), and the first send takes 50 s on the batch's own clock, so however
    fast the runner, every later message has less than 25 s left; each is
    released as an unspent hold and the shortfall is logged durably.
    """
    from time import monotonic

    harness, path = families
    _one_batch(monkeypatch)
    monkeypatch.setattr(family_mail_bulk, "FIRST_DEADLINE_SECONDS", 60)
    monkeypatch.setattr(family_mail_bulk, "DEADLINE_STEP_SECONDS", 1)
    skipped = [0]
    monkeypatch.setattr(family_mail_bulk, "monotonic", lambda: monotonic() + skipped[0])

    def slow_first(count):
        """The first send takes 50 s of the batch's clock."""
        skipped[0] = 50

    provider = Provider(on_call=slow_first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    held = list(OutboxMessage.objects.filter(state="retry_wait"))
    assert len(provider.calls) == 1 and len(held) == EXTRA
    assert all(seconds >= 25 for seconds in provider.seconds)
    assert all(_reconciling(message) for message in held)
    (entry,) = _timeouts("mail_helper")
    assert entry["limit_seconds"] == 25 and entry["count"] == len(held)


def test_the_launch_cutoff_releases_the_rest_and_is_logged(families, monkeypatch):
    """Past SEND_CUTOFF_SECONDS no message is launched; the cut is logged."""
    harness, path = families
    _one_batch(monkeypatch)
    monkeypatch.setattr(family_mail_bulk, "SEND_CUTOFF_SECONDS", 1)
    provider = Provider(delay=1.2)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert len(provider.calls) == 1
    held = list(OutboxMessage.objects.filter(state="retry_wait"))
    assert len(held) == EXTRA and all(_reconciling(message) for message in held)
    (entry,) = _timeouts("lease")
    assert entry["limit_seconds"] == 1 and entry["count"] == EXTRA


def test_the_lease_margin_stops_a_late_helper_as_unknown(families, monkeypatch):
    """A helper still running at the lease margin is stopped: unknown, logged."""
    harness, path = families
    _one_batch(monkeypatch)
    monkeypatch.setattr(family_mail_bulk, "SEND_LEASE_SECONDS", 60)
    monkeypatch.setattr(family_mail_bulk, "LEASE_MARGIN_SECONDS", 59)
    monkeypatch.setattr(family_mail_bulk, "SEND_CUTOFF_SECONDS", 1)
    provider = Provider(delay=1.2)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    states = sorted(OutboxMessage.objects.values_list("state", flat=True))
    assert states == ["delivery_unknown"] + ["retry_wait"] * EXTRA
    entries = _timeouts("lease")
    # The lease-margin stop (limit 60 - 59) and the cutoff (limit 1).
    assert sorted(entry.get("count", 1) for entry in entries) == [1, EXTRA]
    assert {entry["limit_seconds"] for entry in entries} == {1}


def test_an_unrecorded_outcome_is_recovered_as_unknown(families, monkeypatch):
    """An outcome the database refuses leaves its message for recovery only."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    real_finish, failed = family_mail_dispatch.finish_submission, []

    def refuse_first(identifier, claim, result, **options):
        """The database refuses the first outcome once."""
        if not failed:
            failed.append(identifier)
            raise RuntimeError("synthetic refusal of an outcome")
        return real_finish(identifier, claim, result, **options)

    monkeypatch.setattr(family_mail_dispatch, "finish_submission", refuse_first)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert OutboxMessage.objects.get(pk=failed[0]).state == "submitting"
    assert (
        OutboxMessage.objects.filter(state="delivered").count()
        == len(provider.calls) - 1
    )
    _expire_leases()
    message = OutboxMessage.objects.get(pk=failed[0])
    with campaign_clock(due()):
        single(harness, path, message.task_id)
        send_all(harness, path)
    message.refresh_from_db()
    assert message.state == "delivery_unknown"
    assert len(provider.keys) == len(set(provider.keys)) == EXTRA + 1


def test_a_kill_before_the_first_send_leaves_only_unknowns(families, monkeypatch):
    """Killed between the "submitting" commit and the first send: no resend."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)

    class Killed(BaseException):
        """Stands in for SIGKILL right after the commit."""

    def killed(*args, **kwargs):
        raise Killed

    monkeypatch.setattr(family_mail_bulk, "_held_now", killed)
    real_finish = family_mail_dispatch.finish_submission
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", _never)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        with pytest.raises(Killed):
            send_all(harness, path)
    assert provider.calls == []
    submitting = list(OutboxMessage.objects.filter(state="submitting"))
    assert len(submitting) == EXTRA + 1
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", real_finish)
    _expire_leases()
    with campaign_clock(due()):
        for message in submitting:
            single(harness, path, message.task_id)
        send_all(harness, path)
    # Never sent, but its outcome cannot be known: settled by an Administrator.
    assert provider.calls == []
    assert set(OutboxMessage.objects.values_list("state", flat=True)) == {
        "delivery_unknown"
    }


def test_a_receipt_hint_does_not_wait_behind_a_drain(families, monkeypatch):
    """A receipt's hint starts no drain; the receipt goes out at once."""
    from .test_receipt_dispatch_postgresql import receipt

    harness, path = families
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        message = receipt(harness)
        owner = mail_owner(harness, path)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
            assert owner.bulk(message.task_id) == 0
        connections.close_all()
        assert provider.calls == []
        single(harness, path, message.task_id, owner)
    message.refresh_from_db()
    assert message.state == "delivered" and len(provider.calls) == 1
    assert not OutboxMessage.objects.filter(
        purpose="initial", state="delivered"
    ).exists()


def _rehearsal_wait(sql, instant):
    """One rehearsal wait predicate (rehearsal.PREPARED_SQL or SETTLED_SQL).

    The operator script polls it with psql at real time; here the clock is
    the fixture campaign's, so ``clock_timestamp()`` is bound to two minutes
    past the due time and only the occurrence, message and task conditions
    decide the answer.
    """
    from parishkit.stewardship.local.rehearsal import bind_due

    query = bind_due(sql).replace("clock_timestamp()", "%(now)s::timestamptz")
    with connection.cursor() as cursor:
        cursor.execute(query, {"due": instant, "now": instant + timedelta(minutes=2)})
        return cursor.fetchone()[0]


def test_a_bulk_send_is_measured_by_the_rehearsal(families, monkeypatch, caplog):
    """BG-12 PR 1: the waits, the timing lines and the measure step on a real send.

    A Production bulk send logs one timing line per lock transaction
    (preparation, the "submitting" commit and the outcome chunks). The
    operator script's waits answer at the right moments: prepared once every
    occurrence has its message (a prepared occurrence stays pending with its
    outbox id set), settled once every message has its outcome. The measure
    step reads every message, outcome and send statistic in the real schema
    under the login it runs as in the VM, the schema owner (the offline
    migration identity), in a READ ONLY snapshot; the web login could not.
    """
    import logging

    from django.db import DatabaseError

    from parishkit.stewardship.local import rehearsal_report as report
    from parishkit.stewardship.local.rehearsal import (
        OUTCOMES_SQL,
        PREPARED_SQL,
        SETTLED_SQL,
        measure_snapshot,
    )

    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Provider())
    instant = due()
    with (
        caplog.at_level(logging.DEBUG, logger="parishkit.stewardship.debug"),
        campaign_clock(instant),
    ):
        assert _rehearsal_wait(PREPARED_SQL, instant) is False
        plan()
        # Planned, not yet prepared: occurrences pending without a message.
        assert _rehearsal_wait(PREPARED_SQL, instant) is False
        prepare_all(harness)
        assert set(
            ScheduleOccurrence.objects.values_list("state", "reason").distinct()
        ) == {("pending", "prepared")}
        assert not ScheduleOccurrence.objects.filter(outbox_id__isnull=True).exists()
        assert _rehearsal_wait(PREPARED_SQL, instant) is True
        assert _rehearsal_wait(SETTLED_SQL, instant) is False
        send_all(harness, path)
        assert _rehearsal_wait(SETTLED_SQL, instant) is True
    lines = [
        json.dumps({"extra": {"debug": {"message": record.getMessage()}}})
        for record in caplog.records
    ]
    bulk, _ = report.parse_timings(lines)
    holds = report.hold_summary(bulk)
    assert set(holds) == {"prepare", "commit", "outcome"}
    assert holds["prepare"]["items"] == holds["commit"]["items"] == EXTRA + 1
    assert holds["outcome"]["items"] == EXTRA + 1
    # Every prepared and committed item spent measurable work under the lock.
    assert holds["prepare"]["work_ms"]["n"] == EXTRA + 1
    assert holds["commit"]["work_ms"]["n"] == EXTRA + 1
    # None: the current campaign, read inside the snapshot (the VM's call).
    document = measure_snapshot(None, instant)
    assert document == measure_snapshot(harness.campaign.pk, instant)
    assert document["kinds"] == ["initial"] and document["modes"] == ["production"]
    assert len(document["messages"]) == len(document["outcomes"]) == EXTRA + 1
    assert all(row["stats"]["submit_ms"] >= 0 for row in document["outcomes"])
    assert document["targets_with_two_messages"] == 0
    assert document["targets_with_two_fulfillments"] == 0
    # The fixture's campaign clock is decades ahead of the rows' real
    # created_at, so exactly the two due-time orderings read as broken here;
    # in the VM the clock is real and they hold. The query ran all the same.
    assert document["invariant_violations"] == {
        "messages before their occurrence": EXTRA + 1,
        "fulfillments before their occurrence": EXTRA + 1,
    }
    document["invariant_violations"] = {}
    send = report.send_summary(
        {"due_at": instant.isoformat()}, json.loads(json.dumps(document))
    )
    assert send["correctness"]["passed"], send["correctness"]
    # Why the measure step does not run as web: its grants omit the outcome
    # events' submission instant and evidence.
    message = OutboxMessage.objects.values_list("pk", flat=True).first()
    with (
        task_login(ServiceRole.WEB),
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(OUTCOMES_SQL, [[message]])
