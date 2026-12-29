"""Real web/mail/scheduler identities for explicit campaign test-mail outcomes."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts import campaign_mail_views
from parishkit.stewardship.accounts.campaign_mail_delivery import recover_pending
from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
from parishkit.stewardship.accounts.campaign_mail_tasks import campaign_mail_handler
from parishkit.stewardship.accounts.key_files import file_fingerprint, write_private
from parishkit.stewardship.accounts.models import PortalSession, PortalUser
from parishkit.stewardship.campaigns.models import (
    Campaign,
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import claim_hint
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.readiness_delivery import DeliveryOutcome

from ..content_factory import content
from . import campaign_builders
from .auth_builders import signed_in
from .task_logins import task_login, web_login
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)
KEY = b"synthetic-installed-workspace-credential"
# The page's own answer to a sample test's post, which ``campaign_test`` lifts.
IN_TESTING = campaign_mail_views._in_testing


@pytest.fixture
def campaign_test(request, monkeypatch, tmp_path, google):
    """A completed foundation fixture has installed synthetic public mail identity.

    Initial installation has its separate end-to-end suite. This fixture starts
    with root configuration, then uses real guarded draft/content activation;
    no test changes SQL guards or fabricates provider acceptance receipts.
    """
    original = campaign_builders.configuration_document

    def document():
        """Publish only non-secret mail settings before building initial authority."""
        value = original()
        value["sections"]["integrations"] += [
            {
                "id": str(uuid4()),
                "values": {
                    "kind": "google_workspace",
                    "settings": {"delegated_email": "sender@example.org"},
                    "credential_fingerprint": file_fingerprint(KEY),
                },
            },
            {
                "id": str(uuid4()),
                "values": {
                    "kind": "email",
                    "settings": {
                        "sender": "sender@example.org",
                        "reply_to": "reply@example.org",
                    },
                    "credential_fingerprint": None,
                },
            },
        ]
        return value

    monkeypatch.setattr(campaign_builders, "configuration_document", document)
    service = request.getfixturevalue("auth_service")
    result, _, _ = campaign_builders.add_draft(
        service.store, service.store.active(), uuid4()
    )
    assert result.state == "applied"
    campaign = Campaign.objects.get()
    template = content(
        str(campaign.pk),
        kind="email",
        slot="initial",
        html="<p>Hello {{ family_name }} {{ family_code }} {{ family_url }}</p>",
        text="Hello {{ family_name }} {{ family_code }} {{ family_url }}",
    )
    assert (
        campaign_builders.change(
            service.store,
            service.store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **template}],
        ).state
        == "applied"
    )
    browser, response = signed_in()
    assert response.status_code == 302
    path = reverse("admin:campaign_mail", args=[template["id"]])
    # These tests are about the sample's send, which its page offers only to a
    # paused live campaign (#4168): test_delivery_control_postgresql sends one
    # there, and the refusal in Testing has its own test below.
    monkeypatch.setattr(campaign_mail_views, "_in_testing", lambda service: False)
    credential = tmp_path / "installed-workspace"
    write_private(credential, KEY)
    return service, browser, path, credential


def queue(campaign_test):
    """Real GET signs a fictional exact preview; explicit POST commits its task."""
    service, browser, path, _ = campaign_test
    with web_login():
        before = PortalSession.objects.get().last_activity_at
        page = browser.get(path)
        assert page.status_code == 200, page.content
        assert b"TEST" in page.content and b"Sample" in page.content
        assert b"synthetic-installed" not in page.content
        assert PortalSession.objects.get().last_activity_at == before
        token = page.context["form"]["preview_token"].value()
        assert browser.post(path, {"preview_token": token}).status_code == 403
        response = post(browser, path, {"preview_token": token})
        assert response.status_code == 302, response.content
        assert post(browser, path, {"preview_token": token}).status_code == 302
        assert CampaignMailTest.objects.count() == 1
        assert browser.get(path).context["pending"]
    return CampaignMailTest.objects.get(), token


def deliver(campaign_test, *, public_origin=""):
    """Run the compiled handler with real claim and maintenance, never direct writes."""
    service, _, _, path = campaign_test
    row = CampaignMailTest.objects.latest("created_at")
    handler = campaign_mail_handler(
        service.store, credential_path=path, public_origin=public_origin
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        execution = claim_hint(
            row.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"campaign_mail_test": handler},
        )
        assert execution is not None
        with maintain_execution(execution):
            handler.execute(execution)
    row.refresh_from_db()
    return row


def test_confirmation_sample_includes_fixed_facts_and_selected_optional_block(
    campaign_test, monkeypatch
):
    """The restricted Admin test-mail path previews the actual receipt composition.

    The block is a retired closing note (#260) that an older applied
    configuration can still carry; receipts keep appending it.
    """
    from parishkit.stewardship.accounts import content_schema

    monkeypatch.setattr(content_schema, "RETIRED", None)
    service, browser, _, credential = campaign_test
    campaign = Campaign.objects.get()
    template = content(str(campaign.pk), kind="email", slot="confirmation")
    block = content(
        str(campaign.pk),
        slot="submission_confirmation",
        html="<p>Optional follow-up.</p>",
        text="Optional follow-up.",
    )
    assert (
        campaign_builders.change(
            service.store,
            service.store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **template},
                {"operation": "add", "section": "content", **block},
            ],
        ).state
        == "applied"
    )
    path = reverse("admin:campaign_mail", args=[template["id"]])
    row, _ = queue((service, browser, path, credential))
    for body in (row.mail["html"], row.mail["text"]):
        assert "Submitted:" in body and "Questions:" not in body
        assert "Optional follow-up." in body and "Family: Sample" in body
        assert "/access/" not in body


def test_cancellation_winning_submission_recheck_settles_immediately(
    campaign_test, monkeypatch
):
    """A real scheduler cancellation between effect and submission needs no expiry."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    row, _ = queue(campaign_test)
    original = tasks.begin_submission

    def cancel_before_begin(identifier, claim, **options):
        """Model a separate revocation/recovery owner without changing SQL guards."""
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        try:
            PortalUser.objects.update(disabled=True, version=F("version") + 1)
            with task_login(ServiceRole.SCHEDULER, exact=True):
                assert recover_pending() == 1
        finally:
            with connection.cursor() as cursor:
                cursor.execute(
                    'SET SESSION AUTHORIZATION "pk_stewardship_mail_dispatch"'
                )
        return original(identifier, claim, **options)

    monkeypatch.setattr(tasks, "begin_submission", cancel_before_begin)
    assert deliver(campaign_test).state == "cancelled"
    task = TaskRun.objects.get(pk=row.task_id)
    assert task.state == "cancelled" and task.action == "safe_cancel"
    assert task.lease_expires_at is None


def age_submission(row, by):
    """Move only this disposable row's submission and deadline into the past."""
    with connection.cursor() as cursor:
        cursor.execute("RESET SESSION AUTHORIZATION")
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE stewardship_campaign_mail_test DISABLE TRIGGER USER"
            )
            cursor.execute(
                "UPDATE stewardship_campaign_mail_test SET "
                "submitted_at=submitted_at-%s,deadline_at=deadline_at-%s "
                "WHERE id=%s",
                [by, by, row.pk],
            )
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(
                "ALTER TABLE stewardship_campaign_mail_test ENABLE TRIGGER USER"
            )
    finally:
        with connection.cursor() as cursor:
            cursor.execute('SET SESSION AUTHORIZATION "pk_stewardship_mail_dispatch"')


