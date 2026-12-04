"""Testing uses each Family's real code and link (#205, frozen migration 0215).

The upgrade itself: what 0215 refuses, its closing check against every
definition it replaces, and how dispatch settles the Testing mail the old
release left. Also the hold while a Testing draft has no Family links yet.
The sign-ins, mail guards and cleanup are tested with their own owners.
"""

import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import system_health
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.family_schedule_planning import plan_family
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.schedule_production import (
    FamilyScheduleProducer,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import delivery_resolution, family_mail_bulk
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.jobs.storage import _status

from .auth_builders import unguarded
from .campaign_builders import campaign_clock
from .credential_builders import without_draft_links
from .test_address_retry_postgresql import wait_until_due
from .test_background_grants_postgresql import task_login
from .test_cleanup_tasks_postgresql import queued
from .test_delivery_resolution_postgresql import failed_delivery, resolve
from .test_family_mail_dispatch_postgresql import claim, prepare
from .test_family_mail_preparation_postgresql import (  # noqa: F401
    allocate,
    family_mail,
)
from .test_family_mail_test_postgresql import (  # noqa: F401
    family_test,
    prepare_tests,
    request_tickets,
)
from .test_policy_postgresql import user
from .test_taskrun_postgresql import act

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).parents[3]
    / "src/parishkit/stewardship/schema/migrations/0215_testing_credentials.sql"
)
# What 0215 drops and replaces, as it was before it (a frozen copy).
BEFORE = Path(__file__).with_name("pre_testing_credentials_definitions.sql")


def legacy(message):
    """Make ``message`` one the old release sealed with rehearsal credentials.

    Only a superuser could: no path writes that namespace any more.
    """
    with unguarded():
        OutboxMessage.objects.filter(pk=message.pk).update(
            credential_namespace="rehearsal",
            token_generation_id=None,
            credential_epoch_id=None,
        )
    message.refresh_from_db()
    return message


def begin(harness, message):
    """Claim ``message`` as mail dispatch and begin its submission, if it may."""
    execution = claim(message)
    return execution, begin_submission(
        message.pk,
        execution.claim,
        private=harness.rings.private,
        public_origin="http://localhost:8000",
    )


def sent(harness, message, outcome):
    """One real attempt with ``outcome``; None leaves it ``submitting``."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution, begun = begin(harness, message)
        assert begun is not None
        if outcome is not None:
            finish_submission(
                message.pk, execution.claim, FamilyDeliveryResult(outcome, 1)
            )
    message.refresh_from_db()
    return message


def due():
    """The campaign clock at the initial invitation's due time."""
    return campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at)


# ------------------------------------------------------------- the frozen file


def closing_check():
    """0215's closing DO block."""
    text = FROZEN.read_text(encoding="utf-8")
    return text[text.index("DO $check$") :]


