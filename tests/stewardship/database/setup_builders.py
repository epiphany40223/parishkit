"""Stage, load and finish first setup's credentials and source in tests."""

from datetime import timedelta

from django.contrib.sessions.backends.db import SessionStore
from django.db import connection, transaction
from django.test import RequestFactory

from parishkit.stewardship.accounts.credential_handoff import PrivateHandoff
from parishkit.stewardship.accounts.cryptography import Key
from parishkit.stewardship.accounts.handoff_discovery import publish_handoff
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.sessions import database_now, issue_admin
from parishkit.stewardship.accounts.setup_credentials import (
    credential_status,
    stage_credential,
)
from parishkit.stewardship.accounts.setup_drafts import save_section
from parishkit.stewardship.accounts.setup_models import SetupAttempt
from parishkit.stewardship.accounts.setup_staging import begin_setup
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import Execution, Handler
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import TaskClaim
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.source.setup_admission import admit_setup_task
from parishkit.stewardship.source.setup_handoff import (
    EphemeralSetupRecipient,
    SetupCredentialScope,
)
from parishkit.stewardship.source.snapshot_models import SourceCurrent

from ..setup_samples import VALUES, account
from ..source_samples import provider_pages
from .legacy_setup_exchange import publish_recipient, receive_credential, relay_pending
from .legacy_setup_execution import complete_setup_load
from .legacy_setup_loading import load_setup_source
from .legacy_setup_source import bind_load
from .role_grants import target_login, web_login
from .setup_lookup_builders import answered_and_chosen
from .source_builders import fake_provider
from .task_logins import task_login


def key(target="slack", *, material=b"s" * 32):
    """Fixed fake private bytes; publication must derive a different public key."""
    return PrivateHandoff(target, Key("synthetic-handoff", "active", material))


def login(service, *, authenticated_at=None):
    """Issue durable authority after a synthetic verified Google boundary.

    ``authenticated_at`` models an older Google sign-in; it defaults to now.
    """
    # One transaction, as the sign-in's: the PortalUser insert guard admits
    # only a verification stamped inside the inserting transaction (#389).
    with transaction.atomic():
        user, _ = PortalUser.objects.get_or_create(
            google_subject="synthetic-setup-admin",
            defaults={"email": "admin@example.org", "verified_at": database_now()},
        )
    request = RequestFactory().post("/admin/setup")
    request.session = SessionStore()
    issue_admin(
        request,
        user.pk,
        store=service.store,
        authenticated_at=authenticated_at or database_now(),
    )
    return request


CANDIDATE = b"synthetic-wizard-key-not-a-live-credential"


def publish(target, *, material=b"s" * 32):
    """Fixture publishes real derived public bytes; no decrypting key enters web."""
    assert target in {"parishsoft", "google_workspace", "slack"}
    private = key(target, material=material)
    role = "pk_stewardship_credential_" + target
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", [role])
        assert cursor.fetchone() is None
        cursor.execute(f'CREATE ROLE "{role}" LOGIN NOINHERIT')
    try:
        with connection.cursor() as cursor:
            cursor.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
            cursor.execute(
                "GRANT SELECT,INSERT ON stewardship_public_credential_handoff "
                f'TO "{role}"'
            )
            # As database-grants does (runtime_functions: #1763's named
            # automation session check and #530's debug-off switch read).
            cursor.execute(
                "GRANT EXECUTE ON FUNCTION public."
                "stewardship_automation_request_live_v1(uuid, uuid, timestamptz), "
                f'public.stewardship_debug_logging_off_v1() TO "{role}"'
            )
            if target == "google_workspace":
                # The Test access re-check's backup destination read (#269).
                cursor.execute(
                    "GRANT EXECUTE ON FUNCTION public."
                    f'stewardship_backup_destination_v1() TO "{role}"'
                )
            cursor.execute(f'SET SESSION AUTHORIZATION "{role}"')
        publish_handoff(private)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')
    return private