def test_a_helper_ended_at_its_limit_before_data_is_recorded_as_not_sent(
    campaign_test, monkeypatch
):
    """The limit leaves time to record it before the deadline (#4267)."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    row, _ = queue(campaign_test)

    def hanging(value, settings, mail, *, seconds, check):
        """Let the helper's whole limit pass at once, by the stored deadline."""
        age_submission(row, timedelta(seconds=seconds))
        return DeliveryOutcome.NOT_SENT

    monkeypatch.setattr(tasks, "submit_sample", hanging)
    assert deliver(campaign_test).state == "not_sent"
    assert TaskRun.objects.get(pk=row.task_id).state == "failed"


def test_campaign_deadline_crossing_settles_unknown_without_lease_expiry(
    campaign_test, monkeypatch
):
    """Late acceptance is uncertain immediately, not an abandoned running task."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks
    from parishkit.stewardship.accounts import delivery_results
    from parishkit.stewardship.accounts.sessions import database_now

    row, _ = queue(campaign_test)

    def accepted(*args, **kwargs):
        """Only this disposable owner ages a no-network journal fixture."""
        age_submission(row, timedelta(minutes=3))
        deadline = CampaignMailTest.objects.get(pk=row.pk).deadline_at
        ticks = iter([deadline - timedelta(seconds=1), database_now()])
        monkeypatch.setattr(delivery_results, "database_now", lambda: next(ticks))
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(tasks, "submit_sample", accepted)
    assert deliver(campaign_test).state == "delivery_unknown"
    task = TaskRun.objects.get(pk=row.task_id)
    assert task.state == "failed" and task.lease_expires_at is None


@pytest.mark.parametrize("outcome", list(DeliveryOutcome))
def test_explicit_sample_submits_once_and_never_fulfills_schedule(
    campaign_test, monkeypatch, outcome
):
    """Provider results are terminal; a duplicate request never repeats submission."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    row, token = queue(campaign_test)
    seen = []

    def submit(value, settings, mail, *, seconds, check):
        """Replace provider I/O, retaining committed intent and helper admission."""
        check()
        actual = CampaignMailTest.objects.get(pk=row.pk)
        assert actual.state == "submitting" and actual.submitted_at is not None
        assert value == KEY and settings["recipient"] == "test@example.org"
        assert mail.recipient == "test@example.org"
        assert mail.message()["Subject"].startswith("[TEST]")
        seen.append(mail.delivery_id)
        return outcome

    monkeypatch.setattr(tasks, "submit_sample", submit)
    row = deliver(campaign_test)
    assert row.state == outcome.value and row.mail == {}
    assert seen == [row.pk]
    assert not ScheduleOccurrence.objects.exists()
    assert TaskRun.objects.get(pk=row.task_id).state == (
        "succeeded" if outcome is DeliveryOutcome.ACCEPTED else "failed"
    )
    _, browser, path, _ = campaign_test
    with web_login():
        assert post(browser, path, {"preview_token": token}).status_code == 302
        page = browser.get(path)
        assert page.status_code == 200 and not page.context["pending"]
    assert CampaignMailTest.objects.count() == 1


