"""Gmail sending limits defer Family mail instead of failing it (#283)."""

from datetime import UTC, timedelta
from threading import Event

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult, ProviderHealth
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_dispatch
from parishkit.stewardship.jobs.family_mail_delivery_tasks import (
    DeliveryCircuit,
    preparation_attempts,
)
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    daily_resume,
    daily_sends,
    finish_submission,
    over_daily_limit,
    sends_in_last_day,
)
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage
from parishkit.stewardship.jobs.phases import TaskPhase
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.source.send_hold import working_messages

from .campaign_builders import campaign_clock
from .family_mail_builders import claim, deliver
from .task_logins import task_login
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_operational_routing_postgresql import routing  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
TASKS = "parishkit.stewardship.jobs.family_mail_delivery_tasks"
RENDERS = "stewardship_outbox_render"

DAILY = FamilyDeliveryResult(
    Status.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit="daily"
)


def submit(message, harness, result):
    """One real restricted attempt that ends in ``result``."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        begin_submission(
            message.pk,
            execution.claim,
            private=harness.rings.private,
            public_origin="http://localhost:8000",
        )
        return finish_submission(message.pk, execution.claim, result)


def provider_returning(result, calls):
    """A synthetic private transport that records each call."""

    def provider(value, settings, mail, **kwargs):
        calls.append(mail.semantic_key)
        return result

    return provider


def last_retry(task_id):
    """The newest retryable_failure event of a Task."""
    return (
        TaskRunEvent.objects.filter(run_id=task_id, action="retryable_failure")
        .order_by("-version")
        .first()
    )


@pytest.mark.parametrize(
    "purpose,sent,recipients,over",
    [
        # Bulk mail stops at 9,550 recipients (9,750 less the reserve).
        ("initial", 9549, 1, False),
        ("initial", 9550, 1, True),
        ("reminder", 9549, 2, True),
        ("family_test", 9549, 1, False),
        # Receipts and alerts may use the reserve, up to 9,750.
        ("receipt", 9749, 1, False),
        ("receipt", 9750, 1, True),
        ("operational", 9749, 1, False),
        ("daily_digest", 9748, 3, True),
    ],
)
def test_the_limit_counts_recipients_with_a_reserve(purpose, sent, recipients, over):
    """The exact boundaries of the bulk and reserved limits."""
    assert over_daily_limit(purpose, sent, recipients) is over


def test_daily_limit_waits_an_hour_and_blames_no_address(family_mail):  # noqa: F811
    """The refused message waits for the limit; stored evidence has no limit key."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        status = submit(message, family_mail, DAILY)
    message.refresh_from_db()
    assert status.state.value == message.state == "retry_wait"
    wait = message.not_before - timezone.now()
    assert timedelta(minutes=55) < wait <= timedelta(minutes=61)
    assert ScheduleOccurrence.objects.get(pk=message.semantic_key).state == "pending"
    event = OutboxEvent.objects.filter(message=message).latest("version")
    assert event.reason == "smtp_transient"
    assert '"health":"healthy"' in event.evidence_note
    assert "limit" not in event.evidence_note


@pytest.mark.parametrize("limited", [True, False])
def test_only_a_limit_refusal_spares_the_attempt_budget(
    family_mail,  # noqa: F811
    monkeypatch,
    limited,
):
    """Past the attempt budget, a plain transient fails but a limit still waits."""
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 1)
    result = DAILY if limited else FamilyDeliveryResult(Status.TRANSIENT, 1)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        status = submit(message, family_mail, result)
    assert status.state.value == ("retry_wait" if limited else "permanent_failure")


def test_an_old_message_is_not_failed_by_its_first_limit_refusal(
    family_mail,  # noqa: F811
    monkeypatch,
):
    """The give-up clock starts at the first limit refusal, not message creation.

    Launch mail capped past two days, or retried by staff, must still wait out
    its first limit refusal.
    """
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_GIVE_UP", timedelta(0))
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        status = submit(message, family_mail, DAILY)
    assert status.state.value == "retry_wait"


def test_a_limit_refused_continuously_fails_visibly(
    dispatch_worker,  # noqa: F811
    monkeypatch,
    caplog,
):
    """A second limit refusal after LIMIT_GIVE_UP in one run fails the message.

    The failure log names the message and its Family DUID, never an address,
    and carries the task id the production log formatter keeps.
    """
    harness, path = dispatch_worker
    calls = []
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(DAILY, calls))
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_GIVE_UP", timedelta(0))
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        deliver(harness, path, message)
        message.refresh_from_db()
        assert message.state == "retry_wait"
        Event().wait(1.1)
        deliver(harness, path, message)
    message.refresh_from_db()
    assert len(calls) == 2 and message.state == "permanent_failure"
    assert_names_message(caplog, message, "has failed")


