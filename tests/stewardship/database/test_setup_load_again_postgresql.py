"""Finishing setup's Load again for a failed final load (#2506), on PostgreSQL.

The final load really fails (the fake ParishSoft returns an invalid record),
Load again posts through the real page, session, CSRF and web grants, and
the worker runs the retry through the compiled handler. SQL's own guard
(frozen file 0205) is exercised directly too: web creates a final load only
as Load again's retry.
"""

# Shared fixtures are deliberately injected by pytest under their imported names.
# ruff: noqa: F811

import json
import re
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.setup_cancellation import cancel_finalizing_setup
from parishkit.stewardship.accounts.setup_completion import setup_is_complete
from parishkit.stewardship.accounts.setup_install_models import SetupPreparationReceipt
from parishkit.stewardship.accounts.setup_models import SetupAttempt
from parishkit.stewardship.audit.models import AuditEvent, OperationalLog
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import claim_hint, execute_hint
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.jobs.storage import TaskRetryConflict, enqueue, retry_failed
from parishkit.stewardship.source.models import SourceMutationLease
from parishkit.stewardship.source.setup_cleanup import (
    cleanup_handler,
    produce_setup_cleanup,
)
from parishkit.stewardship.source.setup_final_execution import finalization_handler
from parishkit.stewardship.source.setup_final_production import produce_finalization
from parishkit.stewardship.source.setup_final_tasks import TASK_TYPE
from parishkit.stewardship.source.snapshot_models import SourceCurrent, SourceSnapshot
from parishkit.stewardship.source.version_models import ENTITY_MODELS

from .credential_builders import keys
from .test_background_grants_postgresql import task_login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_configuration_service_postgresql import (
    as_config_installer,
    config_role,  # noqa: F401
)
from .test_runtime_auth_grants_postgresql import web_login
from .test_setup_cancellation_views_postgresql import client_for
from .test_setup_final_loading_postgresql import prepared, wait_for_source
from .test_setup_loading_postgresql import pages
from .test_setup_views_postgresql import post, setup_http  # noqa: F401
from .test_source_refreshing_postgresql import fake_provider

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = "/admin/setup/finishing"
SCHEMA = Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema"
FROZEN = SCHEMA / "migrations/0205_setup_final_load_again.sql"
PREDICATE = "SELECT public.stewardship_setup_final_retry_v1(%s, %s, %s, %s)"


def run(service, run_id, monkeypatch, tmp_path, *, valid):
    """Run one final load through the compiled handler; return its state.

    ``valid`` False serves a Member with an unreadable birth date, which the
    load rejects for good, as in test_setup_final_execution_postgresql.
    """
    fake_provider(
        monkeypatch,
        pages(member_change=None if valid else {"birthdate": "invalid-synthetic-date"}),
    )
    wait_for_source()
    ring = keys()
    handler = finalization_handler(
        service.store,
        credential_path=tmp_path / "parishsoft" / "credential",
        general=ring.general,
        mac=ring.mac,
        public=ring.public,
    )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        execution = claim_hint(
            run_id,
            queue=WorkQueue.SOURCE,
            worker_id=uuid4(),
            handlers={TASK_TYPE: handler},
        )
        assert execution is not None
        with maintain_execution(execution):
            handler.execute(execution)
    return TaskRun.objects.get(pk=run_id).state


def failed_final_load(service, monkeypatch, tmp_path):
    """Prepare setup, let the scheduler queue its final load, and fail it.

    Returns the original sign-in's request, its browser, the attempt and
    the failed run's id.
    """
    request, attempt, _ = prepared(service, monkeypatch, tmp_path)
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        (root,) = produce_finalization(service.store, guard)
    assert run(service, root, monkeypatch, tmp_path, valid=False) == "failed"
    return request, client_for(request), attempt, root


def offered_key(content, task_id):
    """The request key the page's Load again form carries for ``task_id``."""
    text = content.decode()
    assert f'name="task" value="{task_id}"' in text
    return UUID(re.search(r'name="request_key" value="([0-9a-f-]{36})"', text)[1])


def load_again(browser, attempt, task_id, key, **extra):
    """Post Load again as the page's form does, with the browser's CSRF token."""
    return post(
        browser,
        PAGE,
        {
            "attempt": str(attempt.attempt_id),
            "action": "load_again",
            "task": str(task_id),
            "request_key": str(key),
        }
        | extra,
    )


