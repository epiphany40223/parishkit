"""report_facts takes over an exact generation whose owner holds no live lease.

An exact export or report email preparation that owns a building
generation but has no running run with a live lease (it waits out a retry,
is queued again, or crashed) used to keep the ordinary window unclaimable
until report_facts used up its attempts (#3064). claim_rebuild and the
database's fact runtime binding (frozen migration 0230) now let the
ordinary build adopt it; a live owner, or an owner of any other type, still
keeps it. These tests drive the real worker paths on real PostgreSQL.
"""

from uuid import uuid4

import pytest
from django.db import IntegrityError, connection

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import claim_hint, recover_hint
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.ownership import TaskClaim
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status, change_run, enqueue
from parishkit.stewardship.reports import fact_tasks
from parishkit.stewardship.reports.demand import requested_inputs
from parishkit.stewardship.reports.exact_models import ExactExportResolution
from parishkit.stewardship.reports.facts import begin_fact_set
from parishkit.stewardship.reports.models import (
    CampaignDailyFactSet,
    CampaignFactRebuildDemand,
    FactBuildReceipt,
)

from .source_builders import permit
from .task_logins import task_login
from .taskrun_builders import act
from .test_exact_export_liveness_postgresql import abandon, ordinary_current
from .test_exact_export_recovery_postgresql import interrupt_build
from .test_exact_exports_postgresql import request_exact, run_exact
from .test_fact_tasks_postgresql import execute, pause_past_retry
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)


def park(request, seconds):
    """Send the export's crashed run to retry_wait for ``seconds``."""
    with work_transaction():
        return act(
            _status(TaskRun.objects.get(pk=request.task_id)),
            "retryable_failure",
            retry_seconds=seconds,
        )


def owned(root):
    """Whether ``root``'s generation is building under a report_facts run of it."""
    facts = CampaignDailyFactSet.objects.get()
    return TaskRun.objects.filter(pk=facts.task_id, root_id=root).exists()


def test_export_parked_in_retry_wait_is_taken_over_then_reuses_the_build(
    response_service, monkeypatch
):
    """A real export holding the generation waits out a retry; report_facts
    takes the generation over, finishes and publishes it, and the export,
    once due, hands off that same ready generation.

    Before #3064 the claim step found the window unclaimable and gave its
    claim back, though nothing was building.
    """
    request = request_exact(response_service, user("admin@example.org"))
    facts = interrupt_build(response_service, request, monkeypatch)
    root = ordinary_current()
    # Not yet due, so the export's claim priority does not hold report_facts.
    park(request, 3)
    with task_login(ServiceRole.WORKER, exact=True):
        assert execute(root)
    run = TaskRun.objects.get(pk=root)
    assert (run.state, run.attempt) == ("succeeded", 1)
    assert FactBuildReceipt.objects.get(task_id=root).fact_set_id == facts.pk
    facts.refresh_from_db()
    assert facts.state == "ready"
    assert TaskRun.objects.get(pk=facts.task_id).root_id == root
    assert TaskRun.objects.get(pk=request.task_id).state == "retry_wait"
    pause_past_retry(3)
    assert run_exact(response_service, request)
    assert TaskRun.objects.get(pk=request.task_id).state == "succeeded"
    assert ExactExportResolution.objects.get(request=request).fact_set_id == facts.pk


def test_abandoned_export_is_taken_over(response_service, monkeypatch):
    """An export whose crashed run was fenced (abandoned, not yet recovered)
    holds no live lease, so report_facts adopts and finishes its build."""
    request = request_exact(response_service, user("admin@example.org"))
    facts = interrupt_build(response_service, request, monkeypatch)
    abandon(request)
    root = ordinary_current()
    with task_login(ServiceRole.WORKER, exact=True):
        assert execute(root)
    assert TaskRun.objects.get(pk=root).state == "succeeded"
    assert FactBuildReceipt.objects.get(task_id=root).fact_set_id == facts.pk
    facts.refresh_from_db()
    assert facts.state == "ready"
    assert TaskRun.objects.get(pk=request.task_id).state == "abandoned"


