"""Actual pre-start withdrawal through the restricted web/SQL lifecycle owner."""

# ruff: noqa: F811 -- pytest injects imported fixture dependencies by name.

from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.core import signing
from django.db import DatabaseError, connection
from django.db.models import F
from django.urls import reverse

from parishkit.stewardship.accounts import confirmation_progress
from parishkit.stewardship.accounts import confirmation_views as views
from parishkit.stewardship.accounts import withdrawal_commands as commands
from parishkit.stewardship.accounts.confirmation_commands import confirm
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import (
    FamilyAccessToken,
    FamilyAccessTokenGeneration,
    FamilyCampaign,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.models import (
    ActivationCatchUpDemand,
    CampaignTransition,
    ScheduleRevision,
)
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.campaigns.withdrawal_models import ProductionWithdrawal
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.family_mail_epochs import ensure_preparation_epoch
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.storage import StaleRecordError

from .activation_builders import activation_window, assert_site_busy, installer_busy
from .campaign_builders import campaign_clock
from .confirmation_builders import confirmed_campaign, fresh
from .preview_builders import previews_aged
from .refresh_harness import refresh_configured
from .snapshots import (
    db_snapshots,  # noqa: F401
)
from .task_logins import task_login, web_login
from .test_confirmation_readiness_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    setup_service,
)
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def scheduled(request, monkeypatch):
    """Install, clean, prepare and confirm a genuinely future campaign once."""
    state = confirmed_campaign(request, monkeypatch, days=2)
    links, arguments = state.links, state.arguments
    links[0].cookies["pk_admin"] = arguments[0].session.session_key
    return SimpleNamespace(
        browser=links[0],
        campaign=state.campaign,
        confirmation=state.receipt,
        arguments=arguments[:3],
        path=reverse("admin:production_progress"),
        activation_arguments=arguments,
        activation_token=state.token,
        ring=links[2],
    )


def live_credentials(campaign):
    """Every Family's stored code and live link, to prove none changed."""
    return (
        set(
            FamilyCampaign.objects.filter(campaign=campaign).values_list(
                "pk", "code_ciphertext"
            )
        ),
        set(
            FamilyAccessToken.objects.filter(
                family__campaign=campaign, destroyed_at__isnull=True
            ).values_list("pk", "generation_id", "family_id", "digest", "ciphertext")
        ),
    )


def _cancel_review(item):
    """Open the Cancel go-live dialog's Review; returns its answer."""
    return post(item.browser, item.path, {"action": "review_cancel"})