def code(response):
    """The stable error code of a JSON refusal."""
    return json.loads(response.content)["errors"][0]["code"]


def test_load_again_runs_the_failed_final_load_again_and_setup_completes(
    setup_http, monkeypatch, tmp_path, config_role
):
    """A failed final load offers Load again; its retry joins the load's own
    chain, one per request key, and setup completes from it through the
    existing completion marker."""
    _, browser, attempt, root = failed_final_load(setup_http, monkeypatch, tmp_path)
    owner = SetupAttempt.objects.get().owner_id
    with web_login():
        page = browser.get(PAGE)
        assert page.status_code == 200, page.content
        assert page.context["source"]["load_again"] == "ready"
        assert b'data-finishing-state="failed"' in page.content
        assert b"data-live-pending" not in page.content
        assert b"Load again to run the final parish data load once more." in (
            page.content
        )
        key = offered_key(page.content, root)
        # The polled region carries the form with an empty CSRF token, for
        # live-status-v1.js to fill from the page's own.
        region = browser.get(PAGE + "?format=status")
        assert b'name="action" value="load_again"' in region.content
        assert b'name="csrfmiddlewaretoken" value=""' in region.content
        # The form's fields are closed, and each must be a UUID.
        assert load_again(browser, attempt, root, key, extra="1").status_code == 400
        assert load_again(browser, attempt, root, "not-a-key").status_code == 400
        answer = load_again(browser, attempt, root, key)
        assert answer.status_code == 302, answer.content
        assert answer["Location"] == PAGE
        # The same key again returns the retry it queued.
        assert load_again(browser, attempt, root, key).status_code == 302
        retry = TaskRun.objects.get(parent_id=root)
        assert TaskRun.objects.filter(root_id=root).count() == 2
        # A fresh key for the run that is no longer the newest, or for the
        # retry that has not failed, is out of date.
        for task_id in (root, retry.pk):
            stale = load_again(browser, attempt, task_id, uuid4())
            assert stale.status_code == 409, stale.content
            assert code(stale) == "stale_version"
        assert TaskRun.objects.filter(root_id=root).count() == 2
        # The page runs again, keeping the reserved line and box in place.
        page = browser.get(PAGE)
        assert page.status_code == 200, page.content
        assert b"data-finishing-retried" in page.content
        assert b"data-load-again-notice" in page.content
        assert b"data-live-pending" in page.content
        assert b'name="action" value="load_again"' not in page.content
        assert b"data-in-place-focus" in page.content
    assert (retry.retry_sequence, retry.retry_command_id) == (1, key)
    assert retry.initiated_by_id == retry.actor_id == owner
    assert retry.idempotency_key == f"retry:{root}:1"
    event = AuditEvent.objects.get(event_type="task_explicit_retry")
    assert event.actor_id == owner
    # No request key is recorded or logged.
    for record in (*AuditEvent.objects.all(), *OperationalLog.objects.all()):
        assert str(key) not in json.dumps(
            {
                field.name: str(getattr(record, field.attname))
                for field in record._meta.fields
            }
        )
    assert run(setup_http, retry.pk, monkeypatch, tmp_path, valid=True) == "succeeded"
    assert TaskRun.objects.get(pk=root).state == "failed"
    assert setup_is_complete()
    assert SetupAttempt.objects.get().state == "completed"
    current = SourceCurrent.objects.get().snapshot_id
    assert SourceSnapshot.objects.get(pk=current).task_id == retry.pk
    # Setup source cleanup disposes of the failed run's staging and keeps
    # the promoted load.
    wait_for_source()
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        (cleanup,) = produce_setup_cleanup(guard)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            cleanup,
            queue=WorkQueue.SOURCE,
            worker_id=uuid4(),
            handlers={"setup_source_cleanup": cleanup_handler()},
        )
    assert TaskRun.objects.get(pk=cleanup).state == "succeeded"
    assert SourceCurrent.objects.get().snapshot_id == current
    assert set(
        SourceSnapshot.objects.exclude(pk=current).values_list("state", flat=True)
    ) <= {"rejected"}


