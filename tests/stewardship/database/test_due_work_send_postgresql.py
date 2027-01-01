"""A bulk Family send's backlog under the real scheduler login (#634).

The bulk fixture's six Families stand in for a thousand: their invitation is
planned and prepared, and its delivery tasks are moved 20 minutes into the
past, as if the mail consumers had not reached them yet. The scan, its reads
of the send and the checkpoint trigger all run as the restricted scheduler.
The thresholds themselves are unit tested in ``test_due_work_send.py``.
"""

from uuid import uuid4

import pytest
from django.db import connection, connections, transaction

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import Handler, WorkQueue, execute_hint
from parishkit.stewardship.jobs.due_work_health import DueWorkScan
from parishkit.stewardship.jobs.due_work_models import DueWorkHealth
from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE as DELIVERY
from parishkit.stewardship.jobs.family_mail_tasks import TASK_TYPE as PREPARE
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.scheduler import scan_once, scheduler_session
from parishkit.stewardship.observability import Event as LogEvent
from parishkit.stewardship.source import send_hold

from .campaign_builders import campaign_clock
from .task_logins import task_login
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    EXTRA,
    due,
    families,
    plan,
    prepare_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
FAMILIES = EXTRA + 1


def backdate(table, column, minutes, where):
    """Move a fixture time into the past with the table's guards briefly off.

    Only this disposable database's fixture rows change; the scan, its reads
    and the checkpoint trigger that follow run with every guard installed.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        cursor.execute(
            f"UPDATE {table} SET {column}=clock_timestamp()-make_interval(secs=>%s) "
            f"WHERE {where}",
            [minutes * 60],
        )
        cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


@pytest.fixture
def backlog(families):  # noqa: F811
    """The invitation prepared, its delivery tasks due 20 minutes ago."""
    harness, path = families
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
    assert (
        OutboxMessage.objects.filter(purpose="initial", state="pending").count()
        == FAMILIES
    )
    backdate(
        "stewardship_task_run",
        "not_before",
        20,
        f"task_type='{DELIVERY}' AND state='queued'",
    )
    return harness, path


@pytest.fixture
def in_progress(monkeypatch):
    """Six remaining messages count as a send in progress, as ten would."""
    real = send_hold.family_send_active
    monkeypatch.setattr(send_hold, "family_send_active", lambda: real(minimum=1))


def scan(**kwargs):
    """One sweep (one page with ``limit``) by the real scheduler login."""
    handlers = {
        DELIVERY: Handler(WorkQueue.MAIL, lambda *args: True, lambda _: None),
        PREPARE: Handler(WorkQueue.GENERAL, lambda *args: True, lambda _: None),
    }
    with (
        campaign_clock(due()),
        task_login(ServiceRole.SCHEDULER, exact=True),
        scheduler_session() as guard,
    ):
        result = scan_once(
            guard,
            handlers=handlers,
            publish=lambda _: None,
            health=DueWorkScan(),
            **kwargs,
        )
    if not kwargs:
        assert result.cursor is None
        return DueWorkHealth.objects.get()
    return result


def escalate():
    """Treat the current late window as 20 minutes old, then scan again.

    As ``test_due_work_health_postgresql.aged_checkpoint`` does, the last
    observation is also moved 40 seconds back, past the scan's write throttle.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE stewardship_due_work_health "
            "DISABLE TRIGGER stewardship_due_work_health_guard"
        )
        cursor.execute(
            "UPDATE stewardship_due_work_health SET "
            "late_since=clock_timestamp()-interval '20 minutes', "
            "scan_started_at=clock_timestamp()-interval '41 seconds', "
            "observed_at=clock_timestamp()-interval '40 seconds'"
        )
        cursor.execute(
            "ALTER TABLE stewardship_due_work_health "
            "ENABLE TRIGGER stewardship_due_work_health_guard"
        )
    scan()
    return OperationalLog.objects.get(event=LogEvent.DUE_WORK_LAG)


def test_a_progressing_send_is_not_late(backlog, in_progress, monkeypatch):
    """Tasks 20 minutes past due, but an email was just sent: no lag."""
    send_first(backlog, monkeypatch)
    assert scan().signal == "clear"
    assert not OperationalLog.objects.filter(event=LogEvent.DUE_WORK_LAG).exists()


def test_a_stalled_send_raises_with_its_context(backlog, in_progress):
    """Nothing prepared or settled since it fell due: late, naming the send."""
    from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition

    # Prepared 25 minutes ago, ahead of the due time, and untouched since.
    backdate("stewardship_task_run", "created_at", 25, f"task_type='{DELIVERY}'")
    assert scan().signal == "late"
    failure = escalate()
    assert failure.level == "CRITICAL" and failure.schema == "due_work"
    context = failure.context
    definition = ScheduleDefinition.objects.get()
    assert context["definition_id"] == str(definition.pk)
    assert context["revision_id"] == str(definition.current_revision_id)
    assert (context["remaining_count"], context["done_count"]) == (FAMILIES, 0)
    # Preparation before the due time is not progress: stalled since then.
    assert 1200 <= context["stall_seconds"] == context["elapsed_seconds"] < 1300
    assert context["limit_seconds"] == 600
    assert "last_progress_unix_seconds" not in context
    assert context["task_type"] == DELIVERY