def test_cancel_go_live_dialog_is_exact_atomic_and_preserves_cleanup(
    scheduled, monkeypatch
):
    """No hidden toggle: CSRF, the reason, intent, history and replay all matter.

    Cancel go-live is a review dialog on Production activation (#1585
    slice 5): its Review answers the counts and a signed binding without a
    time, its Apply mints the owner's 5-minute intent then (so an hour-old
    dialog still cancels) and opens Check, which says when.
    """
    item = scheduled
    campaign = item.campaign
    revision = campaign.readiness_revision
    kept = live_credentials(campaign)
    assert kept[0] and kept[1]
    check = reverse("admin:go_live")
    with web_login():
        page = item.browser.get(item.path)
        assert page.status_code == 200, page.content
        assert page.context["withdrawal_available"]
        assert page.context["state"] == "scheduled"
        assert page["Cache-Control"] == "no-store"
        assert b'value="review_cancel"' in page.content
        assert b"Scheduled to start" in page.content
        # When the invitation goes out (#4019), from the applied schedule.
        assert page.context["invitation_at"] == (
            ScheduleRevision.objects.get(
                kind="initial",
                configuration=SystemConfiguration.objects.get().active_configuration_id,
            ).due_at
        )
        assert b"The invitation to Families is planned for" in page.content
        # A scheduled campaign is the ordinary menu page: no step bar, and
        # no Refresh link (it updates itself).
        assert b"Step 4 of 4" not in page.content
        assert b"Refresh Production progress" not in page.content
        assert item.browser.head(item.path).status_code == 200
        # The old page is gone, with no redirect (#864).
        for retired in (
            "/admin/campaign/production/cancellation/",
            "/admin/campaign/production/cancellation",
        ):
            assert item.browser.get(retired).status_code == 404
        assert item.browser.post(
            item.path, {"action": "review_cancel"}
        ).status_code == (403)
        review = _cancel_review(item)
        assert review.status_code == 200, review.content
        inventory = review.context["inventory"]
        assert (
            inventory["blocking"]
            == inventory["cancellable"]
            == inventory["messages"]
            == 0
        )
        assert b'id="production-cancel-reason"' in review.content
        # The codes the cancellation keeps (``kept``) may be in posted
        # letters (#4443).
        assert b"those codes then open the form in Testing mode" in review.content
        binding = review.context["review"]
        values = {
            "action": "cancel",
            "review": binding,
            "reason": "Correct campaign configuration",
        }
        assert post(item.browser, item.path, values | {"actor": "x"}).status_code == (
            400
        )
        for reason in ("  ", "x" * 2001):
            refused = post(item.browser, item.path, values | {"reason": reason})
            assert refused.status_code == 400, reason
            assert b'data-production-cancel-refused="no_reason"' in refused.content
        forged = post(item.browser, item.path, values | {"review": binding + "x"})
        assert forged.status_code == 400
        # Another sign-in's Review binding.
        other = signing.Signer(salt=views.SALT).unsign_object(binding)
        other["actor"] = str(uuid4())
        stolen = values | {"review": signing.Signer(salt=views.SALT).sign_object(other)}
        assert post(item.browser, item.path, stolen).status_code == 403
        assert not ProductionWithdrawal.objects.exists()
        # An hour-old dialog still cancels: no page age reaches the
        # Administrator, since the intent is minted at Apply.
        with previews_aged(monkeypatch, seconds=3600):
            response = post(item.browser, item.path, values)
        assert response.status_code == 303, response.content
        assert response["Location"] == check
        receipt = ProductionWithdrawal.objects.get()
        assert receipt.reason == values["reason"]
        assert receipt.cleanup_acknowledged
        assert receipt.confirmation_id == item.confirmation.pk
        # A resend opens Check and cancels nothing more.
        resend = post(item.browser, item.path, values)
        assert resend.status_code == 303 and resend["Location"] == check
        assert ProductionWithdrawal.objects.count() == 1
        result = item.browser.get(check)
        assert result.status_code == 200, result.content
        assert b"Go-live cancelled at" in result.content
        assert result.context["stage"].cancelled_at == receipt.created_at
        # Back in Testing, its greyed menu entry's reason (#1128).
        progress = item.browser.get(item.path)
        assert progress.status_code == 409
        assert b"Production has not been confirmed" in progress.content
        # This Administrator's own cancellation, reviewed again from an old
        # tab, opens Check.
        again = _cancel_review(item)
        assert again.status_code == 303 and again["Location"] == check
        # Old signed activation intent cannot reactivate the withdrawn campaign.
        replay = confirm(
            *item.activation_arguments, token=item.activation_token, typed="Production"
        )
        assert replay.pk == item.confirmation.pk
    campaign.refresh_from_db()
    assert campaign.state == "draft" and not campaign.ever_active
    assert not campaign.structural_locked
    # Every Family code and link stays with the draft, unchanged (#205).
    assert campaign.active_token_generation_id == item.confirmation.generation_id
    assert live_credentials(campaign) == kept
    assert campaign.readiness_revision == revision + 1
    assert SystemConfiguration.objects.get().mode == "testing"
    assert item.confirmation.request.events.filter(action="complete").exists()
    assert (
        CampaignTransition.objects.get(pk=receipt.transition_id).reason
        == receipt.reason
    )
    PortalUser.objects.update(disabled=True, version=F("version") + 1)
    with web_login():
        assert item.browser.get(item.path).status_code == 403
        assert post(item.browser, item.path, values).status_code == 403