def test_wrong_installed_credential_is_unsent_then_scheduler_scrubs(
    campaign_test, monkeypatch
):
    """Local identity failure occurs before submitting and cannot be called accepted."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    queue(campaign_test)
    write_private(campaign_test[3], b"different-synthetic-value")

    def forbidden(*args, **kwargs):
        """No provider invocation is permitted after mounted identity differs."""
        pytest.fail("Unexpected provider call")

    monkeypatch.setattr(tasks, "submit_sample", forbidden)
    row = deliver(campaign_test)
    assert row.state == "queued" and row.submitted_at is None
    assert TaskRun.objects.get(pk=row.task_id).state == "failed"
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
        assert recover_pending() == 0
    row.refresh_from_db()
    assert row.state == "cancelled" and row.mail == {}


@pytest.mark.parametrize("removed", [False, True])
def test_installed_credential_change_during_helper_is_uncertain(
    campaign_test, monkeypatch, removed
):
    """An admitted helper must stop on its next pulse, never accept or retry."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    queue(campaign_test)
    pulses = []

    def submit(value, settings, mail, *, seconds, check):
        """Replace only the external helper; real journal and pulse checks remain."""
        check()
        pulses.append("admitted")
        if removed:
            campaign_test[3].unlink()
        else:
            write_private(campaign_test[3], b"rotated-synthetic-workspace")
        check()
        pytest.fail("Credential change failed to stop the helper pulse")

    monkeypatch.setattr(tasks, "submit_sample", submit)
    row = deliver(campaign_test)
    assert pulses == ["admitted"]
    assert row.state == "delivery_unknown" and row.mail == {}
    assert TaskRun.objects.get(pk=row.task_id).state == "failed"
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 0


