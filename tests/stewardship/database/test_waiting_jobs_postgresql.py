"""Exports and alerts run while the invitations are being prepared (#4114).

The real scheduler scan publishes the hints, and one worker process takes a
preparation's hint through the real broker entry point. The hints of the other
jobs are never taken, as in a long preparation: they expire unread behind the
preparation's hints.
"""

import logging
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection, connections

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration
from parishkit.stewardship.jobs import family_mail_builds, family_mail_bulk
from parishkit.stewardship.jobs.broker import HINT_TASK, build_broker
from parishkit.stewardship.jobs.dispatch import claim_hint
from parishkit.stewardship.jobs.family_mail_tasks import TASK_TYPE as PREPARE
from parishkit.stewardship.jobs.family_mail_tasks import preparation_handler
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_fanout import TASK_TYPE as ALERT
from parishkit.stewardship.jobs.operational_fanout import fanout_handler
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scanning import RecentHints
from parishkit.stewardship.jobs.scheduler import (
    scan_newest,
    scan_once,
    scheduler_session,
)
from parishkit.stewardship.jobs.storage import change_run
from parishkit.stewardship.jobs.waiting_jobs import preparing as preparation_due
from parishkit.stewardship.jobs.waiting_jobs import waiting
from parishkit.stewardship.reports.directories import DirectoryQuery
from parishkit.stewardship.reports.directory_exports import create_directory_export
from parishkit.stewardship.reports.export_services import TASK_TYPE as EXPORT
from parishkit.stewardship.reports.export_tasks import export_handler

from .auth_builders import unguarded
from .campaign_builders import campaign_clock
from .task_logins import task_login
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    EXTRA,
    due,
    families,
    plan,
    prepare_owner,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_operational_fanout_postgresql import schedule
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)


def export(harness):
    """A code list an Administrator asks for on its page; its waiting Task."""
    actor = user("admin@example.org").pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        request = create_directory_export(
            harness.service.store,
            actor,
            campaign_id=harness.campaign.pk,
            query=DirectoryQuery(sort="duid"),
            postal=False,
            mac=harness.rings.mac,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
        )
    return TaskRun.objects.get(task_type=EXPORT, domain_request_id=request.pk)


def alert():
    """A new problem whose alert is still to be prepared; its waiting Task."""
    record_observation(
        IncidentKind.STORAGE_INTEGRITY,
        level=IncidentLevel.CRITICAL,
        policy=IncidentPolicy(),
    )
    (identifier,) = schedule()
    return TaskRun.objects.get(pk=identifier)


def published(store):
    """The hints of one real scheduler loop, in the queue's order."""
    options = dict(
        handlers={
            PREPARE: preparation_handler(scheduler=True),
            EXPORT: export_handler(scheduler=True),
            ALERT: fanout_handler(store, scheduler=True),
        },
        recent=RecentHints(drained=frozenset({PREPARE})),
    )
    hints = []
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        scan_newest(guard, publish=hints.append, **options)
        scan_once(guard, publish=hints.append, **options)
    return [hint.run_id for hint in hints]


def registry(harness, root):
    """The worker's handlers for the jobs of these tests."""
    store = harness.service.store
    return {
        PREPARE: prepare_owner(harness),
        EXPORT: export_handler(store=store, root=root, general=harness.rings.general),
        ALERT: fanout_handler(store),
    }


def take(handlers, run_id):
    """The worker's one general process takes one hint from its queue."""
    runtime = build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-password",
        service=ServiceRole.WORKER,
        handlers=handlers,
    )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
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


def claimed(handlers, task, lease):
    """A worker took this job; its lease ends ``lease`` from now."""
    with task_login(ServiceRole.WORKER, exact=True):
        assert claim_hint(
            task.pk, queue=WorkQueue.GENERAL, worker_id=uuid4(), handlers=handlers
        )
    behind(
        "UPDATE stewardship_task_run SET lease_expires_at=clock_timestamp()+%s"
        " WHERE id=%s",
        lease,
        task.pk,
    )


def actions(task):
    """What happened to one Task, in order, without its worker's own steps."""
    return [
        action
        for action in TaskRunEvent.objects.filter(run=task)
        .order_by("version")
        .values_list("action", flat=True)
        if action not in {"heartbeat", "progress"}
    ]


def first_preparation(hints):
    """The first hint of a preparation, as the worker meets it."""
    kinds = dict(TaskRun.objects.values_list("pk", "task_type"))
    assert PREPARE in {kinds[run_id] for run_id in hints}
    return next(run_id for run_id in hints if kinds[run_id] == PREPARE)