def test_cancel_go_live_dialog_refuses_what_changed(scheduled, monkeypatch):
    """Blocking mail, changed counts and a passed start are said in the dialog.

    Each refusal cancels nothing; a second tab's Apply after the first
    cancelled opens Check and cancels nothing more.
    """
    item = scheduled
    original = commands._inventory
    with web_login():
        assert item.browser.get(item.path).status_code == 200
        with monkeypatch.context() as patch:
            patch.setattr(
                commands,
                "_inventory",
                lambda campaign: original(campaign) | {"blocking": 1},
            )
            blocked = _cancel_review(item)
        assert blocked.status_code == 409, blocked.content
        assert b'data-production-cancel-refused="blocking"' in blocked.content
        assert reverse("admin:delivery_control").encode() in blocked.content
        assert b"data-review-preview" not in blocked.content
        first, second = _cancel_review(item), _cancel_review(item)
        values = {"action": "cancel", "reason": "Fix dates"}
        with monkeypatch.context() as patch:
            patch.setattr(
                commands,
                "_inventory",
                lambda campaign: original(campaign) | {"messages": 7},
            )
            changed = post(
                item.browser, item.path, values | {"review": first.context["review"]}
            )
        assert changed.status_code == 409, changed.content
        assert b'data-production-cancel-refused="changed"' in changed.content
    # The clock is moved outside a web sign-in, as the SQL clock needs.
    with campaign_clock(item.campaign.active_configuration.starts_at), web_login():
        started = post(
            item.browser, item.path, values | {"review": first.context["review"]}
        )
    assert started.status_code == 409, started.content
    assert b'data-production-cancel-refused="started"' in started.content
    assert not ProductionWithdrawal.objects.exists()
    with web_login():
        # Two Applies of one Review racing: the second's owner call finds
        # the first's withdrawal under its key and refuses its newer
        # intent; that is this Administrator's own cancellation, so Check.
        real = commands.withdraw

        def raced(*args, **kwargs):
            """Cancel, then refuse as the losing concurrent Apply's owner does."""
            real(*args, **kwargs)
            raise PermissionError("Withdrawal replay belongs to another intent.")

        with monkeypatch.context() as patch:
            patch.setattr(commands, "withdraw", raced)
            applied = post(
                item.browser, item.path, values | {"review": first.context["review"]}
            )
        assert applied.status_code == 303, applied.content
        assert applied["Location"] == reverse("admin:go_live")
        other_tab = post(
            item.browser, item.path, values | {"review": second.context["review"]}
        )
        assert other_tab.status_code == 303, other_tab.content
        assert other_tab["Location"] == reverse("admin:go_live")
    assert ProductionWithdrawal.objects.count() == 1


def test_cancel_go_live_beside_another_change_says_so(scheduled):
    """The installer's lock is taken, or the settings file is ahead of the
    database (#4099): nothing is cancelled, and the same Apply then works."""
    item = scheduled
    control = signing.Signer(salt=confirmation_progress.PAGE_SALT).sign_object({})
    with web_login():
        assert item.browser.get(item.path).status_code == 200
        binding = _cancel_review(item).context["review"]
        values = {"action": "cancel", "review": binding, "reason": "Fix dates"}
        with installer_busy():
            assert_site_busy(post(item.browser, item.path, values))
        with activation_window(item.arguments[1].store):
            assert_site_busy(_cancel_review(item))
            assert_site_busy(post(item.browser, item.path, values))
            retry = {"action": "retry", "control": control}
            assert_site_busy(post(item.browser, item.path, retry))
        assert not ProductionWithdrawal.objects.exists()
        assert post(item.browser, item.path, values).status_code == 303
    assert ProductionWithdrawal.objects.get().reason == "Fix dates"


def test_withdrawal_expiry_start_and_private_effect_rollback(scheduled):
    """A delayed boundary cannot extend eligibility; failed effects roll back intent."""
    item = scheduled
    with web_login():
        _, token = commands.preview(
            *item.arguments, reason="Fix dates", acknowledged=True
        )
    with (
        campaign_clock(item.campaign.active_configuration.starts_at),
        web_login(),
        pytest.raises(StaleRecordError),
    ):
        commands.withdraw(*item.arguments, token=token)
    assert not ProductionWithdrawal.objects.exists()
    with web_login():

        def abort_transition(execute, sql, parameters, many, context):
            """Inject after the private effect ran, before its enclosing commit."""
            result = execute(sql, parameters, many, context)
            if sql.startswith('INSERT INTO "stewardship_production_withdrawal"'):
                raise RuntimeError("synthetic response loss before commit")
            return result

        with connection.execute_wrapper(abort_transition), pytest.raises(RuntimeError):
            commands.withdraw(*item.arguments, token=token)
        assert not ProductionWithdrawal.objects.exists()
        item.campaign.refresh_from_db()
        assert item.campaign.state == "scheduled"
        assert SystemConfiguration.objects.get().mode == "production"
        receipt = commands.withdraw(*item.arguments, token=token)
        assert receipt.pk


