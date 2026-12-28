"""The compiled final handler consumes real scheduler work, not a test callback."""

# ruff: noqa: F811 -- imported pytest fixtures.

from contextlib import ExitStack
from dataclasses import replace
from threading import Event
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.test import Client

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.installation_lock import INSTALLER_LOCK
from parishkit.stewardship.accounts.key_files import write_private
from parishkit.stewardship.accounts.setup_completion import setup_is_complete
from parishkit.stewardship.accounts.setup_models import SetupAttempt
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import claim_hint, execute_hint
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.source.models import SourceMutationLease
from parishkit.stewardship.source.setup_final_execution import finalization_handler
from parishkit.stewardship.source.setup_final_production import produce_finalization
from parishkit.stewardship.source.setup_final_tasks import TASK_TYPE
from parishkit.stewardship.source.snapshot_models import SourceCurrent, SourceSnapshot

from .clock_jumps import lease_ahead, lease_follows
from .credential_builders import keys
from .setup_builders import pages, wait_for_source
from .source_builders import fake_provider
from .task_logins import task_login, web_login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_configuration_service_postgresql import config_role  # noqa: F401
from .test_setup_cancellation_views_postgresql import client_for
from .test_setup_final_loading_postgresql import prepared
from .test_setup_views_postgresql import setup_http  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def test_incoherent_finalization_does_not_abort_scheduler_tick(
    setup_http, monkeypatch, tmp_path, config_role, caplog
):
    """An actual prepared receipt with unreadable YAML is ineligible, not fatal."""
    from parishkit.stewardship.accounts.authority import AuthorityStore
    from parishkit.stewardship.accounts.setup_install_models import (
        SetupPreparationReceipt,
    )
    from parishkit.stewardship.observability import Event, SafeJsonFormatter

    prepared(setup_http, monkeypatch, tmp_path)
    original = AuthorityStore.active

    def unavailable(store):
        """Fail only this installation's selection read, not unrelated metadata."""
        if store is setup_http.store:
            raise ConfigError("Synthetic incoherent selection.")
        return original(store)

    monkeypatch.setattr(AuthorityStore, "active", unavailable)
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        assert produce_finalization(setup_http.store, guard) == ()
        guard.check()
        assert not TaskRun.objects.filter(task_type=TASK_TYPE).exists()
    events = [record for record in caplog.records if record.msg == Event.TASK_FAILED]
    assert len(events) == 1
    assert (
        events[0].extra["correlation_id"]
        == SetupPreparationReceipt.objects.get().correlation_id
    )
    assert "Synthetic incoherent selection" not in SafeJsonFormatter().format(events[0])