def assert_names_message(caplog, message, words):
    """The one failure log naming ``message`` by id, DUID and task, no address."""
    duid = FamilyCampaign.objects.get(pk=message.family_id).family_duid
    (record,) = [r for r in caplog.records if words in r.getMessage()]
    text = record.getMessage()
    assert str(message.pk) in text and f"Family DUID {duid}" in text
    assert "@" not in text
    assert record.extra == {"task_id": message.task_id}


def test_a_preparation_failure_log_names_the_message(
    dispatch_worker,  # noqa: F811
    monkeypatch,
    caplog,
):
    """Exhausted preparation retries name the message, its Family and task."""
    harness, path = dispatch_worker

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic preparation failure")

    monkeypatch.setattr(f"{TASKS}.begin_submission", broken)
    monkeypatch.setattr(f"{TASKS}.MAX_ATTEMPTS", 1)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        deliver(harness, path, message)
    assert TaskRun.objects.get(pk=message.task_id).state == "failed"
    assert_names_message(caplog, message, "preparation failed")


def test_no_give_up_while_other_mail_is_accepted(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """A long limit run with any acceptance since it began is a draining queue."""
    harness, path = dispatch_worker
    calls = []
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(DAILY, calls))
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_GIVE_UP", timedelta(0))
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        deliver(harness, path, message)
        Event().wait(1.1)
        # Another Family's message is accepted while this one waits.
        monkeypatch.setattr(family_mail_dispatch, "accepted_since", lambda _: True)
        deliver(harness, path, message)
    message.refresh_from_db()
    assert len(calls) == 2 and message.state == "retry_wait"