def test_withdrawal_direct_sql_rechecks_session_inventory_and_lock_order(scheduled):
    """The service's INSERT grant is not an unguarded runtime-mode write."""
    item = scheduled
    with web_login():
        bound, token = commands.preview(
            *item.arguments, reason="Correct setup", acknowledged=True
        )
        values = dict(
            confirmation_id=item.confirmation.pk,
            transition_id=uuid4(),
            request_key=uuid4(),
            session_id=item.arguments[0].portal_session.pk,
            authenticated_at=item.arguments[0].portal_session.authenticated_at,
            preview_at=datetime.fromisoformat(bound["observed"]),
            expires_at=datetime.fromisoformat(bound["expires"]),
            expected_campaign_version=bound["campaign_version"],
            expected_runtime_version=bound["runtime_version"],
            inventory=bound["inventory"],
            reason=bound["reason"],
            cleanup_acknowledged=True,
            actor_id=item.arguments[0].portal_session.principal_id,
            correlation_id=uuid4(),
        )
        with pytest.raises(DatabaseError):
            ProductionWithdrawal.objects.create(**values)
        for patch in (
            {"session_id": uuid4()},
            {"actor_id": uuid4()},
            {"authenticated_at": values["authenticated_at"] - timedelta(minutes=6)},
            {"inventory": bound["inventory"] | {"messages": 9}},
            {"expected_campaign_version": bound["campaign_version"] + 1},
            {"expected_runtime_version": bound["runtime_version"] + 1},
            {"reason": " "},
            {"cleanup_acknowledged": False},
            {"confirmation_id": uuid4()},
            {"expires_at": values["preview_at"]},
        ):
            with (
                pytest.raises(DatabaseError),
                campaign_transaction(item.campaign.pk, correlation_id=uuid4()),
            ):
                ProductionWithdrawal.objects.create(**(values | patch))
        assert not ProductionWithdrawal.objects.exists()
        # Private cancellation mechanics have no runtime EXECUTE grant.
        with pytest.raises(DatabaseError), connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_schedule_cancel_v1(%s,%s,%s,%s,%s)",
                [uuid4(), uuid4(), values["actor_id"], uuid4(), "production_withdrawn"],
            )
        receipt = commands.withdraw(*item.arguments, token=token)
        with pytest.raises(DatabaseError), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_production_withdrawal SET reason=%s WHERE id=%s",
                ["rewrite", receipt.pk],
            )


def report_sends(*, production_cycle):
    """Each report's scheduled sends in ``production_cycle``: (report, slot)."""
    from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence

    return sorted(
        ScheduleOccurrence.objects.filter(
            definition__kind="report", production_cycle=production_cycle
        )
        .exclude(slot__startswith="manual:")
        .values_list("definition_id", "slot")
    )


def cleaned_again(item, tmp_path, *, real_family=False):
    """Send a new test and run a second go-live's Testing cleanup.

    The test is a sample's, or with ``real_family`` a real Family's alone (#4168),
    whose email that cleanup deletes.
    """
    from parishkit.stewardship.accounts import campaign_mail, go_live_commands
    from parishkit.stewardship.accounts.content_models import ContentVersion
    from parishkit.stewardship.deployment import ServiceRole

    from .cleanup_builders import run
    from .task_logins import task_login
    from .test_campaign_mail_postgresql import deliver

    login, service, campaign_id = item.arguments
    if real_family:
        from parishkit.stewardship.jobs.outbox_models import OutboxMessage

        from .test_family_mail_test_postgresql import send_family_test

        tried = send_family_test(login, service, campaign_id, item.ring)
        version = SystemConfiguration.objects.get().active_configuration
        assert not campaign_mail.counting_samples(version, campaign_id).exists()
    else:
        with web_login():
            template = ContentVersion.objects.get(
                slot="initial", configuration_id=service.store.active().version_id
            )
            preview = campaign_mail.prepare(
                login, service, campaign_id, template.record_id
            )
            campaign_mail.request_sample(
                login,
                service,
                campaign_id,
                template.record_id,
                preview_token=signing.dumps(preview.binding(), salt=campaign_mail.SALT),
            )
        assert (
            deliver(
                (service, None, None, tmp_path / "google_workspace" / "credential")
            ).state
            == "accepted"
        )
    with web_login():
        inputs, _, token = go_live_commands.verify_preview(*item.arguments)
        assert not inputs.problems, inputs.problems
        status = go_live_commands.start_cleanup(
            *item.arguments, preview_token=token, acknowledge=True
        )
        assert status.request_id != item.confirmation.request_id
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        assert run(status)
    if real_family:
        assert not OutboxMessage.objects.filter(pk=tried.pk).exists()
    return status