def test_export_resuming_from_retry_wait_does_not_take_the_build_back(
    response_service, monkeypatch
):
    """No ping-pong: once report_facts owns the generation under a live
    lease, the export that comes due again cannot claim, and the generation
    stays with report_facts (the export waits for it, then reuses it)."""
    from parishkit.stewardship.reports import materialization

    request = request_exact(response_service, user("admin@example.org"))
    facts = interrupt_build(response_service, request, monkeypatch)
    root = ordinary_current()
    park(request, 2)

    def crash(*args):
        """Stop report_facts after its claim step, leaving its lease live."""
        raise RuntimeError("synthetic report_facts interruption")

    with monkeypatch.context() as changed:
        changed.setattr(materialization, "calculate_participation", crash)
        with (
            task_login(ServiceRole.WORKER, exact=True),
            pytest.raises(RuntimeError, match="synthetic report_facts"),
        ):
            execute(root)
    facts.refresh_from_db()
    assert facts.state == "building" and owned(root)
    assert TaskRun.objects.get(pk=root).state == "running"
    pause_past_retry(2)
    with pytest.raises(PermissionError):
        run_exact(response_service, request)
    facts.refresh_from_db()
    assert facts.state == "building" and owned(root)
    assert TaskRun.objects.get(pk=request.task_id).state == "retry_wait"
    assert not ExactExportResolution.objects.exists()


def owner_task(task_type):
    """A real claimed task of ``task_type`` with a live 60-second lease."""
    status = enqueue(
        task_type=task_type,
        domain_request_id=uuid4(),
        actor_id=None,
        correlation_id=uuid4(),
        admit=permit,
    )
    worker = uuid4()
    status = change_run(
        run_id=status.run_id,
        expected_version=status.version,
        action="claim",
        actor_id=worker,
        correlation_id=uuid4(),
        lease_seconds=60,
        admit=permit,
    )
    return status, TaskClaim(status.run_id, status.fence, worker)


def hold(root, task_type, state):
    """``root``'s exact window building under another task in ``state``.

    The owner freezes the demand's requested inputs through the real
    begin_fact_set, as a report email's capture can for the same inputs,
    then is left running with a live lease (``live``), running with an
    expired one (``expired``), fenced (``abandoned``) or waiting out a
    retry (``retry_wait``). Returns the generation.
    """
    from .test_taskrun_postgresql import expire

    demand = CampaignFactRebuildDemand.objects.get(
        pk=TaskRun.objects.get(pk=root).domain_request_id
    )
    status, claim = owner_task(task_type)
    with work_transaction():
        record = begin_fact_set(requested_inputs(demand), claim, admit=permit)
    assert (record.state, record.task_id) == ("building", claim.run_id)
    if state in {"expired", "abandoned"}:
        with work_transaction():
            status = act(status, "heartbeat", lease_seconds=1)
        if state == "abandoned":
            with work_transaction():
                assert expire(status).state == "abandoned"
        else:
            pause_past_retry(1)
    elif state == "retry_wait":
        with work_transaction():
            act(status, "retryable_failure", retry_seconds=600)
    return record


@pytest.mark.parametrize(
    ("state", "taken"),
    [("live", False), ("expired", True), ("abandoned", True), ("retry_wait", True)],
)
def test_report_email_owner_is_taken_over_only_without_a_live_lease(
    response_service, monkeypatch, state, taken
):
    """A report email preparation (no claim priority over report_facts)
    keeps its generation while its run's lease is live, by the database's
    clock; running with an expired lease, abandoned or waiting out a retry,
    it loses it to report_facts, which finishes it."""
    root = ordinary_current()
    record = hold(root, "report_email_prepare", state)
    owner = record.task_id
    with task_login(ServiceRole.WORKER, exact=True):
        assert execute(root)
    run = TaskRun.objects.get(pk=root)
    record.refresh_from_db()
    if taken:
        assert run.state == "succeeded"
        assert FactBuildReceipt.objects.get(task_id=root).fact_set_id == record.pk
        assert record.state == "ready"
        assert TaskRun.objects.get(pk=record.task_id).root_id == root
    else:
        # The #3061 clean give-back: retry_wait, never a lost lease.
        assert (run.state, run.action) == ("retry_wait", "retryable_failure")
        assert (record.state, record.task_id) == ("building", owner)
        assert not FactBuildReceipt.objects.filter(task_id=root).exists()
    assert not TaskRunEvent.objects.filter(run_id=root, action="lease_expired").exists()