def test_cancel_after_a_failed_load_again_disposes_of_every_run(
    setup_http, monkeypatch, tmp_path, config_role
):
    """A Load again that fails too offers Load again once more; Cancel setup
    then still disposes of every run's staging, and Load again is refused."""
    request, browser, attempt, root = failed_final_load(
        setup_http, monkeypatch, tmp_path
    )
    owner = SetupAttempt.objects.get().owner_id
    with web_login():
        key = offered_key(browser.get(PAGE).content, root)
        assert load_again(browser, attempt, root, key).status_code == 302
    retry = TaskRun.objects.get(parent_id=root)
    assert run(setup_http, retry.pk, monkeypatch, tmp_path, valid=False) == "failed"
    with web_login():
        page = browser.get(PAGE)
        assert page.context["source"]["load_again"] == "ready"
        # The first key is bound to the first retry: for another run it is
        # out of date.
        reused = load_again(browser, attempt, retry.pk, key)
        assert reused.status_code == 409, reused.content
        cancel_finalizing_setup(request, setup_http, attempt.attempt_id)
        refused = load_again(browser, attempt, retry.pk, uuid4())
        assert refused.status_code == 403, refused.content
        with connection.cursor() as cursor:
            cursor.execute(PREDICATE, [root, retry.pk, 2, owner])
            assert cursor.fetchone() == (False,)
    assert TaskRun.objects.filter(root_id=root).count() == 2
    receipt = SetupPreparationReceipt.objects.select_related("readiness__intent").get()
    with as_config_installer():
        result = install_request(
            setup_http.store,
            request_id=receipt.readiness.intent.request_id,
            correlation_id=uuid4(),
        )
        assert result.state == "failed"
    with work_transaction():
        deadline = SourceMutationLease.objects.get().external_deadline
        remaining = (
            0 if deadline is None else (deadline - database_now()).total_seconds()
        )
    assert remaining < 90
    if remaining > 0:
        Event().wait(remaining + 0.05)
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        (cleanup,) = produce_setup_cleanup(guard)
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            cleanup,
            queue=WorkQueue.SOURCE,
            worker_id=uuid4(),
            handlers={"setup_source_cleanup": cleanup_handler()},
        )
    assert TaskRun.objects.get(pk=cleanup).state == "succeeded"
    # Both runs staged a load; cleanup left only their empty rejected receipts.
    assert set(
        SourceSnapshot.objects.filter(task_id__in=(root, retry.pk)).values_list(
            "task_id", "state"
        )
    ) == {(root, "rejected"), (retry.pk, "rejected")}
    for payload, membership in ENTITY_MODELS.values():
        assert not payload.objects.exists() and not membership.objects.exists()
    assert SetupAttempt.objects.get().state == "expired"
    assert SourceCurrent.objects.get().snapshot_id is None
    assert not setup_http.configured()


def refused(create):
    """``create`` (as web) is refused by the task login guard's new check."""
    with (
        pytest.raises(DatabaseError, match="cannot create this final setup load"),
        transaction.atomic(),
    ):
        create()


def admits(root, parent, sequence, initiator):
    """Whether the frozen predicate admits this retry row, as the caller."""
    with connection.cursor() as cursor:
        cursor.execute(PREDICATE, [root, parent, sequence, initiator])
        return cursor.fetchone()[0]


def waived_retry(run_id, actor):
    """Retry ``run_id`` for ``actor`` with every Python admission check
    waived, so only SQL decides."""
    return retry_failed(
        run_id=run_id,
        command_id=uuid4(),
        actor_id=actor,
        correlation_id=uuid4(),
        admit=lambda *_: True,
    )


def raw_retry(root, parent, sequence):
    """A raw retry row as web, past retry_failed's own latest-run check.

    ``root`` is the chain's root run; the row names its owner and its
    preparation, as Load again's retry would.
    """
    TaskRun(
        root_id=root.pk,
        parent_id=parent,
        retry_sequence=sequence,
        retry_command_id=uuid4(),
        task_type=TASK_TYPE,
        domain_request_id=root.domain_request_id,
        initiated_by_id=root.initiated_by_id,
        actor_id=root.initiated_by_id,
        correlation_id=uuid4(),
        action="explicit_retry",
        idempotency_key=f"retry:{root.pk}:{sequence}",
    ).save(force_insert=True)