@pytest.fixture
def unprepared(families):  # noqa: F811
    """An invitation whose every preparation fell due 20 minutes ago (#4492)."""
    with campaign_clock(due()):
        plan()
    backdate("stewardship_task_run", "not_before", 20, f"task_type='{PREPARE}'")
    return families


def waiting():
    """The preparations still to do."""
    return TaskRun.objects.filter(task_type=PREPARE, state="queued")


def prepare(harness, count):
    """Really prepare ``count`` of the waiting emails, one at a time."""
    from .test_family_mail_bulk_postgresql import prepare_owner

    options = dict(
        queue=WorkQueue.GENERAL,
        worker_id=uuid4(),
        handlers={PREPARE: prepare_owner(harness, bulk=None)},
    )
    with campaign_clock(due()):
        for run_id in list(waiting().values_list("pk", flat=True)[:count]):
            with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
                assert execute_hint(run_id, **options)
            connections.close_all()


def send_first(invitation, monkeypatch):
    """Really send one prepared email."""
    from parishkit.stewardship.jobs import family_mail_delivery_tasks

    from .test_family_mail_bulk_postgresql import Provider, single

    harness, path = invitation
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Provider())
    with campaign_clock(due()):
        single(harness, path, OutboxMessage.objects.first().task_id)
    assert OutboxMessage.objects.filter(state="delivered").count() == 1


def test_an_invitation_that_is_being_prepared_is_not_late(
    unprepared, in_progress, monkeypatch
):
    """Emails of the send are prepared and sent while others still wait."""
    prepare(unprepared[0], 2)
    send_first(unprepared, monkeypatch)
    assert waiting().count() == FAMILIES - 2
    assert scan().signal == "clear"


def test_a_dead_sender_is_late_while_emails_are_prepared(unprepared, in_progress):
    """Nothing was sent for 20 minutes, though an email was prepared just now."""
    prepare(unprepared[0], 2)
    first = OutboxMessage.objects.order_by("id").first()
    for column in ("created_at", "not_before"):
        backdate("stewardship_task_run", column, 20, f"id='{first.task_id}'")
    assert scan().signal == "late"
    context = escalate().context
    assert context["task_type"] == DELIVERY
    assert (context["remaining_count"], context["done_count"]) == (FAMILIES, 0)
    assert 1200 <= context["stall_seconds"] < 1300


def test_a_dead_worker_is_late_while_emails_are_sent(
    unprepared, in_progress, monkeypatch
):
    """Nothing was prepared for 19 minutes, though an email was sent just now."""
    prepare(unprepared[0], 2)
    backdate("stewardship_task_run", "created_at", 19, f"task_type='{DELIVERY}'")
    send_first(unprepared, monkeypatch)
    assert scan().signal == "late"
    context = escalate().context
    assert context["task_type"] == PREPARE
    assert (context["remaining_count"], context["done_count"]) == (FAMILIES - 1, 1)
    assert 1140 <= context["stall_seconds"] < 1200


def test_a_preparation_that_failed_for_good_is_not_left_to_send(unprepared):
    """Only a person prepares it again, so Mail queue counts it as failed."""
    from parishkit.stewardship.jobs import due_work_health
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act

    act(act(_status(waiting().first()), "claim"), "permanent_failure")
    tickets = list(waiting().values_list("domain_request_id", flat=True))
    with (
        campaign_clock(due()),
        task_login(ServiceRole.SCHEDULER, exact=True),
        transaction.atomic(),
    ):
        (send,) = set(due_work_health.family_sends(tickets).values())
        evidence = due_work_health.send_evidence(*send, PREPARE)
    assert evidence.remaining == len(tickets) == FAMILIES - 1


def confirmation(harness):
    """A Family answers now: the delivery task of its confirmation email."""
    from .test_receipt_dispatch_postgresql import receipt

    with campaign_clock(due()):
        return receipt(harness).task_id


def waited(run_id, seconds):
    """Let that task have been due for ``seconds``."""
    backdate("stewardship_task_run", "not_before", seconds / 60, f"id='{run_id}'")


def test_a_confirmation_may_wait_ten_minutes_beside_a_send(
    backlog, in_progress, monkeypatch
):
    """385 seconds, the longest the load test measured, is not late; over ten
    minutes is, and is told once it has lasted the escalation window (#4492)."""
    send_first(backlog, monkeypatch)
    run_id = confirmation(backlog[0])
    waited(run_id, 385)
    assert scan().signal == "clear"
    waited(run_id, 660)
    assert scan().signal == "late"
    assert not OperationalLog.objects.filter(event=LogEvent.DUE_WORK_LAG).exists()
    failure = escalate()
    context = failure.context
    assert failure.level == "CRITICAL"
    assert 660 <= context.pop("lag_seconds") < 760
    assert context == {"task_type": DELIVERY, "count": 1, "limit_seconds": 600}