@pytest.mark.parametrize("state", ["expired", "abandoned", "retry_wait"])
def test_unknown_owner_type_is_never_taken_over(response_service, monkeypatch, state):
    """A generation building under a task that is not an exact consumer
    stays with it even without a live lease: claim_rebuild gives the claim
    back, and the database refuses a direct takeover write."""
    monkeypatch.setattr(fact_tasks, "_retry_delay", lambda attempt: 1)
    monkeypatch.setattr(fact_tasks, "CONTENTION_SECONDS", 0)
    root = ordinary_current()
    record = hold(root, "source_probe", state)
    owner = record.task_id
    with task_login(ServiceRole.WORKER, exact=True):
        assert execute(root)
    run = TaskRun.objects.get(pk=root)
    assert (run.state, run.action) == ("retry_wait", "retryable_failure")
    record.refresh_from_db()
    assert (record.state, record.task_id) == ("building", owner)
    pause_past_retry(1)
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            root,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={fact_tasks.TASK_TYPE: fact_tasks.fact_handler()},
        )
        with pytest.raises(IntegrityError, match="frozen root"), work_transaction():
            # Every parameter reaches the SQL binding, past the Python check.
            record.task_id = execution.claim.run_id
            record.task_fence = execution.claim.fence
            record.worker_id = execution.claim.worker_id
            record.version += 1
            record.save()
    record.refresh_from_db()
    assert record.task_id == owner


def test_migration_0230_self_check_refuses_the_0196_binding():
    """0230's DO block passes on the installed schema and refuses the
    binding as 0196 left it (terminal owners only). Each runs in a
    rolled-back transaction, after the file's own ACL capture."""
    import re
    from pathlib import Path

    from django.db import DatabaseError, transaction

    migrations = (
        Path(__file__).resolve().parents[3]
        / "src/parishkit/stewardship/schema/migrations"
    )
    text = (migrations / "0230_report_facts_takeover.sql").read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?, true\);", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    old = (migrations / "0196_report_email_population.sql").read_text(encoding="utf-8")
    start = old.index(
        "CREATE OR REPLACE FUNCTION public.stewardship_fact_runtime_binding_v1("
    )
    stale = old[start : old.index("END $$;", start) + len("END $$;")]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(acl)
        cursor.execute(check)
        cursor.execute(stale)
        with (
            pytest.raises(DatabaseError, match="Migration 0230"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)


def binding(name):
    """The fact runtime binding as frozen file ``name`` installs it."""
    from pathlib import Path

    text = (
        Path(__file__).resolve().parents[3]
        / "src/parishkit/stewardship/schema/migrations"
        / name
    ).read_text(encoding="utf-8")
    start = text.index(
        "CREATE OR REPLACE FUNCTION public.stewardship_fact_runtime_binding_v1("
    )
    return text[start : text.index("END $$;", start) + len("END $$;")]


def test_a_refused_takeover_gives_the_claim_back(response_service, caplog):
    """If the database refuses a takeover claim_rebuild decided on (new code
    running against 0196's binding, before migration 0230, or later drift),
    the claim step gives its claim back cleanly instead of sitting out its
    lease, and its WARNING names the refusal."""
    from parishkit.stewardship.observability import Event

    root = ordinary_current()
    record = hold(root, "report_email_prepare", "retry_wait")
    owner = record.task_id
    with connection.cursor() as cursor:
        cursor.execute(binding("0196_report_email_population.sql"))
    try:
        with task_login(ServiceRole.WORKER, exact=True):
            assert execute(root)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(binding("0230_report_facts_takeover.sql"))
    run = TaskRun.objects.get(pk=root)
    assert (run.state, run.action, run.attempt) == (
        "retry_wait",
        "retryable_failure",
        1,
    )
    assert run.lease_expires_at is None
    record.refresh_from_db()
    assert (record.state, record.task_id) == ("building", owner)
    assert not FactBuildReceipt.objects.filter(task_id=root).exists()
    (entry,) = [record for record in caplog.records if record.msg is Event.TASK_FAILED]
    assert entry.levelname == "WARNING"
    assert entry.extra["task_id"] == root
    assert entry.extra["error_class"] == (
        "parishkit.stewardship.reports.demand.TakeoverRefused"
    )


def due_now(root):
    """Make ``root``'s waiting run due now, as if its wait had passed."""
    from .auth_builders import unguarded

    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_task_run SET not_before=clock_timestamp() "
            "WHERE root_id=%s AND state IN ('retry_wait','queued')",
            [root],
        )