def test_sql_lets_web_create_a_final_load_only_as_load_again(
    setup_http, monkeypatch, tmp_path, config_role
):
    """Bypassing every Python check, SQL still admits from web only the
    owner's retry of the newest failed run of the unchanged setup's chain,
    in sequence and one at a time. The limit has its own test below."""
    _, _, attempt, root = failed_final_load(setup_http, monkeypatch, tmp_path)
    owner = SetupAttempt.objects.get().owner_id
    failed = TaskRun.objects.get(pk=root)

    with web_login(), work_transaction():
        for parent, sequence, initiator, admitted in (
            (root, 1, owner, True),
            # Out of sequence, another run, another owner.
            (root, 2, owner, False),
            (uuid4(), 1, owner, False),
            (root, 1, uuid4(), False),
        ):
            assert admits(root, parent, sequence, initiator) is admitted
        # No root of web's own, and no retry for anyone but the owner.
        refused(
            lambda: enqueue(
                task_type=TASK_TYPE,
                domain_request_id=failed.domain_request_id,
                actor_id=owner,
                correlation_id=uuid4(),
                idempotency_key=uuid4(),
                admit=lambda *_: True,
            )
        )
        refused(lambda: waived_retry(root, uuid4()))
        queued = waived_retry(root, owner)
        assert (queued.retry_sequence, queued.state) == (1, "queued")
        # One at a time: neither a second retry of the failed run nor a
        # retry of the queued one.
        with pytest.raises(TaskRetryConflict), transaction.atomic():
            waived_retry(root, owner)
        refused(lambda: raw_retry(failed, root, 1))
        refused(lambda: raw_retry(failed, queued.run_id, 2))
    assert TaskRun.objects.filter(root_id=root).count() == 2


def raised_limit():
    """The frozen predicate's CREATE statement with its limit raised to 4."""
    text = FROZEN.read_text(encoding="utf-8")
    start = text.index("CREATE FUNCTION public.stewardship_setup_final_retry_v1(")
    statement = text[start : text.index("$_$;", start) + len("$_$;")]
    assert statement.count("$3 BETWEEN 1 AND 3 ") == 1
    return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION").replace(
        "$3 BETWEEN 1 AND 3 ", "$3 BETWEEN 1 AND 4 "
    )


def test_sql_admits_three_load_agains_and_refuses_a_fourth(
    setup_http, monkeypatch, tmp_path, config_role
):
    """Three Load agains that each fail leave retry 3 as the chain's newest
    failed run. The retry after it is in sequence, and SQL's limit alone
    refuses it: with the limit raised, the same retry is admitted."""
    _, _, _, root = failed_final_load(setup_http, monkeypatch, tmp_path)
    owner = SetupAttempt.objects.get().owner_id
    parent = root
    for sequence in (1, 2, 3):
        with web_login(), work_transaction():
            assert admits(root, parent, sequence, owner) is True
            parent = waived_retry(parent, owner).run_id
        assert run(setup_http, parent, monkeypatch, tmp_path, valid=False) == "failed"
    newest = TaskRun.objects.get(pk=parent)
    assert (newest.retry_sequence, newest.state) == (3, "failed")
    with web_login(), work_transaction():
        assert admits(root, parent, 4, owner) is False
        refused(lambda: waived_retry(parent, owner))
        refused(lambda: raw_retry(TaskRun.objects.get(pk=root), parent, 4))
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(raised_limit())
        assert admits(root, parent, 4, owner) is True
        transaction.set_rollback(True)
    assert admits(root, parent, 4, owner) is False
    assert TaskRun.objects.filter(root_id=root).count() == 4