def earlier_definitions():
    """Each section of the frozen copy that holds a replaced definition."""
    parts = re.split(r"(?m)^-- (?=function |tables|checks)", BEFORE.read_text("utf-8"))
    replaced = set(
        re.findall(
            r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(",
            FROZEN.read_text(encoding="utf-8"),
            re.M,
        )
    )
    found = {}
    for part in parts[1:]:
        title, _, body = part.partition("\n")
        name = title.removeprefix("function ")
        if name in replaced or title == "checks":
            found[name] = body
    assert set(found) == replaced | {"checks"} and len(found) == 14
    return found


def definers():
    """The signature of each function 0215 keeps SECURITY DEFINER."""
    text = FROZEN.read_text(encoding="utf-8")
    return re.findall(r"^ALTER FUNCTION (.*) SECURITY DEFINER;$", text, re.M)


def test_0215_installs_over_the_old_definitions_and_refuses_each_one_left():
    """The whole file runs over what 0212 left, dropping the retired tables;
    its closing check then refuses each earlier body or check, a definer that
    lost its rights, a table or trigger function left behind, a function that
    still names a dropped table (a LANGUAGE sql body too) and a changed
    grant, each in a transaction that rolls back."""
    check = closing_check()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(BEFORE.read_text(encoding="utf-8"))
        with (
            pytest.raises(DatabaseError, match="Migration 0215"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        cursor.execute(FROZEN.read_text(encoding="utf-8"))
        cursor.execute(check)
        undo = [
            *earlier_definitions().values(),
            *(f"ALTER FUNCTION {name} SECURITY INVOKER" for name in definers()),
            "CREATE TABLE public.stewardship_rehearsal_credential (id uuid)",
            "CREATE FUNCTION public.stewardship_rehearsal_delete_v1() "
            "RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$",
            "CREATE FUNCTION public.zz_probe_v1() RETURNS bigint LANGUAGE sql "
            "AS $$SELECT count(*) FROM stewardship_rehearsal_credential$$",
            "CREATE FUNCTION public.zz_probe_v1() RETURNS bigint LANGUAGE plpgsql "
            "AS $$BEGIN RETURN (SELECT count(*) FROM "
            "public.stewardship_rehearsal_code_mac); END$$",
            "GRANT EXECUTE ON FUNCTION public.stewardship_family_login_v1"
            "(character varying, uuid, uuid, jsonb, text) TO PUBLIC",
            "ALTER FUNCTION public.stewardship_family_login_v1"
            "(character varying, uuid, uuid, jsonb, text) "
            "SET search_path TO public, pg_catalog",
        ]
        assert len(undo) == 14 + 4 + 6
        for statement in undo:
            with (
                pytest.raises(DatabaseError, match="Migration 0215"),
                transaction.atomic(),
            ):
                cursor.execute(statement)
                cursor.execute(check)
        # A name that only contains a dropped table's is no reference to it.
        cursor.execute(
            "CREATE FUNCTION public.zz_probe_v1() RETURNS text LANGUAGE sql "
            "AS $$SELECT 'stewardship_rehearsal_credential_other'$$"
        )
        cursor.execute(check)
        transaction.set_rollback(True)


def refuse():
    """Run 0215's opening DO block alone."""
    text = FROZEN.read_text(encoding="utf-8")
    block = re.search(r"^DO \$refuse\$.*?^\$refuse\$;$", text, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(block)


def test_0215_refuses_an_open_go_live(response_service):
    """A cleanup under way has counted what 0215 would drop: stop it first."""
    status = queued(response_service)
    with pytest.raises(DatabaseError, match="needs no go-live in progress"):
        refuse()
    with unguarded():
        ProductionTransitionRequest.objects.filter(pk=status.request_id).update(
            state="cancelled"
        )
    refuse()


@pytest.mark.parametrize(
    ("attempt", "state"),
    [
        (False, "pending"),
        (None, "submitting"),
        (Status.UNKNOWN, "delivery_unknown"),
        (Status.TRANSIENT, "retry_wait"),
        (Status.ACCEPTED, "delivered"),
        (Status.PERMANENT, "permanent_failure"),
    ],
)
def test_0215_refuses_only_old_testing_mail_that_cannot_be_cancelled(
    family_mail,  # noqa: F811
    attempt,
    state,
):
    """An old Testing email sending or unsure is refused; one that dispatch
    can still cancel, or that ended, and new Testing mail are not."""
    with due():
        message = prepare(family_mail)
        if attempt is not False:
            sent(family_mail, message, attempt)
    assert message.state == state
    refuse()
    legacy(message)
    if state in {"submitting", "delivery_unknown"}:
        with pytest.raises(DatabaseError, match="Not sure it arrived"):
            refuse()
    else:
        refuse()


# ---------------------------------------------- the mail the old release left


@pytest.mark.parametrize("state", ["pending", "retry_wait"])
def test_dispatch_cancels_unsent_mail_sealed_with_rehearsal_credentials(
    family_mail,  # noqa: F811
    monkeypatch,
    state,
):
    """Cancelled under its own task's claim, scrubbed and recorded, without
    reading a credential; the task then finishes."""

    def forbidden(*args, **kwargs):
        raise AssertionError("A retired credential was read")

    with due():
        message = prepare(family_mail)
        if state == "retry_wait":
            sent(family_mail, message, Status.TRANSIENT)
            task = _status(TaskRun.objects.get(pk=message.task_id))
            act(task, "retryable_failure", retry_seconds=1)
            wait_until_due(message.task_id)
        assert message.state == state
        legacy(message)
        command = message.command_id
        monkeypatch.setattr(family_mail.rings.private, "decrypt", forbidden)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert begin(family_mail, message)[1] is None
    message.refresh_from_db()
    assert message.state == "cancelled" and message.finished_at is not None
    assert message.sealed_substitutions is None and message.sealed_key_id is None
    assert message.command_id != command
    event = OutboxEvent.objects.get(message=message, action="cancel_unsent")
    assert event.previous_state == state
    assert TaskRun.objects.get(pk=message.task_id).state not in {"queued", "failed"}


def test_failed_mail_sealed_with_rehearsal_credentials_is_never_retried(
    family_mail,  # noqa: F811
):
    """Its credential no longer exists, so a retry is refused and says so."""
    principal = user("admin@example.org")
    with due():
        message = legacy(failed_delivery(family_mail, Status.PERMANENT))
        with pytest.raises(PermissionError, match="can't be sent again"):
            resolve(family_mail, principal, message, "retry_failed")
    message.refresh_from_db()
    assert message.state == "permanent_failure"


def test_dispatch_cancels_a_family_test_sealed_with_rehearsal_credentials(
    family_test,  # noqa: F811
    monkeypatch,
):
    """An unsent chosen-Family test from before #205 is cancelled, recorded
    as definitely unsent, without reading a credential; left unsettled, it
    would block Start go-live."""

    def forbidden(*args, **kwargs):
        raise AssertionError("A retired credential was read")

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    assert message.state == "pending"
    legacy(message)
    monkeypatch.setattr(harness.rings.private, "decrypt", forbidden)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        assert begin(harness, message)[1] is None
    message.refresh_from_db()
    assert message.state == "cancelled" and message.reason == "scope_replaced"
    assert message.sealed_substitutions is None and message.sealed_key_id is None
    event = OutboxEvent.objects.get(message=message, action="cancel_unsent")
    assert event.previous_state == "pending"


@pytest.mark.parametrize("old", [False, True])
def test_sql_alone_refuses_a_retry_of_old_testing_mail(
    family_mail,  # noqa: F811
    monkeypatch,
    old,
):
    """The retry check in SQL refuses the rehearsal namespace by itself.

    The Python refusal is bypassed (the message it reads is shown as
    production), so the same retry passes for current mail and only the
    namespace stops it for old mail.
    """
    original = delivery_resolution._prepare

    def python_layer_skipped(message, **options):
        """The Python preparation, past its own namespace refusal."""
        message.credential_namespace = "production"
        return original(message, **options)

    monkeypatch.setattr(delivery_resolution, "_prepare", python_layer_skipped)
    principal = user("admin@example.org")
    with due():
        message = failed_delivery(family_mail, Status.PERMANENT)
        if old:
            legacy(message)
            with (
                pytest.raises(DatabaseError, match="Retry requires fresh scoped"),
                transaction.atomic(),
            ):
                resolve(family_mail, principal, message, "retry_failed")
        else:
            resolve(family_mail, principal, message, "retry_failed")
    message.refresh_from_db()
    assert (message.state == "permanent_failure") is old


def test_the_bulk_send_holds_old_testing_mail_for_the_per_task_path(
    family_mail,  # noqa: F811
):
    """The bulk send's lock-free check classifies it as a scope change."""
    with due():
        message = prepare(family_mail)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert family_mail_bulk._held_now(message.pk) is None
        legacy(message)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert family_mail_bulk._held_now(message.pk) == "scope"


# -------------------------------------------------- a draft without its links


def test_testing_planning_waits_for_the_family_links(family_mail):  # noqa: F811
    """No occurrence, ticket or message is written while the draft has no
    links, and System health says why; the links' arrival releases it."""
    campaign = family_mail.campaign
    campaign.refresh_from_db()
    generation = campaign.active_token_generation_id
    assert generation is not None
    runtime = SystemConfiguration.objects.get()
    family = FamilyCampaign.objects.get(family_duid=1).pk
    with unguarded():
        type(campaign).objects.filter(pk=campaign.pk).update(
            active_token_generation_id=None
        )
    campaign.refresh_from_db()
    assert system_health._links_missing(runtime, campaign)
    with due():
        with (
            task_login(ServiceRole.SCHEDULER, exact=True),
            scheduler_session() as guard,
        ):
            FamilyScheduleProducer(uuid4())(guard)
        with scheduler_session() as guard:
            result = plan_family(guard, family_id=family, worker_id=uuid4())
        assert result.held and result.reason == "scope_held"
        assert not FamilyMailPreparation.objects.exists()
        assert not ScheduleOccurrence.objects.filter(state="running").exists()
        assert not OutboxMessage.objects.exists()
        with unguarded():
            type(campaign).objects.filter(pk=campaign.pk).update(
                active_token_generation_id=generation
            )
        campaign.refresh_from_db()
        assert not system_health._links_missing(runtime, campaign)
        assert FamilyMailPreparation.objects.filter(pk=allocate().pk).exists()


def test_system_health_reports_missing_links_only_for_a_current_testing_draft(
    family_mail,  # noqa: F811
):
    """Links never made since Families were recorded are missing; before the
    first source data, or in Production, nothing is."""
    campaign = family_mail.campaign
    campaign.refresh_from_db()
    runtime = SystemConfiguration.objects.get()
    assert not system_health._links_missing(runtime, campaign)
    without_draft_links(campaign)
    assert system_health._links_missing(runtime, campaign)
    runtime.mode = "production"
    assert not system_health._links_missing(runtime, campaign)
    runtime.mode = "testing"
    campaign.state = "closed"
    assert not system_health._links_missing(runtime, campaign)
    assert not system_health._links_missing(runtime, None)