def test_web_cannot_forge_provider_result_or_retarget_queued_mail(campaign_test):
    """SQL column and transition owners defend against direct ORM bypasses."""
    row, _ = queue(campaign_test)
    with web_login():
        for mutation in (
            {"state": "accepted"},
            {"mail": {"recipient": "other@example.org"}},
        ):
            from django.db import DatabaseError

            with pytest.raises((DatabaseError, IntegrityError)), work_transaction():
                CampaignMailTest.objects.filter(pk=row.pk).update(
                    **mutation, version=F("version") + 1
                )
    row.refresh_from_db()
    assert row.state == "queued" and row.mail["recipient"] == "test@example.org"
    # No From name is configured, so the queued test uses the Parish name.
    assert row.mail["sender_name"] == "Example Parish"


@pytest.mark.parametrize("mutation", ["signature", "recipient", "duplicate", "expired"])
def test_closed_send_rejects_unreviewed_or_expired_commands(
    campaign_test, monkeypatch, mutation
):
    """Changed/expired signatures and extra client fields never create work."""
    _, browser, path, _ = campaign_test
    with web_login():
        assert Client().get(path).status_code == 403
        page = browser.get(path)
        values = {"preview_token": page.context["form"]["preview_token"].value()}
        if mutation == "signature":
            values["preview_token"] += "changed"
        elif mutation == "recipient":
            values["recipient"] = "unreviewed@example.org"
        elif mutation == "duplicate":
            values["preview_token"] = [values["preview_token"], values["preview_token"]]
        else:
            from django.core import signing

            now = signing.time.time()
            monkeypatch.setattr(signing.time, "time", lambda: now + 901)
        # Expiry is the recoverable "out of date" refusal; forgeries stay 400.
        expected = 409 if mutation == "expired" else 400
        assert post(browser, path, values).status_code == expected
    assert not CampaignMailTest.objects.exists()


def test_campaign_mail_history_prevents_delete(campaign_test):
    """A retained test cannot lose its no-replay owner through ordinary deletion."""
    row, _ = queue(campaign_test)
    with pytest.raises(IntegrityError, match="retained"), work_transaction():
        CampaignMailTest.objects.filter(pk=row.pk).delete()


def test_expired_retry_preserves_journal_without_resending(campaign_test, monkeypatch):
    """Short-lived consent expires independently of the retained passive receipt."""
    from django.core import signing

    row, token = queue(campaign_test)
    _, browser, path, _ = campaign_test
    now = signing.time.time()
    with monkeypatch.context() as patch:
        patch.setattr(signing.time, "time", lambda: now + 901)
        with web_login():
            assert post(browser, path, {"preview_token": token}).status_code == 409
    assert CampaignMailTest.objects.count() == 1
    row.refresh_from_db()
    assert row.state == "queued"
    with web_login():
        assert browser.get(path).context["pending"]


def test_campaign_send_drains_after_graceful_stop(campaign_test, monkeypatch):
    """The ordinary campaign sample shares setup's in-flight ownership observer."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    row, _ = queue(campaign_test)
    service, _, _, credential = campaign_test
    handler = campaign_mail_handler(service.store, credential_path=credential)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        execution = claim_hint(
            row.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"campaign_mail_test": handler},
        )
        assert execution is not None

        def provider(value, settings, mail, *, seconds, check):
            """Shutdown begins only after the durable submission checkpoint."""
            assert CampaignMailTest.objects.get(pk=row.pk).state == "submitting"
            execution.control.stop.set()
            check()
            return DeliveryOutcome.ACCEPTED

        monkeypatch.setattr(tasks, "submit_sample", provider)
        with maintain_execution(execution):
            handler.execute(execution)
    row.refresh_from_db()
    assert row.state == "accepted"
    assert TaskRun.objects.get(pk=row.task_id).state == "succeeded"


def test_campaign_stop_before_submission_never_starts_provider(
    campaign_test, monkeypatch
):
    """Drain permission for an existing helper cannot admit a new provider effect."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    row, _ = queue(campaign_test)
    service, _, _, credential = campaign_test
    handler = campaign_mail_handler(service.store, credential_path=credential)
    original = tasks.read_private
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        execution = claim_hint(
            row.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"campaign_mail_test": handler},
        )
        assert execution is not None

        def stop_after_read(*args, **kwargs):
            """Shutdown wins after initial admission but before the durable marker."""
            value = original(*args, **kwargs)
            execution.control.stop.set()
            return value

        def forbidden(*args, **kwargs):
            """No provider unit may begin after stop-sensitive admission fails."""
            pytest.fail("Unexpected provider call during shutdown")

        monkeypatch.setattr(tasks, "read_private", stop_after_read)
        monkeypatch.setattr(tasks, "submit_sample", forbidden)
        with maintain_execution(execution):
            handler.execute(execution)
    row.refresh_from_db()
    assert row.state == "queued" and row.submitted_at is None
    assert TaskRun.objects.get(pk=row.task_id).state == "failed"
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
    row.refresh_from_db()
    assert row.state == "cancelled" and row.mail == {}