def finished():
    """The finished Tasks' types, in the order they were done."""
    return list(
        TaskRunEvent.objects.filter(action="complete")
        .order_by("created_at", "id")
        .values_list("run__task_type", flat=True)
    )


def prepared_once():
    """Every Family has exactly one prepared email, and nothing is left over."""
    messages = OutboxMessage.objects.filter(purpose="initial")
    assert messages.count() == EXTRA + 1
    assert messages.values("family_id").distinct().count() == EXTRA + 1
    states = TaskRun.objects.filter(task_type=PREPARE).values_list("state", flat=True)
    assert set(states) == {"succeeded"}


@pytest.fixture
def preparing(families, monkeypatch, tmp_path):  # noqa: F811
    """Due invitations, none prepared yet, and batches of one email."""
    harness, _path = families
    root = tmp_path / "reports"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(family_mail_bulk, "PREPARE_BATCH", 1)
    with campaign_clock(due()):
        plan()
        yield harness, root


def test_an_export_asked_for_during_a_preparation_runs_before_the_next_batch(
    preparing, monkeypatch
):
    """So does an alert; both waited for the whole preparation before."""
    harness, root = preparing
    waiting = [export(harness), alert()]
    names = [task.pk for task in waiting]
    due_at = max(task.not_before for task in waiting)
    with unguarded():
        TaskRun.objects.filter(pk__in=names).update(
            not_before=due_at + timedelta(days=1)
        )
    built = []
    real = family_mail_builds.build_preparation

    def build(task_id, **options):
        """Somebody asks for the export while the first batch is built."""
        if not built:
            behind(
                "UPDATE stewardship_task_run SET not_before=%s WHERE id = ANY(%s)",
                due_at,
                names,
            )
        built.append(task_id)
        return real(task_id, **options)

    monkeypatch.setattr(family_mail_builds, "build_preparation", build)
    hints = published(harness.service.store)
    take(registry(harness, root), first_preparation(hints))
    assert set(
        TaskRun.objects.filter(pk__in=names).values_list("state", flat=True)
    ) == {"succeeded"}
    done = finished()
    assert done[0] == PREPARE and set(done[1:3]) == {EXPORT, ALERT}
    assert done[3:] == [PREPARE] * EXTRA
    prepared_once()


def test_a_job_beside_a_preparation_starts_with_nothing_held(preparing):
    """No transaction, lock or claimed email of a batch is open meanwhile."""
    harness, root = preparing
    export(harness)
    handlers = registry(harness, root)
    seen = []

    def execute(execution):
        """Look at the database just before the export's own work."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype='advisory'"
                " AND database=(SELECT oid FROM pg_database"
                " WHERE datname=current_database())"
            )
            locks = cursor.fetchone()[0]
        claimed = TaskRun.objects.filter(task_type=PREPARE, state="running").count()
        seen.append((connection.in_atomic_block, locks, claimed))
        return real(execution)

    real = handlers[EXPORT].execute
    handlers[EXPORT] = replace(handlers[EXPORT], execute=execute)
    take(handlers, first_preparation(published(harness.service.store)))
    assert seen == [(False, 0, 0)]
    prepared_once()


@pytest.mark.parametrize("fault", ["refused", "error"])
def test_a_job_that_cannot_run_is_tried_once_and_the_preparation_goes_on(
    preparing, caplog, fault
):
    """Its log line names it, and its Task is left as after its own hint."""
    harness, root = preparing
    task = export(harness)
    handlers = registry(harness, root)
    owner, tries = handlers[EXPORT], []

    def admit(action, status):
        """Refuse the export's claim, as a hold would."""
        if action == "claim":
            tries.append(status.run_id)
            return False
        return owner.admit(action, status)

    def execute(execution):
        """Fail before anything is written."""
        tries.append(execution.claim.run_id)
        raise RuntimeError("synthetic")

    changed = {"admit": admit} if fault == "refused" else {"execute": execute}
    handlers[EXPORT] = replace(owner, **changed)
    hints = published(harness.service.store)
    with caplog.at_level(logging.INFO):
        take(handlers, first_preparation(hints))
    assert tries == [task.pk]
    named = [
        record.levelno
        for record in caplog.records
        if str(task.pk) in str(vars(record).values())
    ]
    assert (logging.INFO if fault == "refused" else logging.ERROR) in named
    task.refresh_from_db()
    # A job that failed after its claim recovers through its lease, as ever.
    assert task.state == ("queued" if fault == "refused" else "running")
    assert finished() == [PREPARE] * (EXTRA + 1)
    assert OutboxMessage.objects.filter(purpose="initial").count() == EXTRA + 1