def test_limit_refusals_do_not_count_toward_the_attempt_budget(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """After several limit refusals an ordinary transient still has its budget."""
    harness, path = dispatch_worker
    results = [DAILY, DAILY, FamilyDeliveryResult(Status.TRANSIENT, 1)]
    calls = []

    def provider(value, settings, mail, **kwargs):
        calls.append(mail.semantic_key)
        return results[len(calls) - 1]

    monkeypatch.setattr(f"{TASKS}.submit_family", provider)
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(family_mail_dispatch, "RETRY_BASE_SECONDS", 1)
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        for _ in range(3):
            deliver(harness, path, message)
            Event().wait(1.1)
    message.refresh_from_db()
    assert len(calls) == 3 and message.attempt == 3
    assert message.state == "retry_wait"
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
        assert family_mail_dispatch.limit_history(message)[:2] == (2, None)


def test_the_limit_run_resets_on_other_outcomes_and_staff_retry():
    """Only an unbroken run of limit refusals starts and keeps the give-up clock."""
    from datetime import datetime

    from parishkit.stewardship.jobs.family_mail_dispatch import limit_run

    t = [datetime(2054, 10, 3, hour, tzinfo=UTC) for hour in range(8)]
    # Pairs whose Task deferred in RECONCILING: the limit refusals. The last
    # limit refusal (fence 5) gave up and failed, so its Task never deferred.
    limited = {("r", 1), ("r", 2), ("r", 4)}
    # An outage deferral (fence 7) is a hold too, but never a limit refusal.
    limited |= {("r", 7)}
    outcome = [
        ("retry_unaccepted", "submitting", "r", 1, t[0], False),  # limit
        ("retry_unaccepted", "submitting", "r", 2, t[1], False),  # limit
        ("retry_unaccepted", "submitting", "r", 3, t[2], False),  # other transient
        ("retry_unaccepted", "submitting", "r", 4, t[3], False),  # limit
        ("retry_unaccepted", "submitting", "r", 6, t[4], False),  # other transient
        ("retry_failed", "permanent_failure", None, None, t[5], False),  # staff
        ("retry_unaccepted", "submitting", "r", 7, t[6], True),  # outage
    ]
    assert limit_run(outcome[:2], limited) == (2, t[0], t[0], t[0])
    assert limit_run(outcome[:3], limited) == (2, None, t[0], t[0])
    assert limit_run(outcome[:4], limited) == (3, t[3], t[0], t[0])
    assert limit_run(outcome[:5], limited) == (3, None, t[0], t[0])
    # A staff retry also restarts the outage clock (the 7-day cap), and
    # leaves all four attempts before it out of the budget (#3750).
    assert limit_run(outcome[:4] + outcome[5:6], limited) == (4, None, None, None)
    assert limit_run(outcome[:4] + outcome[5:7], limited) == (5, None, t[6], t[6])
    # An outage is spared from the budget and ends a limit run.
    assert limit_run(outcome[3:4] + outcome[6:], limited) == (2, None, t[3], t[3])
    # "held" starts at the first limit or outage outcome, not any outcome.
    assert limit_run(outcome[2:4], limited) == (1, t[3], t[2], t[3])
    # Submit events themselves (previous state pending) are not outcomes.
    pending = [("submit", "pending", "r", 1, t[0], False)]
    assert limit_run(pending, limited) == (0, None, None, None)


@pytest.mark.parametrize(
    "result,counted",
    [
        (FamilyDeliveryResult(Status.ACCEPTED, 1), 1),
        (FamilyDeliveryResult(Status.UNKNOWN, 1), 1),
        (FamilyDeliveryResult(Status.TRANSIENT, 1), 0),
        (DAILY, 0),
    ],
)
def test_the_mail_role_counts_what_gmail_counts(
    family_mail,  # noqa: F811
    result,
    counted,
):
    """Accepted and uncertain recipients count toward the day; refusals do not."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        submit(message, family_mail, result)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
            assert sends_in_last_day() == counted
        # System health shows the same count through the definer function
        # (ADM-13 PR 2c), the web's only way to it: the web cannot read the
        # routed recipients the count is made of, and no other login may run
        # the function.
        with task_login(ServiceRole.WEB, exact=True):
            assert daily_sends() == counted
            with (
                pytest.raises(DatabaseError, match="permission denied"),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(f"SELECT routed_recipients FROM {RENDERS}")
        with (
            task_login(ServiceRole.SCHEDULER, exact=True),
            pytest.raises(DatabaseError, match="permission denied"),
            transaction.atomic(),
        ):
            daily_sends()


@pytest.mark.parametrize("age,counted", [(23 * 60 + 59, 1), (24 * 60 + 1, 0)])
def test_both_counts_use_the_same_24_hour_window(
    family_mail,  # noqa: F811
    age,
    counted,
):
    """An acceptance just inside 24 hours counts in both; just outside, in neither.

    The event is backdated as the schema owner with triggers paused for that
    one statement (outbox events are otherwise immutable).
    """
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        submit(message, family_mail, FamilyDeliveryResult(Status.ACCEPTED, 1))
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            "UPDATE stewardship_outbox_event SET created_at="
            "statement_timestamp()-make_interval(mins=>%s) "
            "WHERE message_id=%s AND previous_state='submitting'",
            [age, message.pk],
        )
        assert cursor.rowcount == 1
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
        assert sends_in_last_day() == counted
    with task_login(ServiceRole.WEB, exact=True):
        assert daily_sends() == counted


# Copy a message's real counted outcome event (version below 1000, never a
# copy) under a new id, command, version, age and outcome reason.
# Outbox events are immutable, so the schema owner writes it with triggers
# paused for that one statement.
COPY_EVENT = (
    "INSERT INTO stewardship_outbox_event SELECT (jsonb_populate_record("
    "NULL::stewardship_outbox_event, to_jsonb(e) || jsonb_build_object("
    "'id', gen_random_uuid(), 'command_id', gen_random_uuid(),"
    " 'version', e.version+%s, 'reason', %s, 'created_at',"
    " statement_timestamp()-make_interval(mins=>%s)))).*"
    " FROM stewardship_outbox_event e"
    " WHERE message_id=%s AND previous_state='submitting' AND version<1000"
)


@pytest.mark.parametrize(
    "recipients,ages,resumes,skipped",
    [
        # Exactly at the limit a one-recipient message still waits, so
        # sending resumes when the oldest send leaves the window.
        (4775, (20 * 60, 2 * 60), 0, False),
        # The same with a refused send and one older than 24 hours, which
        # neither count: were either counted, the answer would differ.
        (4775, (20 * 60, 2 * 60), 0, True),
        # Below the limit nothing waits.
        (4774, (20 * 60, 2 * 60), None, False),
        (4774, (20 * 60, 2 * 60), None, True),
        # Over it, the oldest send leaving is not enough: 9,550 stay.
        (4775, (20 * 60, 10 * 60, 60), 1, False),
        (3300, (20 * 60, 10 * 60, 60), 0, False),
        (9550, (60,), 0, False),
    ],
)
def test_sending_resumes_when_the_count_falls_below_the_family_limit(
    family_mail,  # noqa: F811
    recipients,
    ages,
    resumes,
    skipped,
):
    """The definer resume time is when the oldest sends' leaving brings the count under.

    One real accepted submission is widened to ``recipients`` routed
    addresses and copied to one counted send per age (minutes ago, oldest
    first); System health's resume time (#530) is 24 hours after the send
    at index ``resumes`` was recorded, or None below the limit. The counts
    the mail sender and the web read stay equal, and only web may run it.
    With ``skipped``, a refused send and one older than 24 hours are added,
    which 0012's WHERE clause leaves out, so the resume function drifting
    from it fails.
    """
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        submit(message, family_mail, FamilyDeliveryResult(Status.ACCEPTED, 1))
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            f"UPDATE {RENDERS} SET routed_recipients=(SELECT jsonb_agg("
            "format('r%%s@example.org', n)) FROM generate_series(1,%s) n)"
            " WHERE message_id=%s",
            [recipients, message.pk],
        )
        for index, age in enumerate(ages[1:], start=1):
            cursor.execute(COPY_EVENT, [1000 * index, "smtp_accepted", age, message.pk])
        if skipped:
            cursor.execute(COPY_EVENT, [5000, "smtp_transient", 3 * 60, message.pk])
            cursor.execute(COPY_EVENT, [6000, "smtp_accepted", 25 * 60, message.pk])
        cursor.execute(
            "UPDATE stewardship_outbox_event SET created_at="
            "statement_timestamp()-make_interval(mins=>%s) "
            "WHERE message_id=%s AND previous_state='submitting' AND version<1000",
            [ages[0], message.pk],
        )
        cursor.execute(
            "SELECT created_at+interval '24 hours' FROM stewardship_outbox_event"
            " WHERE message_id=%s AND previous_state='submitting'"
            " AND version<5000 ORDER BY created_at",
            [message.pk],
        )
        leaves = [row[0] for row in cursor.fetchall()]
    assert len(leaves) == len(ages)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
        assert sends_in_last_day() == recipients * len(ages)
    with task_login(ServiceRole.WEB, exact=True):
        assert daily_sends() == recipients * len(ages)
        assert daily_resume() == (None if resumes is None else leaves[resumes])
    with (
        task_login(ServiceRole.SCHEDULER, exact=True),
        pytest.raises(DatabaseError, match="permission denied"),
        transaction.atomic(),
    ):
        daily_resume()


def test_a_full_day_defers_after_the_claim_without_sending(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """Over the limit, the claimed Task waits 15 minutes as a hold, not a failure.

    Deferring after the claim moves not_before forward, so the queue goes quiet
    instead of refusing (and logging) the same claim on every scan.
    """
    harness, path = dispatch_worker
    calls = []
    monkeypatch.setattr(
        f"{TASKS}.submit_family",
        provider_returning(FamilyDeliveryResult(Status.ACCEPTED, 1), calls),
    )
    monkeypatch.setattr(f"{TASKS}.over_daily_limit", lambda *args: True)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        deliver(harness, path, message)
    message.refresh_from_db()
    task = TaskRun.objects.get(pk=message.task_id)
    assert calls == [] and message.attempt == 0 and message.state == "pending"
    assert task.state == "retry_wait"
    assert (
        timedelta(minutes=14)
        < task.not_before - timezone.now()
        <= timedelta(minutes=21)
    )
    assert TaskPhase(last_retry(task.pk).phase) is TaskPhase.RECONCILING
    # Still pending, but not mail being sent soon: it does not hold source
    # refreshes while the cap lasts (#868).
    assert not working_messages(OutboxMessage.objects.filter(pk=message.pk)).exists()


def test_limit_deferrals_never_exhaust_the_preparation_budget(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """More limit deferrals than MAX_ATTEMPTS still leave the whole budget.

    A later crash or lease loss must not turn the message into a failure just
    because it waited out several limits.
    """
    harness, path = dispatch_worker
    calls = []
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(DAILY, calls))
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 2)
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        for _ in range(3):
            deliver(harness, path, message)
            Event().wait(1.1)
    message.refresh_from_db()
    assert len(calls) == 3 and message.state == "retry_wait"
    task = TaskRun.objects.get(pk=message.task_id)
    assert task.state == "retry_wait" and task.attempt == 3
    assert preparation_attempts(_status(task)) == 0
    assert TaskPhase(last_retry(task.pk).phase) is TaskPhase.RECONCILING


def test_a_limit_holds_new_sends_until_it_lifts():
    """A limit hold is separate from outages: a healthy result cannot clear it."""
    circuit = DeliveryCircuit()
    assert circuit.hold(3600)
    assert not circuit.hold(60)
    circuit.observe(ProviderHealth.HEALTHY)
    assert 3500 < circuit.limit_remaining() <= 3600
    assert not circuit.halted.is_set() and circuit.failures == 0
    # A healthy observation followed by a limit still starts one hold.
    other = DeliveryCircuit()
    other.observe(ProviderHealth.HEALTHY)
    assert other.hold(900) and other.limit_remaining() > 0


def test_the_daily_count_is_reused_briefly(monkeypatch):
    """Thousands of queued messages read the count once per window."""
    calls = []
    monkeypatch.setattr(f"{TASKS}.sends_in_last_day", lambda: calls.append(1) or 5)
    circuit = DeliveryCircuit()
    assert [circuit.daily_sends() for _ in range(100)] == [5] * 100
    assert len(calls) == 1


@pytest.mark.parametrize("limited", [True, False])
def test_an_alert_at_a_limit_keeps_its_budget(routing, monkeypatch, limited):  # noqa: F811
    """Operational alerts wait out a sending limit instead of failing."""
    from parishkit.stewardship.jobs import operational_dispatch

    from .test_operational_dispatch_postgresql import allocated, begin
    from .test_operational_dispatch_postgresql import claim as claim_alert

    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 1)
    store = routing[0]
    message = allocated(routing)[0].outbox
    result = DAILY if limited else FamilyDeliveryResult(Status.TRANSIENT, 1)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim_alert(message, store)
        begin(message, execution, store)
        status = operational_dispatch.finish_submission(
            message.pk, execution.claim, result
        )
    assert status.state.value == ("retry_wait" if limited else "permanent_failure")


def test_accepted_since_reads_real_acceptances(family_mail):  # noqa: F811
    """The give-up guard sees an acceptance under the exact mail role."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        before = timezone.now() - timedelta(minutes=1)
        submit(message, family_mail, FamilyDeliveryResult(Status.ACCEPTED, 1))
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
            assert family_mail_dispatch.accepted_since(before)
            assert not family_mail_dispatch.accepted_since(
                timezone.now() + timedelta(minutes=1)
            )


@pytest.mark.parametrize(
    "reason,evidence,shared",
    [
        ("smtp_unavailable", '{"health":"unavailable","protocol":1}', True),
        ("smtp_transient", '{"health":"unavailable","protocol":1}', True),
        # An uncertain result is never retried, so it is never spared.
        ("smtp_delivery_unknown", '{"health":"unavailable","protocol":1}', False),
        ("smtp_transient", '{"health":"healthy","protocol":1}', False),
        ("smtp_transient", None, False),
    ],
)
def test_only_retryable_outage_results_are_shared_faults(reason, evidence, shared):
    """The outage inference needs both unavailable health and a retryable result."""
    assert family_mail_dispatch.shared_fault(reason, evidence) is shared


def test_only_recent_acceptances_keep_a_limited_message_waiting(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """Past LIMIT_GIVE_UP, only acceptances inside the window count as draining.

    One acceptance soon after the run began must not keep a message waiting
    for the rest of its life.
    """
    harness, path = dispatch_worker
    calls, seen = [], []
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(DAILY, calls))
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_GIVE_UP", timedelta(0))
    monkeypatch.setattr(family_mail_dispatch, "ACCEPTANCE_WINDOW", timedelta(0))
    monkeypatch.setattr(
        family_mail_dispatch, "accepted_since", lambda instant: seen.append(instant)
    )
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        deliver(harness, path, message)
        Event().wait(1.1)
        deliver(harness, path, message)
    message.refresh_from_db()
    task = TaskRun.objects.get(pk=message.task_id)
    started = TaskRunEvent.objects.filter(run_id=task.pk).earliest("version")
    # The window (now), not the start of the run a second earlier, is asked.
    assert len(seen) == 1 and seen[0] > started.created_at + timedelta(seconds=1)
    assert message.state == "permanent_failure"


def test_the_absolute_cap_fails_even_while_mail_flows(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """Recent acceptances never keep a limited message waiting past the cap."""
    harness, path = dispatch_worker
    calls = []
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(DAILY, calls))
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_GIVE_UP", timedelta(0))
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_GIVE_UP_ABSOLUTE", timedelta(0))
    monkeypatch.setattr(family_mail_dispatch, "accepted_since", lambda _: True)
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        deliver(harness, path, message)
        Event().wait(1.1)
        deliver(harness, path, message)
    message.refresh_from_db()
    assert len(calls) == 2 and message.state == "permanent_failure"


def test_a_data_rate_refusal_waits_without_pausing_other_mail(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """The same message refused at DATA with 421 4.7.x, over and over.

    It is a per-message limit (see test_a_rate_refusal_of_data_is_per_message):
    far more refusals than the attempt budget leave it waiting, not failed,
    and the worker's circuit never holds, so other Families' mail flows.
    """
    harness, path = dispatch_worker
    calls = []
    refused = FamilyDeliveryResult(
        Status.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit="message"
    )
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(refused, calls))
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 2)
    fast = {"daily": 1, "rate": 1, "message": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        for _ in range(4):
            owner = deliver(harness, path, message)
            circuit = owner.admit.keywords["circuit"]
            assert circuit.limit_remaining() == 0 and not circuit.blocks_new_send()
            Event().wait(1.1)
    message.refresh_from_db()
    assert len(calls) == 4 and message.state == "retry_wait"
    assert TaskRun.objects.get(pk=message.task_id).state == "retry_wait"
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
        assert family_mail_dispatch.limit_history(message)[0] == 4


def test_a_long_outage_fails_no_message(dispatch_worker, monkeypatch):  # noqa: F811
    """Outage results are definitely unsent shared faults, never the message's.

    More of them than the attempt budget leave the message and its Task
    waiting; only LIMIT_GIVE_UP_ABSOLUTE after its first outcome does it fail.
    """
    harness, path = dispatch_worker
    calls = []
    outage = FamilyDeliveryResult(Status.UNAVAILABLE, 1)
    monkeypatch.setattr(f"{TASKS}.submit_family", provider_returning(outage, calls))
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(family_mail_dispatch, "RETRY_BASE_SECONDS", 1)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        for attempt in range(3):
            # A fresh worker each time: this is about the budget, not the pause.
            deliver(harness, path, message)
            Event().wait(2**attempt + 0.1)
        message.refresh_from_db()
        assert message.state == "retry_wait" and message.attempt == 3
        task = TaskRun.objects.get(pk=message.task_id)
        assert task.state == "retry_wait"
        monkeypatch.setattr(
            family_mail_dispatch, "LIMIT_GIVE_UP_ABSOLUTE", timedelta(0)
        )
        deliver(harness, path, message)
    message.refresh_from_db()
    assert len(calls) == 4 and message.state == "permanent_failure"


def test_a_throttled_alert_keeps_the_ordinary_retry_schedule(routing):  # noqa: F811
    """Only Family mail backs off for hours when every address is throttled (#382)."""
    from parishkit.stewardship.jobs import operational_dispatch

    from .test_operational_dispatch_postgresql import allocated, begin
    from .test_operational_dispatch_postgresql import claim as claim_alert

    store = routing[0]
    message = allocated(routing)[0].outbox
    throttled = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim_alert(message, store)
        begin(message, execution, store)
        status = operational_dispatch.finish_submission(
            message.pk, execution.claim, throttled
        )
    message.refresh_from_db()
    assert status.state.value == "retry_wait"
    # The ordinary first retry (30 s), not the Family throttle step (15 min).
    assert message.not_before - timezone.now() <= timedelta(seconds=31)


def test_a_throttled_family_message_waits_fifteen_minutes(family_mail):  # noqa: F811
    """A Family message whose every address was throttled starts at 15 minutes."""
    throttled = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        status = submit(message, family_mail, throttled)
    message.refresh_from_db()
    assert status.state.value == "retry_wait"
    wait = message.not_before - timezone.now()
    assert timedelta(minutes=14) < wait <= timedelta(minutes=15, seconds=5)


def short_budget(monkeypatch, results):
    """Two attempts, short waits, and a provider that answers ``results`` in turn.

    Returns the semantic key of each email handed to the provider.
    """
    calls = []

    def provider(value, settings, mail, **kwargs):
        """Record the email, then give the next answer."""
        calls.append(mail.semantic_key)
        return results[len(calls) - 1]

    monkeypatch.setattr(f"{TASKS}.submit_family", provider)
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(family_mail_dispatch, "RECIPIENT_RETRY_SECONDS", (1,))
    return calls


def attempt_once(harness, path, message, run):
    """One attempt of the message's task ``run`` once it is due; the new state."""
    from types import SimpleNamespace

    from .test_family_mail_worker_postgresql import wait_until_due

    task = SimpleNamespace(task_id=run)
    wait_until_due(task)
    deliver(harness, path, task)
    message.refresh_from_db()
    return message.state, TaskRun.objects.get(pk=run).state


def test_an_email_sent_again_gets_its_full_budget_each_time(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """Sent again twice, an email gets both its tries each time (#3750).

    The first refusal after each Send it again waits for another try, the
    second spends the new budget, and the history keeps every attempt. It is
    accepted once, at the last one.
    """
    from parishkit.stewardship.campaigns.schedule_models import ScheduleFulfillment

    from .test_delivery_resolution_postgresql import resolve
    from .test_policy_postgresql import user

    harness, path = dispatch_worker
    refused = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
    accepted = FamilyDeliveryResult(Status.ACCEPTED, 1)
    calls = short_budget(monkeypatch, [refused] * 5 + [accepted])
    admin = user("admin@example.org")
    waiting = ("retry_wait", "retry_wait")
    failed = ("permanent_failure", "failed")
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        run = message.task_id
        assert attempt_once(harness, path, message, run) == waiting
        assert attempt_once(harness, path, message, run) == failed
        run = resolve(harness, admin, message, "retry_failed").retry_task_id
        assert attempt_once(harness, path, message, run) == waiting
        assert attempt_once(harness, path, message, run) == failed
        assert not ScheduleFulfillment.objects.exists()
        run = resolve(harness, admin, message, "retry_failed").retry_task_id
        assert attempt_once(harness, path, message, run) == waiting
        assert attempt_once(harness, path, message, run) == ("delivered", "succeeded")
    assert len(calls) == 6 and len(set(calls)) == 1
    assert message.attempt == 6
    outcomes = OutboxEvent.objects.filter(message=message, previous_state="submitting")
    assert sorted(outcomes.values_list("attempt", flat=True)) == [1, 2, 3, 4, 5, 6]
    assert outcomes.filter(reason="smtp_accepted").count() == 1
    assert ScheduleFulfillment.objects.count() == 1


def test_an_uncertain_outcome_stops_an_email_that_was_sent_again(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """A new budget never tries again after an uncertain outcome (#3750).

    The duplicate-risk resend of that email restarts no budget, as before:
    its next refusal, the second counted one, fails it.
    """
    from .test_delivery_resolution_postgresql import resolve
    from .test_policy_postgresql import user

    harness, path = dispatch_worker
    refused = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
    unknown = FamilyDeliveryResult(Status.UNKNOWN, 1)
    calls = short_budget(monkeypatch, [refused, refused, unknown, refused])
    admin = user("admin@example.org")
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        attempt_once(harness, path, message, message.task_id)
        attempt_once(harness, path, message, message.task_id)
        run = resolve(harness, admin, message, "retry_failed").retry_task_id
        uncertain = ("delivery_unknown", "failed")
        assert attempt_once(harness, path, message, run) == uncertain
        run = resolve(harness, admin, message, "resend").retry_task_id
        failed = ("permanent_failure", "failed")
        assert attempt_once(harness, path, message, run) == failed
    assert len(calls) == 4 and message.attempt == 4


def test_a_crash_after_a_limit_refusal_keeps_its_hold_marking(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """The RECONCILING phase commits with the outcome, not after it (#382 L3).

    The worker dies right after the limit refusal's outcome commits, at the
    first step after settlement (where the phase used to be written in a
    transaction of its own). After lease expiry and recovery the refusal
    must still read as a limit hold: it starts the limit run and is spared
    from the attempt budget, so one later ordinary transient does not fail
    the message.
    """
    from uuid import uuid4

    from parishkit.stewardship.jobs.dispatch import recover_hint
    from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE
    from parishkit.stewardship.jobs.queues import WorkQueue

    from .family_mail_builders import family_owner
    from .taskrun_builders import act
    from .test_family_mail_worker_postgresql import wait_until_due
    from .test_taskrun_postgresql import expire

    harness, path = dispatch_worker
    results = [DAILY, FamilyDeliveryResult(Status.TRANSIENT, 1)]
    calls = []

    def provider(value, settings, mail, **kwargs):
        calls.append(mail.semantic_key)
        return results[len(calls) - 1]

    monkeypatch.setattr(f"{TASKS}.submit_family", provider)
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(family_mail_dispatch, "RETRY_BASE_SECONDS", 1)
    monkeypatch.setattr(f"{TASKS}.RECOVERY_RETRY_SECONDS", 1)
    fast = {"daily": 1, "rate": 1}
    monkeypatch.setattr(family_mail_dispatch, "LIMIT_RETRY_SECONDS", fast)
    monkeypatch.setattr(f"{TASKS}.LIMIT_RETRY_SECONDS", fast)

    def crash(self, health, *, uncertain=False):
        """Die once the outcome is settled, before anything else is written."""
        raise RuntimeError("synthetic crash after settlement")

    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        owner = family_owner(harness, path)
        with monkeypatch.context() as patch:
            patch.setattr(DeliveryCircuit, "observe", crash)
            with pytest.raises(RuntimeError, match="synthetic crash"):
                deliver(harness, path, message, owner)
        message.refresh_from_db()
        task = TaskRun.objects.get(pk=message.task_id)
        # The outcome committed, the retry transition never did.
        assert message.state == "retry_wait" and task.state == "running"
        attempt = (task.pk, task.fence)
        assert TaskPhase(task.phase) is TaskPhase.RECONCILING
        assert not TaskRunEvent.objects.filter(
            run_id=task.pk, fence=task.fence, action="retryable_failure"
        ).exists()
        assert TaskRunEvent.objects.filter(
            run_id=task.pk,
            fence=task.fence,
            action="progress",
            phase=TaskPhase.RECONCILING,
        ).exists()
        expire(act(_status(task), "heartbeat", lease_seconds=1))
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert recover_hint(
                task.pk,
                queue=WorkQueue.MAIL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: owner},
            )
        task.refresh_from_db()
        # Recovery retried the Task under a later fence, still as a hold.
        assert task.state == "retry_wait" and (task.pk, task.fence) != attempt
        assert preparation_attempts(_status(task)) == 0
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
            spared, started, *_ = family_mail_dispatch.limit_history(message)
        assert spared == 1 and started is not None
        # Budget 2, attempt 2, one spared: an ordinary transient still retries.
        wait_until_due(message)
        deliver(harness, path, message, owner)
    message.refresh_from_db()
    assert len(calls) == 2 and message.attempt == 2
    assert message.state == "retry_wait"
    assert TaskRun.objects.get(pk=message.task_id).state == "retry_wait"


def _fail_after(module, execution, patch):
    """Mark the worker's renewal failed right after the outcome is recorded.

    Wraps ``module.finish_submission`` so the process-local ``failed`` flag
    is set between the outcome and the hold's RECONCILING marking, while the
    SQL lease is still valid (a renewal thread whose connection died).
    """
    real = module.finish_submission

    def finish(*args, **kwargs):
        status = real(*args, **kwargs)
        execution.control.failed.set()
        return status

    patch.setattr(module, "finish_submission", finish)


def _assert_hold_committed(message_id, task_id):
    """The refusal stayed a retry_wait hold, marked RECONCILING, not submitting."""
    from parishkit.stewardship.jobs.outbox_models import OutboxMessage

    message = OutboxMessage.objects.get(pk=message_id)
    task = TaskRun.objects.get(pk=task_id)
    assert message.state == "retry_wait"
    assert task.state == "running"
    assert TaskPhase(task.phase) is TaskPhase.RECONCILING
    assert TaskRunEvent.objects.filter(
        run_id=task.pk,
        fence=task.fence,
        action="progress",
        phase=TaskPhase.RECONCILING,
    ).exists()


def test_a_failed_renewal_never_rolls_back_a_family_limit_outcome(
    dispatch_worker,  # noqa: F811
    monkeypatch,
):
    """A definitely-unsent limit refusal commits even if renewal fails (#382 L3).

    The hold's marking shares the outcome's transaction. Written through
    Execution.progress(), the process-local failed flag raised there and
    rolled the outcome back, leaving the message submitting until recovery
    called it delivery_unknown. Only the later retry transition stops.
    """
    from uuid import uuid4

    from parishkit.stewardship.jobs import family_mail_delivery_tasks
    from parishkit.stewardship.jobs.dispatch import claim_hint
    from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE
    from parishkit.stewardship.jobs.lifetime import (
        ExecutionInterrupted,
        maintain_execution,
    )
    from parishkit.stewardship.jobs.queues import WorkQueue

    from .family_mail_builders import family_owner

    harness, path = dispatch_worker
    monkeypatch.setattr(f"{TASKS}.submit_family", lambda *args, **kwargs: DAILY)
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        owner = family_owner(harness, path)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
            execution = claim_hint(
                message.task_id,
                queue=WorkQueue.MAIL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: owner},
            )
            _fail_after(family_mail_delivery_tasks, execution, monkeypatch)
            with pytest.raises(ExecutionInterrupted), maintain_execution(execution):
                owner.execute(execution)
    _assert_hold_committed(message.pk, message.task_id)


def test_a_failed_renewal_never_rolls_back_an_alert_limit_outcome(
    routing,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """Operational mail settles a limit hold the same way (#382 L3).

    Its RECONCILING marking commits with the outcome, and a failed renewal
    between the two writes cannot roll the outcome back.
    """
    from uuid import uuid4

    from parishkit.stewardship.accounts.key_files import write_private
    from parishkit.stewardship.jobs import operational_mail_tasks
    from parishkit.stewardship.jobs.dispatch import claim_hint
    from parishkit.stewardship.jobs.lifetime import (
        ExecutionInterrupted,
        maintain_execution,
    )
    from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
    from parishkit.stewardship.jobs.queues import WorkQueue

    from .test_operational_dispatch_postgresql import allocated

    store = routing[0]
    message = allocated(routing)[0].outbox
    path = tmp_path / "workspace"
    write_private(path, b"synthetic-workspace")
    monkeypatch.setattr(
        operational_mail_tasks, "submit_operational_mail", lambda *a, **k: DAILY
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        handler = delivery_handler(store, credential_path=path)
        execution = claim_hint(
            message.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"outbox_delivery": handler},
        )
        _fail_after(operational_mail_tasks, execution, monkeypatch)
        with pytest.raises(ExecutionInterrupted), maintain_execution(execution):
            execution.handler.execute(execution)
    _assert_hold_committed(message.pk, message.task_id)