def test_sql_rejects_recipient_substitution_and_rolls_back_task(
    campaign_test, monkeypatch
):
    """An ORM-bypassed recipient cannot leave either a delivery or an orphan Task."""
    from parishkit.stewardship.readiness_mail import ReadinessMail

    original = ReadinessMail.payload
    monkeypatch.setattr(
        ReadinessMail,
        "payload",
        lambda self: (
            original(self) | {"recipient": "not-the-test-recipient@example.org"}
        ),
    )
    _, browser, path, _ = campaign_test
    with web_login():
        page = browser.get(path)
        assert page.status_code == 200
        values = {"preview_token": page.context["form"]["preview_token"].value()}
        assert post(browser, path, values).status_code == 503
    assert not CampaignMailTest.objects.exists()
    assert not TaskRun.objects.filter(task_type="campaign_mail_test").exists()


def test_changed_configuration_invalidates_unsigned_effect_and_cancels_pending(
    campaign_test,
):
    """A later sender/parish/config revision cannot inherit an earlier send intent."""
    service, browser, path, _ = campaign_test
    row, token = queue(campaign_test)
    parish_id = service.store.active().document()["sections"]["parish"][0]["id"]
    assert (
        campaign_builders.change(
            service.store,
            service.store.active(),
            uuid4(),
            [
                {
                    "operation": "update",
                    "section": "parish",
                    "id": parish_id,
                    "values": {"name": "Changed Parish"},
                }
            ],
        ).state
        == "applied"
    )
    with web_login():
        # Idempotent replay acknowledges the original queued command; it does
        # not adopt the new configuration or create another provider effect.
        assert post(browser, path, {"preview_token": token}).status_code == 302
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
    row.refresh_from_db()
    assert row.state == "cancelled" and row.mail == {}


def test_unknown_outcome_needs_explicit_new_send_acknowledgement(
    campaign_test, monkeypatch
):
    """A new signed key alone does not consent to a possibly duplicate delivery."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks

    queue(campaign_test)
    monkeypatch.setattr(
        tasks, "submit_sample", lambda *args, **kwargs: DeliveryOutcome.UNKNOWN
    )
    deliver(campaign_test)
    _, browser, path, _ = campaign_test
    with web_login():
        page = browser.get(path)
        assert page.context["unknown"]
        values = {"preview_token": page.context["form"]["preview_token"].value()}
        assert post(browser, path, values).status_code == 400
        assert CampaignMailTest.objects.count() == 1
        assert (
            post(browser, path, values | {"acknowledge_unknown": "on"}).status_code
            == 302
        )
    assert CampaignMailTest.objects.count() == 2


def test_a_tampered_preview_is_refused_and_sends_nothing(campaign_test):
    """Only the exact preview the page signed can be sent."""
    _, browser, path, _ = campaign_test
    with web_login():
        token = browser.get(path).context["form"]["preview_token"].value()
        assert post(browser, path, {"preview_token": token + "x"}).status_code == 400
    assert not CampaignMailTest.objects.exists()


def test_a_testing_draft_refuses_the_sample_and_names_the_other_test(
    campaign_test, monkeypatch
):
    """The page has no form for it, and an older page's post sends nothing (#4168)."""
    monkeypatch.setattr(campaign_mail_views, "_in_testing", IN_TESTING)
    _, browser, path, _ = campaign_test
    with web_login():
        page = browser.get(path)
        assert b"Send sample test" not in page.content
        assert 'data-in-place="campaign-test-send"' not in page.content.decode()
        token = page.context["form"]["preview_token"].value()
        refused = post(browser, path, {"preview_token": token})
    assert refused.status_code == 409
    words = refused.content.decode()
    assert "this email is tried with real Families, not a made-up one." in words
    assert "goes to the Testing recipient, never to the Family." in words
    assert path in words
    assert not CampaignMailTest.objects.exists()