@pytest.mark.parametrize("real_family", [False, True])
def test_a_canceled_go_live_goes_live_active_after_a_later_refresh(
    scheduled, monkeypatch, tmp_path, real_family
):
    """Cancel go-live, a later refresh, the start passes: the same links go live.

    The generation still names the snapshot its links were first made on;
    catch-up is bound to the population's current one (#205). The scheduler
    makes the returned draft a fresh rehearsal before the start (#3143),
    which the next go-live's cleanup ends like any other. With ``real_family`` the
    one test that go-live starts on is a real Family's (#4168): cleanup deletes its
    email, and Confirm, which binds what Start checked, still takes it.
    """
    item = scheduled
    login, service, campaign_id = item.arguments
    kept = live_credentials(item.campaign)
    with web_login():
        _, token = commands.preview(
            *item.arguments, reason="Wait a little", acknowledged=True
        )
        commands.withdraw(*item.arguments, token=token)
    with task_login(ServiceRole.SCHEDULER, exact=True), scheduler_session() as guard:
        ensure_preparation_epoch(guard, campaign_id, uuid4())
    epoch = RehearsalEpoch.objects.get(state="active")
    assert epoch.created_at < item.campaign.active_configuration.starts_at
    snapshot = refresh_configured(service, item.ring, monkeypatch, tmp_path)
    generation = FamilyAccessTokenGeneration.objects.get(
        pk=item.confirmation.generation_id
    )
    assert snapshot.pk != generation.source_snapshot_id
    status = cleaned_again(item, tmp_path, real_family=real_family)
    epoch.refresh_from_db()
    assert epoch.state != "active"
    # The clock jumps to the start, days ahead: the refresh still counts as
    # current then, so only the passed start decides the target.
    monkeypatch.setattr(
        "parishkit.stewardship.source.readiness.configured_policy",
        lambda: SimpleNamespace(source_stale_seconds=4 * 86_400),
    )
    start = item.campaign.active_configuration.starts_at
    with campaign_clock(start + timedelta(minutes=1)), web_login():
        arguments = login, service, campaign_id, status.request_id, generation.pk
        _, _, token = fresh(arguments)
        receipt = confirm(*arguments, token=token, typed="Production")
    assert receipt.target_state == "active"
    assert receipt.generation_id == generation.pk
    demand = ActivationCatchUpDemand.objects.get(activation_id=receipt.activation_id)
    assert demand.source_snapshot_id == snapshot.pk
    assert live_credentials(item.campaign) == kept