# The rows the predicate reads for a final load's root, by name.
BOUND = """
    SELECT prepared.id AS prepared, prepared.configuration_id AS configuration,
        intent.id AS intent, intent.request_id AS request, bound.id AS bound,
        bound.request_id AS installed
    FROM public.stewardship_task_run root
    JOIN public.stewardship_setup_prepared prepared
        ON prepared.id=root.domain_request_id
    JOIN public.stewardship_setup_readiness_binding ready
        ON ready.id=prepared.readiness_id
    JOIN public.stewardship_setup_config_intent intent ON intent.id=ready.intent_id
    JOIN public.stewardship_setup_credential_install bound
        ON bound.readiness_id=ready.id AND bound.target='parishsoft'
    WHERE root.id=%(root)s
"""
# One break of each of the predicate's conditions, as the schema owner with
# triggers off (each row is otherwise immutable or guarded), one row each.
BREAKS = {
    # The ParishSoft credential is no longer installed as prepared.
    "credential_state": "UPDATE public.stewardship_secret_request"
    " SET state='installing' WHERE id=%(installed)s",
    "fingerprint": "UPDATE public.stewardship_setup_credential_install"
    " SET fingerprint=translate(fingerprint, '0123456789abcdef',"
    " '123456789abcdef0') WHERE id=%(bound)s",
    "expired": "UPDATE public.stewardship_secret_request"
    " SET expires_at=created_at+interval '1 microsecond' WHERE id=%(installed)s",
    # The config request's candidate is another configuration.
    "candidate": "UPDATE public.stewardship_config_request"
    " SET candidate_version_id=gen_random_uuid() WHERE id=%(request)s",
    # The root is not the preparation's own scheduler root.
    "root_key": "UPDATE public.stewardship_task_run"
    " SET idempotency_key=gen_random_uuid()::text WHERE id=%(root)s",
    "aborted": "INSERT INTO public.stewardship_setup_config_abort"
    " (id, correlation_id, intent_id, reason)"
    " VALUES (gen_random_uuid(), gen_random_uuid(), %(intent)s, 'cancelled')",
    "activated": "INSERT INTO public.stewardship_config_activation"
    " (id, correlation_id, sequence, configuration_id, predecessor_id, request_id)"
    " SELECT gen_random_uuid(), gen_random_uuid(), sequence+1, %(configuration)s,"
    " id, %(request)s FROM public.stewardship_config_activation"
    " ORDER BY sequence DESC LIMIT 1",
    # The parent is a failed final load of another preparation's chain.
    "other_chain": "INSERT INTO public.stewardship_task_run"
    " (id, root_id, correlation_id, version, task_type, idempotency_key,"
    " retry_sequence, domain_request_id, initiated_by_id, actor_id, state,"
    " action, attempt, fence) VALUES (%(other)s, %(other)s, gen_random_uuid(),"
    " 1, 'setup_finalize', %(other)s::text, 0, gen_random_uuid(), %(owner)s,"
    " %(owner)s, 'failed', 'permanent_failure', 1, 1)",
}


@pytest.mark.parametrize("broken", sorted(BREAKS))
def test_each_predicate_condition_refuses_on_its_own(
    broken, setup_http, monkeypatch, tmp_path, config_role
):
    """The predicate admits the owner's first retry of the failed root, and
    breaking any one of its conditions (rolled back) refuses it."""
    _, _, _, root = failed_final_load(setup_http, monkeypatch, tmp_path)
    owner = SetupAttempt.objects.get().owner_id
    with connection.cursor() as cursor:
        cursor.execute(BOUND, {"root": root})
        names = [column.name for column in cursor.description]
        ids = dict(zip(names, cursor.fetchone(), strict=True))
    ids |= {"root": root, "owner": owner, "other": uuid4()}
    parent = ids["other"] if broken == "other_chain" else root
    with transaction.atomic(), connection.cursor() as cursor:
        assert admits(root, root, 1, owner) is True
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(BREAKS[broken], ids)
        assert cursor.rowcount == 1
        cursor.execute("SET LOCAL session_replication_role = origin")
        assert admits(root, parent, 1, owner) is False
        transaction.set_rollback(True)
    assert admits(root, root, 1, owner) is True


# Where each function 0205 replaces had its earlier body; the predicate is
# new, so its earlier state is its absence.
EARLIER = {
    "stewardship_task_type_creators_v1": "migrations/0173_report_email_test.sql",
    "stewardship_task_login_guard_v1": "migrations/0041_task_type_creators.sql",
}


def earlier_definition(name):
    """The function's body before 0205, as one CREATE OR REPLACE statement."""
    text = (SCHEMA / EARLIER[name]).read_text(encoding="utf-8")
    start = re.search(
        rf"^CREATE OR REPLACE FUNCTION public\.{name}\(", text, re.M
    ).start()
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


def test_do_block_refuses_each_earlier_definition():
    """The file's closing check passes as installed and raises once either
    replaced function has its earlier body back or the predicate is
    missing."""
    text = FROZEN.read_text(encoding="utf-8")
    check = text[text.index("DO $check$") :]
    assert set(EARLIER) == set(
        re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", text, re.M)
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(check)
        transaction.set_rollback(True)
    earlier = [earlier_definition(name) for name in EARLIER]
    earlier.append(
        "DROP FUNCTION public.stewardship_setup_final_retry_v1(uuid,uuid,bigint,uuid)"
    )
    for statement in earlier:
        with (
            pytest.raises(DatabaseError, match="0205"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement)
            cursor.execute(check)