def test_revoked_requesting_admin_prevents_new_effects(campaign_test):
    """A queued test cannot outlive removal of its originating Admin authority."""
    row, _ = queue(campaign_test)
    PortalUser.objects.filter(pk=row.requested_by_id).update(
        disabled=True, version=F("version") + 1
    )
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
    row.refresh_from_db()
    assert row.state == "cancelled" and row.submitted_at is None


def test_failed_helper_drain_keeps_checkpoint_until_real_lease_expiry(
    campaign_test, monkeypatch
):
    """A fatal private helper never makes uncertain work safe to retry or complete."""
    from threading import Event

    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks
    from parishkit.stewardship.accounts.sessions import database_now
    from parishkit.stewardship.jobs.dispatch import recover_hint
    from parishkit.stewardship.provider_checks import ProviderCheckDrainFailure

    row, _ = queue(campaign_test)
    calls = []

    def failed(*args, **kwargs):
        """No real child exists; exercise the production fatal-drain exception path."""
        calls.append(True)
        raise ProviderCheckDrainFailure("synthetic failed helper drainage")

    monkeypatch.setattr(tasks, "submit_sample", failed)
    with pytest.raises(ProviderCheckDrainFailure):
        deliver(campaign_test)
    row.refresh_from_db()
    assert row.state == "submitting" and row.finished_at is None
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 0
    task = TaskRun.objects.get(pk=row.task_id)
    with work_transaction():
        remaining = (
            max(task.lease_expires_at, row.deadline_at) - database_now()
        ).total_seconds()
    assert 0 < remaining <= 60
    Event().wait(remaining + 0.05)
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
        assert recover_pending() == 0
    service, _, _, path = campaign_test
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        assert recover_hint(
            row.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={
                "campaign_mail_test": campaign_mail_handler(
                    service.store, credential_path=path
                )
            },
        )
    row.refresh_from_db()
    assert row.state == "delivery_unknown" and row.mail == {}
    assert TaskRun.objects.get(pk=row.task_id).state == "failed"
    assert calls == [True]


def test_go_live_cleanup_gate_blocks_test_preview(campaign_test):
    """Credential cleanup cannot race a newly queued readiness test."""
    from parishkit.stewardship.campaigns.credential_models import (
        CampaignCredentialState,
    )
    from parishkit.stewardship.campaigns.rehearsals import invalidate_rehearsal

    from .credential_builders import keys, populate

    _, browser, path, _ = campaign_test
    campaign = Campaign.objects.get()
    populate(campaign, keys(), [])
    invalidate_rehearsal(campaign_id=campaign.pk, admit=lambda _: True)
    assert CampaignCredentialState.objects.get().go_live_gate
    with web_login():
        refused = browser.get(path)
    assert refused.status_code == 409
    # It says why and leads on, not that the page is out of date (#4186).
    words = refused.content.decode()
    assert "Go-live is in progress, so no test email can be sent." in words
    assert "stop go-live on the Go live page first, and wait until it has" in words
    assert reverse("admin:go_live") in words
    assert "This information changed" not in words
    assert refused.stewardship_reason == "go_live_running"
    assert CampaignCredentialState.objects.get().go_live_gate
    assert not CampaignMailTest.objects.exists()