def test_a_confirmation_without_a_send_keeps_the_per_task_rule(families):  # noqa: F811
    """91 seconds is late when no send is in progress."""
    waited(confirmation(families[0]), 91)
    assert scan().signal == "late"
    context = escalate().context
    assert 91 <= context.pop("lag_seconds") < 190
    assert context == {"task_type": DELIVERY, "count": 1, "limit_seconds": 90}


def test_a_dead_sender_is_told_by_the_send_while_confirmations_may_wait(
    backlog, in_progress
):
    """The send's own deliveries show it at their usual time."""
    backdate("stewardship_task_run", "created_at", 25, f"task_type='{DELIVERY}'")
    waited(confirmation(backlog[0]), 385)
    assert scan().signal == "late"
    context = escalate().context
    assert context["task_type"] == DELIVERY and "definition_id" in context
    assert 1200 <= context["stall_seconds"] < 1300
    assert context["limit_seconds"] == 600 and "other_late_count" not in context


def test_an_invitation_that_nothing_prepares_is_late(unprepared, in_progress):
    """Standing still for 20 minutes: late, naming the send and its work."""
    assert scan().signal == "late"
    context = escalate().context
    assert context["task_type"] == PREPARE and "definition_id" in context
    assert (context["remaining_count"], context["done_count"]) == (FAMILIES, 0)
    assert 1200 <= context["stall_seconds"] < 1300
    assert context["limit_seconds"] == 600


def test_the_last_few_preparations_keep_the_per_task_rule(unprepared):
    """Fewer than ten pieces of work left: 90 seconds each, as before."""
    assert scan().signal == "late"
    context = escalate().context
    assert 1200 <= context.pop("lag_seconds") < 1300
    assert context == {"task_type": PREPARE, "count": FAMILIES, "limit_seconds": 90}


def test_an_email_only_a_person_sends_again_is_not_left_to_send(backlog):
    """Its delivery task failed for good, so the send no longer waits for it
    (#3734); the scheduler's login may read what says so."""
    from parishkit.stewardship.jobs import due_work_health
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act

    failed, *_rest = messages = list(OutboxMessage.objects.order_by("id"))
    run = _status(TaskRun.objects.get(pk=failed.task_id))
    act(act(run, "claim"), "permanent_failure")
    with (
        campaign_clock(due()),
        task_login(ServiceRole.SCHEDULER, exact=True),
        transaction.atomic(),
    ):
        ids = [message.pk for message in messages]
        (send,) = set(due_work_health.family_sends(ids).values())
        evidence = due_work_health.send_evidence(*send, DELIVERY)
    assert (evidence.remaining, evidence.done) == (FAMILIES - 1, 0)


def test_without_a_send_in_progress_the_per_task_rule_applies(backlog):
    """Fewer than ten messages left is a send's tail: each task is judged alone."""
    assert scan().signal == "late"
    context = escalate().context
    assert 1200 <= context.pop("lag_seconds") < 1300
    assert context == {"task_type": DELIVERY, "count": FAMILIES, "limit_seconds": 90}


def test_a_send_prepared_ahead_progresses_by_its_settled_messages(
    backlog, in_progress, monkeypatch
):
    """The production path: prepared before its due time, progress from sending.

    Every delivery task was created 25 minutes ago, before the send fell due
    20 minutes ago, so preparation is no progress. Two messages are then
    really sent through the one-at-a-time mail path; their delivery tasks'
    last change (``max(updated_at)`` along each task chain) is the send's
    progress, and the remaining four tasks' 20-minute wait is not late.
    """
    from parishkit.stewardship.jobs import due_work_health, family_mail_delivery_tasks

    from .test_family_mail_bulk_postgresql import Provider, single

    harness, path = backlog
    backdate("stewardship_task_run", "created_at", 25, f"task_type='{DELIVERY}'")
    # Without any settled message the send has stalled since it fell due.
    assert scan().signal == "late"
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        for message in OutboxMessage.objects.order_by("id")[:2]:
            single(harness, path, message.task_id)
    assert OutboxMessage.objects.filter(state="delivered").count() == 2
    sent = TaskRun.objects.filter(
        root_id__in=OutboxMessage.objects.filter(state="delivered").values("task_id")
    )
    progress = max(sent.values_list("updated_at", flat=True))
    with campaign_clock(due()), transaction.atomic():
        messages = list(OutboxMessage.objects.values_list("id", flat=True))
        (send,) = set(due_work_health.family_sends(messages).values())
        evidence = due_work_health.send_evidence(*send, DELIVERY)
    assert (evidence.remaining, evidence.done) == (FAMILIES - 2, 2)
    assert evidence.last_progress_at == progress
    assert scan().signal == "clear"


def test_a_failed_send_read_is_unknown_and_paging_advances(
    backlog, in_progress, monkeypatch
):
    """A broken progress read leaves the page unknown; the cursor still moves."""
    from parishkit.stewardship.jobs import due_work_health

    monkeypatch.setattr(due_work_health, "_SEND_EVIDENCE", "SELECT 1/0")
    assert scan().signal == "unknown"
    first = scan(limit=1)
    assert first.cursor is not None
    assert scan(limit=1, cursor=first.cursor).cursor != first.cursor