@pytest.mark.parametrize("state", ["running", "abandoned"])
def test_a_job_whose_worker_died_runs_again_during_the_preparation(
    preparing, monkeypatch, state
):
    """It is recovered in a turn, waits as ever, and runs in a later turn.

    A job whose worker lives is left alone (#4121).
    """
    harness, root = preparing
    handlers = registry(harness, root)
    dead, alive = export(harness), alert()
    claimed(handlers, dead, timedelta(seconds=-1))
    claimed(handlers, alive, timedelta(minutes=10))
    if state == "abandoned":
        dead.refresh_from_db()
        with task_login(ServiceRole.WORKER, exact=True), work_transaction():
            change_run(
                run_id=dead.pk,
                action="lease_expired",
                expected_version=dead.version,
                actor_id=None,
                correlation_id=dead.correlation_id,
                admit=handlers[EXPORT].admit,
            )
    alive.refresh_from_db()
    waits = []
    real = family_mail_builds.build_preparation

    def build(task_id, **options):
        """Half a minute passes for the recovered export during one email."""
        row = TaskRun.objects.get(pk=dead.pk)
        if row.state == "retry_wait" and not waits:
            waits.append((row.not_before - row.updated_at).total_seconds())
            behind(
                "UPDATE stewardship_task_run SET not_before=clock_timestamp()"
                " WHERE id=%s",
                dead.pk,
            )
        return real(task_id, **options)

    monkeypatch.setattr(family_mail_builds, "build_preparation", build)
    # The preparation's handler takes the function above when it is made.
    handlers = registry(harness, root)
    take(handlers, first_preparation(published(harness.service.store)))
    assert len(waits) == 1 and 29 < waits[0] < 31
    recovered = ["claim", "lease_expired", "recovery_retry"]
    assert actions(dead)[-5:] == [*recovered, "claim", "complete"]
    assert finished()[-1] == PREPARE
    version = alive.version
    alive.refresh_from_db()
    assert (alive.state, alive.version) == ("running", version)
    prepared_once()


def test_a_job_that_always_kills_its_worker_ends_failed(preparing):
    """The fifth lost lease is the last: no turn starts it again."""
    harness, root = preparing
    handlers = registry(harness, root)
    task = export(harness)
    claimed(handlers, task, timedelta(seconds=-1))
    behind("UPDATE stewardship_task_run SET attempt=5, fence=5 WHERE id=%s", task.pk)
    handlers[EXPORT] = replace(handlers[EXPORT], execute=pytest.fail)
    take(handlers, first_preparation(published(harness.service.store)))
    assert actions(task)[-2:] == ["lease_expired", "recovery_fail"]
    assert finished() == [PREPARE] * (EXTRA + 1)
    prepared_once()


def test_the_lookup_sees_its_own_queue_only(preparing):
    """With the worker's login; the oldest job of each kind comes first."""
    harness, _root = preparing
    task = export(harness)
    copies = []
    for kind, minutes in ((EXPORT, 2), ("report_facts", 1), ("source_refresh", 9)):
        copy = TaskRun.objects.get(pk=task.pk)
        copy.pk = copy.root_id = uuid4()
        copy.task_type, copy.domain_request_id = kind, uuid4()
        copy.idempotency_key = str(uuid4())
        copy.not_before = task.not_before - timedelta(minutes=minutes)
        with unguarded():
            copy.save(force_insert=True)
        copies.append(copy.pk)
    older, facts, _refresh = copies
    kinds = [EXPORT, "report_facts", PREPARE]
    with task_login(ServiceRole.WORKER, exact=True):
        rows = waiting(kinds, (PREPARE,))
        assert rows == [
            (older, EXPORT, 1),
            (facts, "report_facts", 1),
            (task.pk, EXPORT, 2),
        ]
        assert waiting(kinds, (PREPARE,), [older, facts]) == [(task.pk, EXPORT, 1)]
        assert preparation_due()
    with unguarded():
        TaskRun.objects.filter(task_type=PREPARE).update(
            not_before=task.not_before + timedelta(days=1)
        )
    with task_login(ServiceRole.WORKER, exact=True):
        assert not preparation_due()