def test_test_page_returns_to_the_page_it_was_opened_from(campaign_test):
    """Navigation rule 5 (#521): the opener is remembered in the session.

    Opened from Pause and resume mail, the page links back there; its own
    reload and another site's Referer keep that opener. Opened from Pages
    and emails, the breadcrumb already leads back, so no link is drawn.
    """
    _, browser, path, _ = campaign_test
    controls = reverse("admin:delivery_control")
    with web_login():
        page = browser.get(path)
        assert page.status_code == 200 and page.context["return_link"] is None
        here = page.wsgi_request.build_absolute_uri("/").rstrip("/")
        page = browser.get(path, HTTP_REFERER=here + controls)
        link = page.context["return_link"]
        assert (str(link["label"]), link["url"]) == ("Pause and resume mail", controls)
        assert b"Return to Pause and resume mail" in page.content
        elsewhere = "https://elsewhere.example" + reverse("admin:index")
        # A page a link cannot reopen never replaces the opener either.
        unlinkable = here + reverse("admin:content_delete")
        for referer in (here + path, elsewhere, unlinkable):
            page = browser.get(path, HTTP_REFERER=referer)
            assert page.context["return_link"]["url"] == controls
        page = browser.get(path, HTTP_REFERER=here + reverse("admin:content_catalog"))
        assert page.context["return_link"] is None
        assert b"Return to " not in page.content


ORIGIN = "https://parish.example.org"


@pytest.mark.parametrize("banner", ["shown", "hidden", "none"])
def test_sample_initial_email_carries_the_campaign_banner_like_real_mail(
    campaign_test, monkeypatch, settings, banner
):
    """The test email matches the real render's banner (#248), sent by MAIL."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks
    from parishkit.stewardship.readiness_mail import ReadinessMail

    from .test_artwork_views_postgresql import set_banner

    settings.STEWARDSHIP_PUBLIC_ORIGIN = ORIGIN
    service = campaign_test[0]
    asset = None
    if banner != "none":
        asset = set_banner(
            service.store,
            Campaign.objects.get().pk,
            hide=["initial"] if banner == "hidden" else None,
        )
    row, _ = queue(campaign_test)
    image = f'<p><img src="{ORIGIN}/branding/{asset}.png"'
    assert row.mail["html"].startswith(image) is (banner == "shown")
    assert "<img" not in row.mail["text"]
    if banner != "shown":
        assert "<img" not in row.mail["html"]
    seen = []

    def submit(value, settings, mail, *, seconds, check):
        """Capture what the exact MAIL role would hand the private helper."""
        seen.append(mail)
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(tasks, "submit_sample", submit)
    assert deliver(campaign_test, public_origin=ORIGIN).state == "accepted"
    (mail,) = seen
    assert mail.banner_origin == ORIGIN
    assert mail.html.startswith(image) is (banner == "shown")
    # The helper re-validates the same message against the origin it is sent.
    assert ReadinessMail.from_payload(mail.payload(), banner_origin=ORIGIN) == mail
    if banner == "shown":
        # Without this deployment's origin the banner is not admitted.
        with pytest.raises(ValueError):
            ReadinessMail.from_payload(mail.payload())


def test_email_editor_preview_shows_the_banner_it_would_send(campaign_test, settings):
    """The editor's proposed sample follows the "Show the campaign banner" box."""
    from .test_artwork_views_postgresql import set_banner
    from .test_content_views_postgresql import values
    from .test_parish_views_postgresql import token

    settings.STEWARDSHIP_PUBLIC_ORIGIN = ORIGIN
    service, browser, _, _ = campaign_test
    campaign = Campaign.objects.get()
    asset = set_banner(service.store, campaign.pk)
    path = "/admin/campaign/content/email/initial/"
    html = "<p>{{ family_code }} {{ family_url }}</p>"
    image = f"{ORIGIN}/branding/{asset}.png".encode()
    shown = post(
        browser,
        path,
        values(service.store, subject="Hello", html=html, show_banner="on"),
    )
    assert shown.status_code == 200 and image in shown.content
    token(shown)
    hidden = post(browser, path, values(service.store, subject="Hello", html=html))
    # This slot has no saved revision, so the proposed sample is the only one:
    # it shows the banner when checked and leaves it out when unchecked.
    assert shown.content.count(image) == 1
    assert hidden.status_code == 200 and image not in hidden.content