def staged(
    service, target="parishsoft", *, age_minutes=0, choose=True, organization_id=1
):
    """Use real owner services and exact grants for the entire collecting path.

    ``age_minutes`` models a Google sign-in that long ago. A ParishSoft key's
    organization lookup is then answered and ``organization_id`` chosen
    (#1554), unless ``choose`` is false; the attempt and receipt returned are
    the latest.
    """
    private = publish(target)
    with web_login():
        request = login(
            service, authenticated_at=database_now() - timedelta(minutes=age_minutes)
        )
        attempt = begin_setup(request, service)
        for step in (
            ["mail", "testing"]
            if target == "google_workspace"
            else ["slack"]
            if target == "slack"
            else []
        ):
            values = (
                {"enabled": True, "channel_id": "C123"}
                if step == "slack"
                else VALUES[step]
            )
            attempt = save_section(
                request,
                service,
                attempt.attempt_id,
                step=step,
                values=values,
                expected_version=attempt.version,
            )
        attempt, receipt = stage_credential(
            request,
            service,
            attempt.attempt_id,
            target=target,
            candidate=account() if target == "google_workspace" else CANDIDATE,
            expected_version=attempt.version,
        )
    if target == "parishsoft" and choose:
        attempt = answered_and_chosen(
            request, service, attempt.attempt_id, private, organization_id
        )
        with web_login():
            (receipt,) = credential_status(request, service, attempt.attempt_id)
    return request, attempt, receipt, private


def prepared(service, *, with_request=False, organization_id=1):
    """Set up original-login public input and a real target-isolated key exchange.

    The key's chosen organization is ``organization_id`` (#1554).
    """
    SourceCurrent.objects.get_or_create(singleton=True)
    request, attempt, receipt, private = staged(
        service, organization_id=organization_id
    )
    with web_login():
        save_section(
            request,
            service,
            attempt.attempt_id,
            step="parish",
            values=VALUES["parish"],
            expected_version=attempt.version,
        )
    task, source = bind_load(attempt.attempt_id)
    claim = TaskClaim(task.run_id, source.task_fence, source.worker_id)
    recipient = EphemeralSetupRecipient(
        SetupCredentialScope(
            attempt.attempt_id, receipt.identifier, claim, source.fence
        )
    )
    with task_login(ServiceRole.WORKER, exact=True):
        exchange_id = publish_recipient(recipient.public)
    with target_login():
        assert relay_pending(private)
    handler = Handler(
        WorkQueue.SOURCE, admit_setup_task, lambda _: None, scope=work_transaction
    )
    values = (
        Execution(claim, handler, TaskRun.objects.get(pk=task.run_id).correlation_id),
        source,
        recipient,
        exchange_id,
    )
    return (values, request) if with_request else values


def run(execution, source, recipient, exchange_id, *, credential=None, complete=False):
    """Keep all real database connections and renewal on the exact worker identity."""
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        credential = credential or receive_credential(recipient)
        with maintain_execution(execution):
            with execution.maintain_source(source):
                snapshot = load_setup_source(
                    execution, source, exchange_id=exchange_id, credential=credential
                )
            if complete:
                complete_setup_load(execution, source)
            return snapshot


def pages(**options):
    """Match the staged synthetic organization, without a financial query window."""
    values = provider_pages(**options)
    values[0][0]["organizationID"] = 1
    values[1][0]["registeredOrganizationID"] = 1
    return values


def wait_for_source():
    """Respect the real catalog HTTP exclusion without rewriting clock or fences."""
    from threading import Event

    from parishkit.stewardship.jobs.ownership import database_now
    from parishkit.stewardship.source.models import SourceMutationLease

    # A catalog load's real HTTP deadline survives release. Never weaken that
    # exclusion by rewriting the database clock or bypassing admission in
    # tests. A setup checked with no load (#2201) has no deadline to wait for.
    with work_transaction():
        deadline = SourceMutationLease.objects.get().external_deadline
        remaining = (
            0 if deadline is None else (deadline - database_now()).total_seconds()
        )
    assert remaining < 60
    if remaining > 0:
        Event().wait(remaining + 0.05)


def completed(service, monkeypatch):
    """Exercise actual private handoff and loading rather than inventing a result."""
    values, request = prepared(service, with_request=True)
    fake_provider(monkeypatch, pages())
    run(*values, complete=True)
    return request, SetupAttempt.objects.get()