def test_report_email_returning_while_report_facts_owns_its_generation(
    family_mail,  # noqa: F811
    monkeypatch,
):
    """A real report email whose capture crashed mid-build waits out a
    retry; report_facts takes its generation over and is still building it
    when the email comes due again. The email's capture then waits (a
    retry that counts as an attempt) and leaves the generation with
    report_facts; once report_facts finishes, the email's next attempt
    reuses that same ready generation."""
    from parishkit.stewardship.accounts.reports_conversion import converted_values
    from parishkit.stewardship.reports import materialization
    from parishkit.stewardship.reports.report_email_models import (
        ReportEmailPreparation,
        ReportEmailSnapshot,
    )

    from .campaign_builders import campaign_clock
    from .report_builders import DAILY_INSTANT, add_report, allocated
    from .report_builders import execute as execute_report
    from .test_taskrun_postgresql import expire

    def crash(*args):
        """Stop the calculation after its claim step, leaving the lease live."""
        raise RuntimeError("synthetic calculation interruption")

    harness = family_mail
    with campaign_clock(DAILY_INSTANT):
        values = converted_values(
            {
                "campaign_id": str(harness.campaign.pk),
                "kind": "daily_digest",
                "time": "00:15:00",
                "weekday": None,
                "subject": "",
                "comparison": False,
            },
            None,
        )
        values["as_of"] = "send_time"
        identifier = add_report(harness.service.store, harness.campaign, **values)
        with monkeypatch.context() as changed:
            changed.setattr(materialization, "calculate_participation", crash)
            with pytest.raises(RuntimeError, match="synthetic calculation"):
                allocated(harness, identifier=identifier)
        email = ReportEmailPreparation.objects.get(definition_id=identifier)
        facts = CampaignDailyFactSet.objects.get(state="building")
        assert owned(email.task_id)
        with work_transaction():
            act(
                _status(TaskRun.objects.get(pk=email.task_id)),
                "retryable_failure",
                retry_seconds=600,
            )
        # The ordinary window asks for the same inputs (the report counts as
        # of its send time, so through the current campaign day).
        root = ordinary_current()
        with monkeypatch.context() as changed:
            changed.setattr(materialization, "calculate_participation", crash)
            with (
                task_login(ServiceRole.WORKER, exact=True),
                pytest.raises(RuntimeError, match="synthetic calculation"),
            ):
                execute(root)
        facts.refresh_from_db()
        assert facts.state == "building" and owned(root)

        # The email returns while report_facts holds the generation.
        due_now(email.task_id)
        execute_report(_status(TaskRun.objects.get(pk=email.task_id)))
        run = TaskRun.objects.get(pk=email.task_id)
        assert (run.state, run.action, run.attempt) == (
            "retry_wait",
            "retryable_failure",
            2,
        )
        facts.refresh_from_db()
        assert facts.state == "building" and owned(root)
        assert not ReportEmailSnapshot.objects.filter(preparation=email).exists()

        # report_facts's crashed run is fenced, recovered and finishes.
        with work_transaction():
            status = act(
                _status(TaskRun.objects.get(pk=root)), "heartbeat", lease_seconds=1
            )
        with work_transaction():
            assert expire(status).state == "abandoned"
        with task_login(ServiceRole.WORKER, exact=True):
            assert recover_hint(
                root,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={fact_tasks.TASK_TYPE: fact_tasks.fact_handler()},
            )
        due_now(root)
        with task_login(ServiceRole.WORKER, exact=True):
            assert execute(root)
        assert TaskRun.objects.get(pk=root).state == "succeeded"
        facts.refresh_from_db()
        assert facts.state == "ready" and owned(root)

        # The email's next attempt reuses that same generation.
        due_now(email.task_id)
        execute_report(_status(TaskRun.objects.get(pk=email.task_id)))
    snapshot = ReportEmailSnapshot.objects.get(preparation=email)
    assert snapshot.fact_set_id == facts.pk
    assert ReportEmailPreparation.objects.get(pk=email.pk).phase != "capture"