def test_preview_marks_samples_and_says_what_go_live_needs(campaign_test, monkeypatch):
    """Preview and test email for a campaign leader (#3227, #4168): the page's
    sample marks each value filled in for each Family, with its legend, but a
    sample test sent does not (D19). An email that no invitation or reminder
    schedule sends has no test. Once one sends it, the page says Needed to go live
    and shows Choose Families to try unavailable, with its reason, while the Testing
    rehearsal is not ready (D5). A sample test that was accepted, as one sent from
    a scheduled email's page is, counts: Done for go-live (D4)."""
    from parishkit.stewardship.accounts import campaign_mail_tasks as tasks
    from parishkit.stewardship.accounts.campaign_family_test import (
        GO_LIVE_RUNNING,
        NO_LINKS,
        NO_REHEARSAL,
    )

    from .campaign_builders import change

    service, browser, path, _ = campaign_test
    with web_login():
        page = browser.get(path)
    html = page.content.decode()
    assert page.context["go_live"] == "other"
    assert ">No test yet</h2>" in html and "Dates and mail schedules" in html
    assert page.context["families_url"] is None
    assert "Choose Families to try" not in html
    assert "content-sample-legend" in html
    assert '<mark title="Filled in with each Family&#x27;s own code">ABCDEFGH' in html
    # The invitation's schedule sends this email from now on.
    from parishkit.stewardship.accounts.content_models import ContentVersion

    definition = ScheduleDefinition.objects.get(kind="initial")
    revision = path.rstrip("/").rsplit("/", 1)[1]
    subject = ContentVersion.objects.filter(record_id=revision).first().subject
    assert (
        change(
            service.store,
            service.store.active(),
            uuid4(),
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(definition.pk),
                    "values": {"template_version": revision, "subject": subject},
                }
            ],
        ).state
        == "applied"
    )
    with web_login():
        page = browser.get(path)
    assert page.context["go_live"] == "needed"
    assert "Needed to go live" in page.content.decode()
    assert page.context["families_url"]
    assert page.context["families_reason"] in {NO_REHEARSAL, NO_LINKS, GO_LIVE_RUNNING}
    assert 'id="campaign-test-unavailable"' in page.content.decode()
    row, _ = queue(campaign_test)
    # The test that is sent is the unmarked sample.
    assert "<mark" not in row.mail["html"] and "<mark" not in row.mail["subject"]
    assert not any("\ue000" <= char <= "\uf8ff" for char in row.mail["html"])
    monkeypatch.setattr(
        tasks, "submit_sample", lambda *args, **kwargs: DeliveryOutcome.ACCEPTED
    )
    assert deliver(campaign_test).state == "accepted"
    with web_login():
        page = browser.get(path)
    html = page.content.decode()
    assert page.context["go_live"] == "done"
    assert "Done for go-live" in html and "Counts for go-live." in html
    assert page.context["items"][0]["counts"] is True
    assert "<strong>Sample test with a made-up Family</strong>" in html
    assert "Done for go-live: tested with the invitation" in html


def test_the_confirmation_email_says_how_to_see_it(campaign_test):
    """No schedule sends it, so it has no test: its page says to fill in a Family's
    form, whose confirmation goes to the Testing recipient (#4168)."""
    service, browser, _, _ = campaign_test
    template = content(
        str(Campaign.objects.get().pk), kind="email", slot="confirmation"
    )
    assert (
        campaign_builders.change(
            service.store,
            service.store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **template}],
        ).state
        == "applied"
    )
    with web_login():
        page = browser.get(reverse("admin:campaign_mail", args=[template["id"]]))
    html = page.content.decode().replace("&#x27;", "'")
    assert page.context["go_live"] == "other" and page.context["confirmation"]
    assert ">See it arrive</h2>" in html
    assert "its confirmation email then goes to <strong>test@example.org" in html
    assert "Choose Families to try" not in html and "Needed to go live" not in html