@pytest.mark.parametrize("failed", [False, True])
def test_next_go_live_requires_new_test_cleanup_and_confirmation_not_links(
    scheduled, tmp_path, failed
):
    """Complete a second real cycle: a new test and cleanup, the same links.

    Going live again never revives the old test email, and confirms the very
    links of the first go-live (#205), so every emailed link still works.
    """
    from parishkit.stewardship.accounts import go_live_commands
    from parishkit.stewardship.accounts.campaign_mail import mail_test_standing
    from parishkit.stewardship.accounts.go_live_inputs import collect_inputs
    from parishkit.stewardship.campaigns.confirmation_models import (
        ProductionConfirmation,
    )
    from parishkit.stewardship.campaigns.family_schedule_planning import plan_family
    from parishkit.stewardship.campaigns.production_models import (
        ProductionTransitionRequest,
    )
    from parishkit.stewardship.campaigns.schedule_models import (
        ScheduleDefinition,
        ScheduleOccurrence,
    )
    from parishkit.stewardship.campaigns.schedules import occurrence_key
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.jobs.scheduler import scheduler_session
    from parishkit.stewardship.reports.report_email_manual import request_send_now

    from .production_cycle_checks import reject_retired_cycle
    from .report_builders import add_digest, execute, prepare_due
    from .task_logins import task_login
    from .test_withdrawal_work_postgresql import fail_retained, future_message

    item = scheduled
    login, service, campaign_id = item.arguments
    kept = live_credentials(item.campaign)
    for weekly in (False, True):
        add_digest(service.store, item.campaign, weekly=weekly)
    previous, old_message = future_message(item)
    if failed:
        old_message = fail_retained(previous, old_message)
    cutoff = item.campaign.active_configuration.starts_at + timedelta(days=9)
    with campaign_clock(cutoff):
        # Each report's due sends, by the real producer and worker.
        assert prepare_due()
    first_sends = report_sends(production_cycle=0)
    assert first_sends
    version = SystemConfiguration.objects.get().active_configuration
    # The digests added above changed the settings after the sample (#4020).
    assert mail_test_standing(version, campaign_id) == "changed"
    with web_login():
        _, token = commands.preview(
            *item.arguments, reason="Revise before opening", acknowledged=True
        )
        commands.withdraw(*item.arguments, token=token)
        # Now the cancellation is why it counts no more, not a change.
        assert mail_test_standing(version, campaign_id) == "never"
        state = collect_inputs(*item.arguments)
        assert "family_test_mail_required" in state.problems
        _, _, old_evidence = go_live_commands.verify_preview(*item.arguments)
        assert old_evidence is None
    status = cleaned_again(item, tmp_path)
    generation = item.confirmation.generation_id
    with web_login():
        arguments = login, service, campaign_id, status.request_id, generation
        _, _, token = fresh(arguments)
        second = confirm(*arguments, token=token, typed="Production")
        assert second.generation_id == generation
    assert live_credentials(item.campaign) == kept
    assert (
        ProductionConfirmation.objects.count()
        == ProductionTransitionRequest.objects.count()
        == 2
    )
    assert ProductionWithdrawal.objects.count() == 1
    item.campaign.refresh_from_db()
    assert item.campaign.state == "scheduled"
    assert item.campaign.active_token_generation_id == second.generation_id
    assert SystemConfiguration.objects.get().mode == "production"
    previous.refresh_from_db()
    if failed:
        assert previous.state == "failed"
    else:
        assert previous.state == "skipped" and previous.reason == "production_withdrawn"
    assert previous.production_cycle == 0
    assert item.campaign.production_cycle == 1
    with campaign_clock(previous.due_at):
        reject_retired_cycle(item, previous, old_message, failed=failed)
        weekly = ScheduleDefinition.objects.filter(kind="report").order_by("id")[1]
        with web_login():
            command = uuid4()
            sent_now = request_send_now(
                service.store,
                login.portal_session.principal_id,
                campaign_id,
                weekly.pk,
                weekly.current_revision_id,
                command_id=command,
                configuration_id=SystemConfiguration.objects.get().active_configuration_id,
            )
        manual = ScheduleOccurrence.objects.get(slot=f"manual:{command}")
        assert manual.production_cycle == 1
        assert manual.occurrence_key == occurrence_key(
            manual.revision_id, "production", "admins", manual.slot, production_cycle=1
        )
        # The Send now runs, so its report is free for its scheduled sends.
        execute(sent_now)
    with (
        campaign_clock(previous.due_at),
        task_login(ServiceRole.SCHEDULER, exact=True, reconnect=True),
        scheduler_session() as guard,
    ):
        result = plan_family(
            guard,
            family_id=UUID(previous.target.removeprefix("family:")),
            worker_id=uuid4(),
        )
        assert result.created == 1
    replacement = ScheduleOccurrence.objects.get(
        revision_id=previous.revision_id,
        target=previous.target,
        production_cycle=1,
    )
    assert replacement.state == "pending"
    assert replacement.occurrence_key != previous.occurrence_key
    assert replacement.slot == previous.slot
    with campaign_clock(cutoff):
        assert prepare_due()
    # The withdrawn cycle's sends are all retired: each one still owed is
    # skipped, and the new cycle makes it again under its own occurrence
    # key. A slot coalesced into a send keeps its coalesced fulfillment, so
    # it is not owed again.
    retired = ScheduleOccurrence.objects.filter(
        definition__kind="report", production_cycle=0
    ).exclude(slot__startswith="manual:")
    assert not retired.exclude(state="skipped", reason="production_withdrawn").exclude(
        state="coalesced"
    )
    withdrawn = sorted(
        retired.filter(state="skipped").values_list("definition_id", "slot")
    )
    assert withdrawn and set(withdrawn) <= set(first_sends)
    assert report_sends(production_cycle=1) == withdrawn