@pytest.mark.parametrize(
    "failure", [None, "credential", "invalid_source", "installer_busy", "clock_back"]
)
def test_real_finalization_producer_and_compiled_worker(
    setup_http, monkeypatch, tmp_path, config_role, failure, settings
):
    """Observe success/retry/failure through real restricted Task/source owners."""
    setup_service = setup_http
    request, _, _ = prepared(setup_service, monkeypatch, tmp_path)
    browser = client_for(request)
    ring = keys()
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        produced = produce_finalization(setup_service.store, guard)
        assert len(produced) == 1
        assert produce_finalization(setup_service.store, guard) == produced
    with web_login():
        progress = browser.get("/admin/setup/finishing")
        assert progress.status_code == 200, progress.content
        assert progress.context["prepared"]
        assert progress.context["source"]["id"] == produced[0]
        assert b"synthetic-private" not in progress.content
    path = tmp_path / "parishsoft" / "credential"
    if failure == "credential":
        write_private(path, b"different-synthetic-key")
    responses = pages(
        member_change={"birthdate": "invalid-synthetic-date"}
        if failure == "invalid_source"
        else None
    )
    fake_provider(monkeypatch, responses)
    wait_for_source()
    if failure == "clock_back":
        lease_ahead(60)
    handler = finalization_handler(
        setup_service.store,
        credential_path=path,
        general=ring.general,
        mac=ring.mac,
        public=ring.public,
    )
    drainage = []
    if failure == "installer_busy":
        from parishkit.stewardship.source import setup_final_execution as owner

        release = owner.release_source

        def observe_release(claim):
            """Capture the real reserved deadline before the unmodified release."""
            drainage.append(SourceMutationLease.objects.get().external_deadline)
            return release(claim)

        monkeypatch.setattr(owner, "release_source", observe_release)
    with ExitStack() as cleanup:
        if failure == "installer_busy":
            # An independent installer session really owns the advisory lock;
            # do not mock the finalizer or its PostgreSQL serialization guard.
            installer = connection.copy(alias="synthetic_setup_installer")
            cleanup.callback(installer.close)
            with installer.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s, %s)", INSTALLER_LOCK)
        cleanup.enter_context(
            task_login(ServiceRole.WORKER, exact=True, reconnect=True)
        )
        execution = claim_hint(
            produced[0],
            queue=WorkQueue.SOURCE,
            worker_id=uuid4(),
            handlers={TASK_TYPE: handler},
        )
        assert execution is not None
        with maintain_execution(execution):
            handler.execute(execution)
        assert execution.control.finished.is_set()
    assert (
        TaskRun.objects.get(pk=produced[0]).state
        == {
            None: "succeeded",
            "credential": "retry_wait",
            "invalid_source": "failed",
            "installer_busy": "retry_wait",
            "clock_back": "retry_wait",
        }[failure]
    )
    assert setup_is_complete() is (failure is None)
    assert (SourceCurrent.objects.get().snapshot_id is not None) is (failure is None)
    assert SetupAttempt.objects.get().state == (
        "completed" if failure is None else "frozen"
    )
    if failure == "clock_back":
        # Claimed, though the deadline read an hour ahead (#4106); the next try
        # waits only for what is left.
        assert lease_follows()
    if failure == "invalid_source":
        rejected = AuditEvent.objects.filter(event_type="source_rejected").last()
        assert rejected is not None
        assert rejected.correlation_id == execution.correlation_id
    if failure == "installer_busy":
        lease = SourceMutationLease.objects.get(singleton=True)
        assert lease.owner_id is None
        assert lease.external_deadline is not None
        assert drainage == [lease.external_deadline]
        assert (
            SourceSnapshot.objects.filter(task_id=produced[0]).get().state == "rejected"
        )
        assert not SourceSnapshot.objects.filter(
            task_id=produced[0], state="ready"
        ).exists()
        # Release happened immediately, but the real HTTP safety window remains.
        # Once it drains, the same root must finish through normal worker intake.
        wait_for_source()
        # Task backoff and HTTP drainage have independent start instants. Slow
        # staging must not make this test depend on their accidental ordering.
        with transaction.atomic():
            remaining = (
                TaskRun.objects.get(pk=produced[0]).not_before - database_now()
            ).total_seconds()
        assert remaining < 31
        if remaining > 0:
            Event().wait(remaining + 0.05)
        fake_provider(monkeypatch, pages())
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            assert execute_hint(
                produced[0],
                queue=WorkQueue.SOURCE,
                worker_id=uuid4(),
                handlers={TASK_TYPE: handler},
            )
        completed = TaskRun.objects.get(pk=produced[0])
        assert (completed.state, completed.attempt) == ("succeeded", 2)
        assert setup_is_complete()
        assert (
            SourceSnapshot.objects.filter(task_id=produced[0], state="promoted").count()
            == 1
        )
    if failure is None:
        settings.STEWARDSHIP_AUTH_RUNTIME = replace(
            setup_http, setup_complete=setup_is_complete
        )
        with web_login():
            response = browser.get("/admin/setup/finishing")
            assert response.status_code == 302, response.content
            assert response["Location"] == "/admin/"
            assert response["Cache-Control"] == "no-store"
            assert Client().get("/admin/setup/finishing").status_code == 403
            # The open page's poll learns of completion in place (#1354): the
            # settled region shows Continue and drops Cancel setup, and only a
            # current Administrator may read it.
            region = browser.get("/admin/setup/finishing?format=status")
            assert region.status_code == 200, region.content
            assert b'data-finishing-state="completed"' in region.content
            assert b"data-live-pending" not in region.content
            assert b'href="/admin/"' in region.content
            assert b"Cancel initial setup" not in region.content
            assert (
                Client().get("/admin/setup/finishing?format=status").status_code == 403
            )
        cleanup_completed_setup()


def cleanup_completed_setup():
    """Dispose the catalog through real roles, preserving current/shared payloads."""
    from parishkit.stewardship.source.setup_cleanup import (
        cleanup_handler,
        produce_setup_cleanup,
    )
    from parishkit.stewardship.source.snapshots import snapshot_manifest

    current = SourceCurrent.objects.get().snapshot_id
    before = snapshot_manifest(current)
    # Setup has no catalog load since #2201: the promoted final load is the
    # only snapshot, and cleanup leaves it as it is.
    assert not SourceSnapshot.objects.exclude(pk=current).exists()
    wait_for_source()
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        identifiers = produce_setup_cleanup(guard)
        assert len(identifiers) == 1
        assert produce_setup_cleanup(guard) == ()
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert execute_hint(
            identifiers[0],
            queue=WorkQueue.SOURCE,
            worker_id=uuid4(),
            handlers={"setup_source_cleanup": cleanup_handler()},
        )
    assert TaskRun.objects.get(pk=identifiers[0]).state == "succeeded"
    assert SourceCurrent.objects.get().snapshot_id == current
    assert snapshot_manifest(current) == before
    assert SourceSnapshot.objects.get().pk == current
    assert setup_is_complete()
