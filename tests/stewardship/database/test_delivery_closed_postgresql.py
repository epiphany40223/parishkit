"""Closed held-message decisions preserve Family closure and exact dispatch.

The held reports are report emails (#1786), which replaced the Daily and
Weekly digests: a report shaped as the converted Daily or Weekly, sent by
the real report producer and worker.
"""

# ruff: noqa: F811 -- pytest resolves the imported setup fixture dependencies.

import hashlib
import re
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, OperationalError, connection
from django.urls import reverse

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.family_authentication import FamilyRuntime
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.delivery_control_models import (
    HeldMessageResolution,
)
from parishkit.stewardship.campaigns.family_identity import code_context
from parishkit.stewardship.campaigns.schedule_models import (
    PostCloseMailResolution,
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.delivery_states import DeliveryAction
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.reports.report_email_models import (
    ReportEmailPreparation,
    ReportEmailRecipient,
)
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.storage import StaleRecordError

from .activation_builders import installer_busy
from .auth_builders import unguarded
from .campaign_builders import campaign_clock, close_campaign
from .family_mail_builders import claim
from .outbox_builders import change as change_delivery
from .preview_builders import previews_aged
from .report_builders import (
    allocated,
    begin,
    edit_report,
    messages,
    prepare_due,
    revoke_admin,
    weekly_allocated,
)
from .response_builders import answers_for
from .response_builders import login as family_login
from .response_builders import post as family_post
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login, web_login
from .test_change_waits_postgresql import recorded
from .test_delivery_control_postgresql import (
    accepted_sender_check,
    assert_busy_page,
    said,
    sender_check,
)
from .test_home_next_steps_postgresql import CLOSED_STEPS, panel, steps
from .test_outbox_postgresql import provider_evidence
from .test_resume_waits_postgresql import aged, plain, reply_to
from .test_setup_views_postgresql import post
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)
from .test_withdrawal_work_postgresql import future_message

pytestmark = pytest.mark.django_db(transaction=True)


def assert_current_resolution(resolved, *, current):
    """Observe only the opaque scheduling proof under its actual read-only role."""
    with task_login(ServiceRole.SCHEDULER, exact=True), connection.cursor() as cursor:
        cursor.execute(
            "SELECT id FROM stewardship_postclose_current WHERE id=%s", [resolved.pk]
        )
        assert cursor.fetchone() == ((resolved.pk,) if current else None)


def test_closed_while_paused_leads_home_with_the_held_messages(scheduled):
    """A campaign that closes while mail is paused has a card on Home, right
    after Memberships to renew, for its held messages, opening the page that
    offers Resolve held messages; once they are resolved the card goes
    (#527)."""
    item = scheduled
    settings = item.campaign.active_configuration
    with campaign_clock(settings.starts_at + timedelta(hours=1)):
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Review mail")
            commands.confirm(*item.arguments, token=token)
        close_campaign(item.campaign, uuid4())
    assert item.campaign.state == "closed" and item.campaign.delivery_paused
    with campaign_clock(settings.ends_at + timedelta(hours=1)), web_login():
        body = item.browser.get("/admin/").content
        held = item.browser.get("/admin/mail/controls/").content
    # A module this campaign leaves out greys its card, with the reason after
    # the name, so only the names' order is compared.
    listed = steps(panel(body))
    expected = [*CLOSED_STEPS[:2], "Resolve held messages", *CLOSED_STEPS[2:]]
    assert len(listed) == len(expected)
    for step, name in zip(listed, expected, strict=True):
        assert step.startswith(name)
    assert 'href="/admin/mail/controls/"' in panel(body)
    assert b'id="resolve-heading">Resolve held messages<' in held
    with campaign_clock(settings.ends_at + timedelta(hours=1)), web_login():
        _, token = commands.preview_resolution(
            *item.arguments, reason="Nothing is held", decision="clear", types=[]
        )
        # Beside another change (#4099) it says so and resolves nothing.
        path = reverse("admin:delivery_control")
        with installer_busy():
            busy = post(item.browser, path, {"action": "confirm", "preview": token})
        assert_busy_page(busy, "resolution-reason", "Nothing is held")
        item.campaign.refresh_from_db()
        assert item.campaign.delivery_paused
        commands.confirm(*item.arguments, token=token)
        body = item.browser.get("/admin/").content
    assert "Resolve held messages" not in panel(body)
    assert len(steps(panel(body))) == len(CLOSED_STEPS)


def test_inflight_retries_acquire_hold_atomically_and_keep_uncertainty(scheduled):
    """A provider result after pause cannot slip through a closed empty-clear."""
    item = scheduled
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(days=2)
    ):
        allocated(harness)
        messages = list(OutboxMessage.objects.filter(purpose="admin_report"))
        assert len(messages) == 2
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            executions = [claim(message) for message in messages]
            for message, execution in zip(messages, executions, strict=True):
                assert begin(message, execution) is not None
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Stop in-flight retries"
            )
            commands.confirm(*item.arguments, token=token)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            finish_submission(
                messages[0].pk,
                executions[0].claim,
                FamilyDeliveryResult(Status.TRANSIENT, 1),
            )
            unknown = finish_submission(
                messages[1].pk,
                executions[1].claim,
                FamilyDeliveryResult(Status.UNKNOWN, 1),
            )
        # SMTP deliberately never claims provider idempotency. Exercise this
        # storage-only reconciliation branch through the journal's test owner,
        # without widening the actual MAIL role's authority to invent it.
        with (
            task_login(ServiceRole.MAIL_DISPATCH, exact=True),
            pytest.raises(DatabaseError),
        ):
            change_delivery(
                unknown,
                DeliveryAction.RETRY_IDEMPOTENT,
                retry_seconds=30,
                evidence=provider_evidence(),
            )
        change_delivery(
            unknown,
            DeliveryAction.RETRY_IDEMPOTENT,
            retry_seconds=30,
            evidence=provider_evidence(),
        )
        for message in messages:
            message.refresh_from_db()
            assert message.state == "retry_wait" and message.pause_hold_id is not None
        close_campaign(item.campaign, uuid4())
    with (
        campaign_clock(item.campaign.active_configuration.ends_at + timedelta(hours=1)),
        web_login(),
    ):
        inventory = commands.inventory(item.campaign.pk)
        assert inventory["held"] == 2 and inventory["unknown"] == 1
        with pytest.raises(StaleRecordError):
            commands.preview_resolution(
                *item.arguments,
                reason="No implicit release",
                decision="clear",
                types=[],
            )
        with pytest.raises(commands.PreviewOutdated) as refused:
            commands.preview_resolution(
                *item.arguments,
                reason="Not safely cancellable",
                decision="cancel",
                types=["admin_report"],
            )
        assert "uncertain" in str(refused.value.__context__)


def submit_while_paused(item, settings, *, text="Please contact us"):
    """Use real restricted Family HTTP admission, forms and final submission."""
    service = item.arguments[1]
    settings.STEWARDSHIP_FAMILY_RUNTIME = FamilyRuntime(
        service.store,
        service.limiter,
        item.ring.general,
        item.ring.mac,
        item.ring.public,
    )
    family = FamilyCampaign.objects.get(campaign=item.campaign, family_duid=1)
    code = item.ring.general.decrypt(
        family.code_ciphertext, context=code_context(family.pk)
    ).decode()
    with web_login():
        browser, response = family_login(code)
        assert response.status_code == 302, response.content
        response = family_post(browser, "/family/form", {})
        assert response.status_code == 200, response.content
        form = response.json()["form"]
        answers = answers_for(form) | {"additional_information": text}
        # Setup's deliberately sparse source requires these ordinary answers;
        # the paused flow must retain validation, not silently invent defaults.
        for member in answers["members"].values():
            member.update(
                last_name="Example",
                birth_date="1980-01-01",
                gender="Unspecified",
                language="English",
            )
        response = family_post(
            browser,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert response.status_code == 200, response.content
        assert response.json()["accepted"] is True
    return (
        SubmissionReceiptOccurrence.objects.filter(submission__family=family)
        .order_by("-submission__campaign_sequence")
        .first()
    )


def test_selective_receipt_and_report_release_loses_permission_on_new_pause(
    scheduled, settings, monkeypatch, tmp_path
):
    """Real MAIL admission honors only the exact message and pause revision."""
    item = scheduled
    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(hours=1)
    ):
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Review outbound mail"
            )
            commands.confirm(*item.arguments, token=token)
        receipt = submit_while_paused(item, settings)
    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(days=9)
    ):
        harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
        weekly_allocated(harness)
        weekly = list(messages())
        assert len(weekly) == 2
        close_campaign(item.campaign, uuid4())
    with campaign_clock(
        item.campaign.active_configuration.ends_at + timedelta(hours=1)
    ):
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="Release only report emails",
                decision="release",
                types=["admin_report"],
            )
            assert commands.confirm(*item.arguments, token=token).control_id is None
        receipt.outbox.refresh_from_db()
        assert receipt.outbox.pause_hold_id
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(weekly[0])
            assert begin(weekly[0], execution) is not None
            finish_submission(
                weekly[0].pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
            )
        with web_login():
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="Release receipts too",
                decision="release",
                types=["receipt"],
            )
            assert commands.confirm(*item.arguments, token=token).control_id is not None
            _, token = commands.preview_pause(
                *item.arguments, reason="Pause again before remaining sends"
            )
            commands.confirm(*item.arguments, token=token)
        with (
            task_login(ServiceRole.MAIL_DISPATCH, exact=True),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "SELECT stewardship_delivery_message_released_v1(%s)", [weekly[1].pk]
            )
            assert cursor.fetchone()[0] is False
            execution = claim(receipt.outbox)
            assert begin(receipt.outbox, execution) is None
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="Release the held receipt",
                decision="release",
                types=["receipt"],
            )
            assert commands.confirm(*item.arguments, token=token).control_id is None
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert begin(receipt.outbox, execution) is not None
            finish_submission(
                receipt.outbox_id,
                execution.claim,
                FamilyDeliveryResult(Status.ACCEPTED, 1),
            )
        weekly[1].refresh_from_db()
        assert weekly[1].pause_hold_id and weekly[1].state == "pending"


@pytest.mark.parametrize("later_response", [False, True])
def test_closed_receipt_and_report_skips_are_durable_not_provider_acceptance(
    scheduled, settings, later_response
):
    """One real paused response retains distinct receipt and report obligations.

    A report email's skip covers its send's report days, never the requests
    it listed, so neither a later response nor a staff edit revives it, and
    a new revision of the report makes no new send for the skipped slot.
    """
    item = scheduled
    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(hours=1)
    ):
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Review delivery")
            commands.confirm(*item.arguments, token=token)
        receipt = submit_while_paused(item, settings)
        original_item = AdditionalInformationItem.objects.get()
        assert receipt.outbox.pause_hold_id and receipt.outbox.attempt == 0
    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(days=9)
    ):
        harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
        preparation = weekly_allocated(harness)
        weekly = list(messages())
        assert weekly and all(message.pause_hold_id for message in weekly)
        if later_response:
            submit_while_paused(
                item, settings, text="A new request after report capture"
            )
        close_campaign(item.campaign, uuid4())
    with campaign_clock(
        item.campaign.active_configuration.ends_at + timedelta(hours=1)
    ):
        # Snapshot first: neither cancel below may add fulfillment bookkeeping.
        before_cancel = set(ScheduleFulfillment.objects.values_list("pk", flat=True))
        with web_login():
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="Cancel held receipts",
                decision="cancel",
                types=["receipt"],
            )
            command = commands.confirm(*item.arguments, token=token)
            assert command.control_id is None
        receipt.outbox.refresh_from_db()
        assert receipt.outbox.state == "cancelled" and receipt.outbox.attempt == 0
        resolved = PostCloseMailResolution.objects.get(outbox_id=receipt.outbox_id)
        assert resolved.obligation_key == f"receipt:{receipt.submission_id}"
        assert resolved.coverage == {
            "items": [
                {"kind": "submission", "id": str(receipt.submission_id), "version": 1}
            ],
            "daily_range": None,
        }
        with web_login():
            preview, token = commands.preview_resolution(
                *item.arguments,
                reason="Cancel held report email",
                decision="cancel",
                types=["admin_report"],
            )
            coverage = preview["selection"]["coverage"]["admin_report"]
            assert (coverage["messages"], coverage["items"]) == (len(weekly), 0)
            command = commands.confirm(*item.arguments, token=token)
            assert command.control_id is not None
        item.campaign.refresh_from_db()
        assert item.campaign.state == "closed" and not item.campaign.delivery_paused
        resolved = PostCloseMailResolution.objects.get(occurrence__isnull=False)
        assert resolved.occurrence_id == preparation.occurrence_id
        slots = preparation.covered_slots
        assert resolved.coverage == {
            "items": [],
            "daily_range": {"start": slots[0], "end": slots[-1]},
        }
        # Cancelling held mail records nothing as fulfilled, on any calendar.
        # The fixture's campaign starts relative to the real date, so on some
        # weekdays an earlier weekly slot has already elapsed by the capture
        # above; the send then correctly coalesces that missed slot into this
        # occurrence. Exactly that capture-time bookkeeping may exist: one
        # coalesced record per predecessor occurrence, and none on calendars
        # with a single elapsed slot.
        assert set(ScheduleFulfillment.objects.values_list("pk", flat=True)) == (
            before_cancel
        )
        assert sorted(
            ScheduleFulfillment.objects.filter(
                occurrence=resolved.occurrence
            ).values_list("disposition", "slot")
        ) == sorted(
            ("coalesced", slot)
            for slot in ScheduleOccurrence.objects.filter(
                state="coalesced", replacement=resolved.occurrence
            ).values_list("slot", flat=True)
        )
        assert_current_resolution(resolved, current=True)
        # Staff workflow edits must not resurrect a resolved report obligation:
        # the Family's current request (the later one, when it answered
        # again) is accepted and handled on the worklist.
        from .response_builders import follow_up

        current = AdditionalInformationItem.objects.exclude(
            disposition="superseded"
        ).get()
        assert (current.pk == original_item.pk) is not later_response
        with web_login():
            follow_up(
                item.arguments[1].store,
                item.arguments[0].portal_session.principal_id,
                current,
                done=True,
                note="Staff completed the contact after the report was resolved.",
            )
        assert_current_resolution(resolved, current=True)
        # A new revision's sends never include the skipped slot again.
        definition = ScheduleDefinition.objects.get(kind="report")
        schedule = definition.current_revision.values["schedule"]
        edit_report(
            item.arguments[1].store,
            definition.pk,
            schedule=schedule | {"time": "10:00:00"},
        )
        definition.refresh_from_db()
        prepare_due()
        assert not ScheduleOccurrence.objects.filter(
            revision_id=definition.current_revision_id,
            slot=resolved.occurrence.slot,
        ).exists()
        assert PostCloseMailResolution.objects.filter(pk=resolved.pk).exists()
        assert_current_resolution(resolved, current=True)


def test_closed_resolution_releases_only_selected_mail_and_can_cancel_without_health(
    scheduled, monkeypatch, tmp_path
):
    """Actual closed release bypasses only its exact pause, never Family closure."""
    item = scheduled
    _, family = future_message(item)
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    due = item.campaign.active_configuration.starts_at + timedelta(days=2, hours=12)
    with campaign_clock(due):
        allocated(harness)
        daily_messages = messages()
        daily = daily_messages.first()
        expected_held = daily_messages.count() + 1
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Hold campaign mail"
            )
            commands.confirm(*item.arguments, token=token)
        close_campaign(item.campaign, uuid4())
    closed_at = item.campaign.active_configuration.ends_at + timedelta(hours=1)
    with campaign_clock(closed_at):
        path = reverse("admin:delivery_control")
        with web_login():
            page = item.browser.get(path)
            assert page.status_code == 200 and page.context["resolve_available"]
            assert not page.context["resume_available"]
            assert page.context["inventory"]["held"] == expected_held
            with pytest.raises(StaleRecordError):
                commands.preview_resume(*item.arguments, reason="Do not reopen")
        # A test that was not sent is sender trouble since the pause, so
        # Release now needs a passing sender check (#1288).
        sender_check(item, monkeypatch, tmp_path, DeliveryOutcome.NOT_SENT)
        with web_login():
            with pytest.raises(commands.SenderCheckRequired, match="sender check"):
                commands.preview_resolution(
                    *item.arguments,
                    reason="Not healthy yet",
                    decision="release",
                    types=["admin_report"],
                )
            assert (
                post(
                    item.browser,
                    path,
                    {
                        "action": "preview_resolve",
                        "reason": "No Family release",
                        "decision": "release",
                        "initial": "yes",
                    },
                ).status_code
                == 400
            )
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            page = post(
                item.browser,
                path,
                {
                    "action": "preview_resolve",
                    "reason": "Release completed report",
                    "decision": "release",
                    "admin_report": "yes",
                },
            )
            assert page.status_code == 200, page.content
            token = page.context["control_token"]
            answer = post(item.browser, path, {"action": "confirm", "preview": token})
            assert answer.status_code == 302
            receipt = commands.confirm(*item.arguments, token=token)
            assert receipt.control_id is None  # Family close work is still held.
            # The page says once what was done (#4439), and a reload nothing.
            assert answer["Location"] == f"{path}?mail=resolved"
            assert said(item.browser.get(answer["Location"])) == (
                "The selected held messages are resolved. Mail is still paused."
            )
            assert said(item.browser.get(path)) is None
        daily.refresh_from_db()
        item.campaign.refresh_from_db()
        assert daily.pause_hold_id is None and item.campaign.delivery_paused
        assert HeldMessageResolution.objects.get(message=daily).decision == "release"
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(daily)
            assert begin(daily, execution) is not None
            finish_submission(
                daily.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
            )
        daily.refresh_from_db()
        delivered_version = daily.version
        delivered_occurrence = ReportEmailRecipient.objects.get(
            outbox=daily
        ).snapshot.preparation.occurrence_id
        # Ordinary closed-Family admission cancels its message without a key,
        # provider call, or release exception. Resolving reports cannot reopen it.
        family_message = OutboxMessage.objects.get(pk=family.message_id)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(family_message)
            assert begin(family_message, execution) is None
        family_message.refresh_from_db()
        assert (
            family_message.state == "cancelled"
            and family_message.reason == "campaign_closed"
        )
        with web_login():
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="All held mail resolved",
                decision="clear",
                types=[],
            )
            commands.confirm(*item.arguments, token=token)
            _, token = commands.preview_pause(
                *item.arguments, reason="Review final report"
            )
            commands.confirm(*item.arguments, token=token)
            # The earlier failed test predates this ordinary pause, so no
            # sender check is required for it (#1288).
            health = commands.health(item.campaign.pk)
            assert health["ready"] and not health["required"]
        # A newly generated final report receives a durable hold immediately;
        # no mail worker has inspected this message yet.
        prepare_due()
        held = list(messages().filter(state="pending"))
        assert held and all(message.pause_hold_id for message in held)
        with web_login():
            preview, token = commands.preview_resolution(
                *item.arguments,
                reason="Do not send final report",
                decision="cancel",
                types=["admin_report"],
            )
            assert preview["selection"]["health"] is None
            answer = post(item.browser, path, {"action": "confirm", "preview": token})
            assert answer.status_code == 302
            receipt = commands.confirm(*item.arguments, token=token)
            assert receipt.control_id is not None
            assert said(item.browser.get(answer["Location"])) == (
                "No held message is left, and mail is no longer paused."
            )
        item.campaign.refresh_from_db()
        assert not item.campaign.delivery_paused and item.campaign.state == "closed"
        for message in held:
            message.refresh_from_db()
            assert (
                message.state == "cancelled"
                and message.reason == "admin_post_close_skip"
            )
            assert HeldMessageResolution.objects.get(
                message=message, decision="cancel"
            ).pk
        resolutions = PostCloseMailResolution.objects.filter(campaign=item.campaign)
        assert resolutions.exists()
        assert all(row.occurrence.state == "skipped" for row in resolutions)
        assert all(row.coverage["daily_range"] for row in resolutions)
        assert resolutions.filter(occurrence_id=delivered_occurrence).exists()
        daily.refresh_from_db()
        assert daily.state == "delivered" and daily.version == delivered_version
        # The remaining cohort is explicitly skipped; the accepted child's
        # outbox remains the provider-success record, not whole-slot fulfillment.
        assert not ScheduleFulfillment.objects.filter(
            occurrence_id=delivered_occurrence, disposition="delivered"
        ).exists()


@pytest.mark.parametrize("decision", ["clear", "cancel"])
def test_closed_resolution_cancels_a_family_message_with_no_task_left(
    scheduled, decision
):
    """A held invitation with no task left cannot keep a closed pause forever.

    Preparation can exhaust its attempts while delivery is paused, leaving the
    held message unsent with no task. Once the campaign closes, no worker will
    claim it to apply the close policy and an unsent retry is refused, so any
    closed resolution (an empty clear, or cancelling held reports) cancels it
    as campaign_closed and the pause clears.
    """
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act

    item = scheduled
    _, family = future_message(item)
    message = OutboxMessage.objects.get(pk=family.message_id)
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    due = item.campaign.active_configuration.starts_at + timedelta(days=2, hours=12)
    with campaign_clock(due):
        if decision == "cancel":
            allocated(harness)
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Hold campaign mail"
            )
            commands.confirm(*item.arguments, token=token)
        # Exhausted preparation while paused: the task fails, the message
        # stays unsent and held. The campaign is open, so nothing is stranded.
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            claim(message)
            act(_status(TaskRun.objects.get(pk=message.task_id)), "permanent_failure")
        message.refresh_from_db()
        assert message.state == "pending" and message.pause_hold_id is not None
        assert commands.inventory(item.campaign.pk)["stranded"] == 0
        close_campaign(item.campaign, uuid4())
    closed_at = item.campaign.active_configuration.ends_at + timedelta(hours=1)
    with campaign_clock(closed_at):
        inventory = commands.inventory(item.campaign.pk)
        assert inventory["stranded"] == 1 and inventory["unknown"] == 0
        with web_login():
            page = item.browser.get(reverse("admin:delivery_control"))
            assert page.status_code == 200
            assert "nothing will send any more" in page.content.decode()
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="Resolve closed mail",
                decision=decision,
                types=[] if decision == "clear" else ["admin_report"],
            )
            receipt = commands.confirm(*item.arguments, token=token)
        assert receipt.control_id is not None
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused and item.campaign.state == "closed"
    message.refresh_from_db()
    assert message.state == "cancelled" and message.reason == "campaign_closed"
    assert message.pause_hold_id is None
    # The cancellation's command ID names the resolution that made it.
    assert message.command_id == UUID(
        hashlib.sha256(
            f"postclose_stranded:{receipt.pk}:{message.pk}".encode()
        ).hexdigest()[:32]
    )
    occurrence = ScheduleOccurrence.objects.get(pk=message.semantic_key)
    assert occurrence.state == "skipped" and occurrence.reason == "campaign_closed"
    assert TaskRun.objects.get(pk=message.task_id).state == "failed"
    if decision == "cancel":
        assert not messages().filter(state="pending").exists()


def test_closed_resolution_never_strands_an_uncertain_family_message(scheduled):
    """An uncertain idempotent retry with no task left stays unknown.

    The outbox guard keeps its payload and forbids cancelling it, so it must
    never count as stranded: clearing stays refused, and a report resolution
    still succeeds, leaves it untouched and does not clear the pause.
    """
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act
    from .test_outbox_postgresql import submit

    item = scheduled
    _, family = future_message(item)
    message = OutboxMessage.objects.get(pk=family.message_id)
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    due = item.campaign.active_configuration.starts_at + timedelta(days=2, hours=12)
    with campaign_clock(due):
        allocated(harness)
        # Storage-only provider boundary, as the in-flight test uses: the
        # attempt ends in an idempotent retry whose outcome stays uncertain.
        status = submit(
            SimpleNamespace(
                message_id=message.pk,
                version=message.version,
                worker_id=None,
                task_id=message.task_id,
            )
        )
        change_delivery(
            status,
            DeliveryAction.RETRY_IDEMPOTENT,
            retry_seconds=30,
            evidence=provider_evidence(),
        )
        act(_status(TaskRun.objects.get(pk=message.task_id)), "permanent_failure")
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Hold campaign mail"
            )
            commands.confirm(*item.arguments, token=token)
        close_campaign(item.campaign, uuid4())
    message.refresh_from_db()
    assert message.state == "retry_wait" and message.pause_hold_id is not None
    version = message.version
    closed_at = item.campaign.active_configuration.ends_at + timedelta(hours=1)
    with campaign_clock(closed_at), web_login():
        inventory = commands.inventory(item.campaign.pk)
        assert inventory["unknown"] == 1 and inventory["stranded"] == 0
        with pytest.raises(StaleRecordError):
            commands.preview_resolution(
                *item.arguments, reason="Clear", decision="clear", types=[]
            )
        _, token = commands.preview_resolution(
            *item.arguments,
            reason="Cancel reports",
            decision="cancel",
            types=["admin_report"],
        )
        receipt = commands.confirm(*item.arguments, token=token)
    assert receipt.control_id is None
    item.campaign.refresh_from_db()
    assert item.campaign.delivery_paused
    message.refresh_from_db()
    assert message.state == "retry_wait" and message.version == version


def test_closed_paused_receipt_resend_follows_the_held_resolution(
    scheduled, settings, monkeypatch, tmp_path
):
    """A closed paused campaign cannot resume, so its resend follows release.

    An unknown receipt resent there is held at the current pause and goes only
    once the closed resolution releases receipts. A receipt that resolution
    already released carries no new hold, so resending it goes at once.
    """
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act
    from .test_delivery_resolution_postgresql import resolve, retry_admitted
    from .test_policy_postgresql import user

    item = scheduled
    # Receipt resolution is keyless, so the resolver's key rings stay empty.
    harness = SimpleNamespace(
        campaign=item.campaign,
        service=item.arguments[1],
        rings=SimpleNamespace(general=None, public=None),
    )
    principal = user("admin@example.org")

    def unknown(message, task_id):
        """Send one attempt to an unknown provider outcome and drain its task."""
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(SimpleNamespace(task_id=task_id))
            assert begin(message, execution) is not None
            finish_submission(
                message.pk, execution.claim, FamilyDeliveryResult(Status.UNKNOWN, 1)
            )
        act(_status(TaskRun.objects.get(pk=task_id)), "permanent_failure")
        message.refresh_from_db()
        assert message.state == "delivery_unknown"

    def resend(message):
        """Authorize the resend and return the retry task's admission verdict."""
        assert retry_admitted(message) is True
        command = resolve(
            harness, principal, message, "resend", general=None, public=None
        )
        message.refresh_from_db()
        assert message.state == "pending"
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(SimpleNamespace(task_id=command.retry_task_id))
            return command, execution, begin(message, execution)

    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(hours=1)
    ):
        receipt = submit_while_paused(item, settings).outbox
        unknown(receipt, receipt.task_id)
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Hold mail")
            commands.confirm(*item.arguments, token=token)
    with campaign_clock(
        item.campaign.active_configuration.starts_at + timedelta(days=9)
    ):
        # A held weekly report keeps the closed pause in place after receipts
        # are released, so the released-receipt case is observed while paused.
        weekly_allocated(harness)
        close_campaign(item.campaign, uuid4())
    with campaign_clock(
        item.campaign.active_configuration.ends_at + timedelta(hours=1)
    ):
        command, execution, attempt = resend(receipt)
        assert attempt is None and receipt.pause_hold_id is not None
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            _, token = commands.preview_resolution(
                *item.arguments,
                reason="Release receipts",
                decision="release",
                types=["receipt"],
            )
            assert commands.confirm(*item.arguments, token=token).control_id is None
        item.campaign.refresh_from_db()
        receipt.refresh_from_db()
        assert item.campaign.delivery_paused and receipt.pause_hold_id is None
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert begin(receipt, execution) is not None
            finish_submission(
                receipt.pk, execution.claim, FamilyDeliveryResult(Status.UNKNOWN, 1)
            )
        act(_status(TaskRun.objects.get(pk=command.retry_task_id)), "permanent_failure")
        receipt.refresh_from_db()
        _, _, attempt = resend(receipt)
        assert attempt is not None and receipt.pause_hold_id is None


@pytest.mark.parametrize("closed", [False, True])
def test_confirmed_unsent_receipt_clears_the_resume_guard(
    scheduled, settings, monkeypatch, tmp_path, closed
):
    """The real Admin resume refuses an unknown receipt until it is settled.

    Recording the provider's evidence that the receipt was not sent settles it
    without a resend, including on a campaign closed while paused.
    """
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act
    from .test_delivery_resolution_postgresql import (
        confirmed_unsent,
        resolve,
        unknown_inventory,
    )
    from .test_policy_postgresql import user

    item = scheduled
    # Receipt resolution is keyless, so the resolver's key rings stay empty.
    harness = SimpleNamespace(
        campaign=item.campaign,
        service=item.arguments[1],
        rings=SimpleNamespace(general=None, public=None),
    )
    starts = item.campaign.active_configuration.starts_at
    with campaign_clock(starts + timedelta(hours=1)):
        receipt = submit_while_paused(item, settings).outbox
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(SimpleNamespace(task_id=receipt.task_id))
            assert begin(receipt, execution) is not None
            finish_submission(
                receipt.pk, execution.claim, FamilyDeliveryResult(Status.UNKNOWN, 1)
            )
        act(_status(TaskRun.objects.get(pk=receipt.task_id)), "permanent_failure")
        receipt.refresh_from_db()
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Hold mail")
            commands.confirm(*item.arguments, token=token)
        assert unknown_inventory(item.campaign) == 1
        if not closed:
            accepted_sender_check(item, monkeypatch, tmp_path)
            with web_login(), pytest.raises(commands.ResumeRefused) as refused:
                commands.preview_resume(*item.arguments, reason="Too early")
            assert refused.value.blocks == [{"kind": "unknown", "count": 1}]
    clock = starts + timedelta(hours=2)
    if closed:
        close_campaign(item.campaign, uuid4())
        clock = item.campaign.active_configuration.ends_at + timedelta(hours=1)
    with campaign_clock(clock):
        command = resolve(
            harness,
            user("admin@example.org"),
            receipt,
            "confirm_unsent",
            general=None,
            public=None,
        )
        confirmed_unsent(receipt, command)
        assert unknown_inventory(item.campaign) == 0
        with web_login():
            if closed:
                # Closed campaigns cannot resume; the settled receipt leaves
                # nothing held or unknown, so the closed resolution clears it.
                _, token = commands.preview_resolution(
                    *item.arguments, reason="Settled", decision="clear", types=[]
                )
            else:
                _, token = commands.preview_resume(*item.arguments, reason="Settled")
            assert commands.confirm(*item.arguments, token=token).control_id
        item.campaign.refresh_from_db()
        assert not item.campaign.delivery_paused


@pytest.mark.parametrize("removed", [True, False])
@pytest.mark.parametrize("kind", ["daily", "weekly"])
def test_closed_skip_counts_only_a_removed_recipients_failed_report(
    scheduled, settings, kind, removed
):
    """A failed report to a removed Admin cannot block the closed skip.

    That report can never be retried, so the closed held-message resolution
    counts it as settled, exactly like a recipient_revoked cancellation, and
    cancelling the rest of the report records the occurrence's semantic skip.
    A failed report whose recipient is still an Administrator is not settled:
    the closed proof is false, no skip is recorded and the occurrence stays
    pending. ``kind`` is the shape of the report: the converted Daily or
    Weekly.
    """
    from django.db.models import Case, When

    from parishkit.stewardship.accounts.policy_models import PortalUser
    from parishkit.stewardship.jobs.models import TaskRun
    from parishkit.stewardship.jobs.storage import _status

    from .taskrun_builders import act
    from .test_delivery_resolution_postgresql import (
        confirmed_unsent,
        resolve,
        unknown_inventory,
    )

    item = scheduled
    harness = SimpleNamespace(
        campaign=item.campaign,
        service=item.arguments[1],
        rings=SimpleNamespace(general=None, public=None),
    )
    starts = item.campaign.active_configuration.starts_at
    daily = kind == "daily"
    with campaign_clock(
        starts + (timedelta(days=2, hours=12) if daily else timedelta(days=9))
    ):
        if daily:
            allocated(harness)
        else:
            submit_while_paused(item, settings, text="Unsent weekly request")
            weekly_allocated(harness)
        model = ReportEmailRecipient
        occurrence_path = "snapshot__preparation__occurrence_id"
        # Fail the copy of the Admin who is not driving the control session.
        admin = PortalUser.objects.get(pk=item.arguments[0].portal_session.principal_id)
        held, unsent = model.objects.select_related("outbox").order_by(
            Case(When(address=admin.email, then=0), default=1)
        )
        occurrence_id = model.objects.filter(pk=held.pk).values_list(
            occurrence_path, flat=True
        )[0]
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(unsent.outbox)
            assert begin(unsent.outbox, execution) is not None
            finish_submission(
                unsent.outbox_id,
                execution.claim,
                FamilyDeliveryResult(Status.UNKNOWN, 1),
            )
        act(_status(TaskRun.objects.get(pk=unsent.outbox.task_id)), "permanent_failure")
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Hold reports")
            commands.confirm(*item.arguments, token=token)
        if removed:
            revoke_admin(harness, unsent.address)
        message = OutboxMessage.objects.get(pk=unsent.outbox_id)
        command = resolve(
            harness, admin, message, "confirm_unsent", general=None, public=None
        )
        confirmed_unsent(message, command)
        assert unknown_inventory(item.campaign) == 0
        close_campaign(item.campaign, uuid4())
    with (
        campaign_clock(item.campaign.active_configuration.ends_at + timedelta(hours=1)),
        web_login(),
    ):
        _, token = commands.preview_resolution(
            *item.arguments,
            reason="Cancel the remaining report",
            decision="cancel",
            types=["admin_report"],
        )
        commands.confirm(*item.arguments, token=token)
    assert OutboxMessage.objects.get(pk=held.outbox_id).state == "cancelled"

    def settled():
        """Read the closed digest proof for this occurrence."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_delivery_closed_digest_v1(%s)", [occurrence_id]
            )
            return cursor.fetchone()[0]

    assert settled() is removed
    assert (
        PostCloseMailResolution.objects.filter(occurrence_id=occurrence_id).exists()
        is removed
    )
    assert ScheduleOccurrence.objects.get(pk=occurrence_id).state == (
        "skipped" if removed else "pending"
    )
    if not removed:
        # The documented ordering: once the closed resolution has cancelled
        # the other copies, a later removal settles the proof but can no
        # longer record the skip, so the report stays pending.
        with campaign_clock(
            item.campaign.active_configuration.ends_at + timedelta(hours=2)
        ):
            revoke_admin(harness, unsent.address)
        assert settled() is True
        assert not PostCloseMailResolution.objects.filter(
            occurrence_id=occurrence_id
        ).exists()
        assert ScheduleOccurrence.objects.get(pk=occurrence_id).state == "pending"


def test_a_release_waits_for_a_confirmed_change(scheduled):
    """After the campaign's end, held reports would go out with the old Reply-to
    address. Release waits for the change as Resume does; Cancel, which sends
    nothing, doesn't. After 20 minutes the page only warns (#4122)."""
    item = scheduled
    store = item.arguments[1].store
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    due = item.campaign.active_configuration.starts_at + timedelta(days=2, hours=12)
    with campaign_clock(due):
        allocated(harness)
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Hold mail")
            commands.confirm(*item.arguments, token=token)
        close_campaign(item.campaign, uuid4())
    path = reverse("admin:delivery_control")
    release = dict(reason="Let them go", decision="release", types=["admin_report"])
    posted = {
        "action": "preview_resolve",
        "reason": "Let them go",
        "decision": "release",
        "admin_report": "yes",
    }
    waits = (
        "A change to the campaign's emails, their dates or the sender's settings, "
        "which you made at TIME, is waiting to be applied. Email sent now would go "
        "out without it. Wait until Change status says Applied, then open this page "
        "again."
    )
    offered = '<option value="release">'
    with campaign_clock(
        item.campaign.active_configuration.ends_at + timedelta(hours=1)
    ):
        with web_login():
            assert offered in item.browser.get(path).content.decode()
            _, token = commands.preview_resolution(*item.arguments, **release)
        change = recorded(
            store,
            reply_to(store),
            actor_id=item.arguments[0].portal_session.principal_id,
        )
        with web_login():
            with pytest.raises(commands.ResumeRefused):
                commands.confirm(*item.arguments, token=token)
            page = item.browser.get(path).content.decode()
            assert offered not in page and waits in plain(page)
            assert reverse("admin:configuration_request", args=[change]) in page
            refused = post(item.browser, path, posted)
            assert refused.status_code == 409
            assert f"Nothing was released. {waits}" in plain(refused.content.decode())
            commands.preview_resolution(
                *item.arguments, **(release | {"decision": "cancel"})
            )
        aged(21)
        with web_login():
            for page in (item.browser.get(path), post(item.browser, path, posted)):
                assert page.status_code == 200
                text = page.content.decode()
                assert offered in text and text.count("data-resume-change") == 1
                assert "Email sent now goes out without it." in plain(text)
            _, token = commands.preview_resolution(*item.arguments, **release)
            commands.confirm(*item.arguments, token=token)
        item.campaign.refresh_from_db()
        assert not item.campaign.delivery_paused


CONTROLS = reverse("admin:delivery_control")
AGAIN = "Choose Preview resume again, then confirm soon."
STILL_PAUSED = "Mail is still paused, and your Confirm sent nothing."


def previewed(item, action, reason="Fixed & ready", **fields):
    """The confirmation that ``action``'s preview offers, posted by the page's form."""
    page = post(item.browser, CONTROLS, {"action": action, "reason": reason} | fields)
    assert page.status_code == 200, page.content
    return {"action": "confirm", "preview": page.context["control_token"]}


def assert_outdated(answer, words, field=None, kept=""):
    """The page itself (#4296): how mail stands now, the reason typed before, and
    no Confirm until it is previewed again."""
    text = answer.content.decode()
    assert answer.status_code == 409, text
    assert "This information changed" not in text
    [notice] = re.findall(r'(?s)data-mail-refused="changed">(.*?)</div></div>', text)
    assert plain(notice) == words
    assert answer.stewardship_reason == "expired_preview"
    assert answer.stewardship_codes == ("stale_version",)
    assert "preview" not in answer.context and 'value="confirm"' not in text
    if field:
        area = text.split(f'id="{field}"', 1)[1].split("</textarea>", 1)[0]
        assert unescape(area.split(">", 1)[1]) == kept


def test_a_resume_refused_for_a_familys_answer_says_that_mail_is_paused(
    scheduled, settings
):
    """A Family answers between the preview and Confirm, and its confirmation email
    is held too (#4296). The refused preview stays refused; a new one goes through."""
    item = scheduled
    starts = item.campaign.active_configuration.starts_at
    with campaign_clock(starts + timedelta(hours=1)):
        with web_login():
            assert item.browser.get(CONTROLS).status_code == 200
            paused = post(item.browser, CONTROLS, previewed(item, "preview_pause"))
            assert paused.status_code == 302
            values = previewed(item, "preview_resume")
        receipt = submit_while_paused(item, settings).outbox
        words = (
            f"{STILL_PAUSED} The numbers changed after the preview, for example "
            f"because a Family answered. {AGAIN}"
        )
        for _ in range(2):
            with web_login():
                answer = post(item.browser, CONTROLS, values)
            assert_outdated(answer, words, "resume-reason", "Fixed & ready")
            receipt.refresh_from_db()
            item.campaign.refresh_from_db()
            assert item.campaign.delivery_paused and receipt.pause_hold_id
        with web_login():
            again = previewed(item, "preview_resume")
            assert post(item.browser, CONTROLS, again).status_code == 302
        receipt.refresh_from_db()
        item.campaign.refresh_from_db()
        assert not item.campaign.delivery_paused and not receipt.pause_hold_id


def test_a_refused_pause_or_resume_says_how_mail_stands(scheduled, monkeypatch):
    """Too old, mail stays as it was; another Administrator who was first changed it.
    Both are read when the page is drawn, not guessed from what was asked (#4296)."""
    item = scheduled
    not_paused = "Mail was not paused. Choose Preview pause again, then confirm."
    outdated = f"{STILL_PAUSED} The preview is out of date. {AGAIN}"
    kept = "Fixed & ready"

    def unreadable(*args):
        """The database goes away before the page is read."""
        raise OperationalError("lost")

    with web_login():
        assert item.browser.get(CONTROLS).status_code == 200
        for action, field, late, first in (
            ("pause", "pause-reason", not_paused, "Mail is already paused."),
            (
                "resume",
                "resume-reason",
                outdated,
                "Mail is no longer paused, so there is nothing to resume.",
            ),
        ):
            mine = previewed(item, f"preview_{action}")
            with previews_aged(monkeypatch):
                answer = post(item.browser, CONTROLS, mine)
            assert_outdated(answer, late, field, kept)
            # When the page can't be read, only that this Confirm did nothing: not
            # an outage, whose outcome would be unknown, nor how mail stands.
            with previews_aged(monkeypatch), monkeypatch.context() as patch:
                patch.setattr(commands, "page", unreadable)
                answer = post(item.browser, CONTROLS, mine)
            assert answer.status_code == 409
            assert answer.json()["refusal"]["message"] == (
                "Nothing was done: the preview is out of date."
            )
            assert "paused" not in answer.content.decode()
            other = previewed(item, f"preview_{action}", "Other")
            assert post(item.browser, CONTROLS, other).status_code == 302
            offered = {"pause": "resume-reason", "resume": "pause-reason"}[action]
            answer = post(item.browser, CONTROLS, mine)
            assert_outdated(answer, first, offered)
            # So does a Preview on a page that was open since before (#4372).
            old = {"action": f"preview_{action}", "reason": kept}
            assert_outdated(post(item.browser, CONTROLS, old), first, offered)


def test_a_refused_preview_of_held_messages_says_why_and_keeps_the_form(
    scheduled, monkeypatch
):
    """While a report is being prepared, on a fresh page too, or once the ticked types
    are no longer held (#4372): the reason, the decision and the ticks stay. An old
    page's Preview resume says that the campaign has ended."""
    item = scheduled
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    configuration = item.campaign.active_configuration
    with campaign_clock(configuration.starts_at + timedelta(days=2, hours=12)):
        allocated(harness)
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Hold mail")
            commands.confirm(*item.arguments, token=token)
        close_campaign(item.campaign, uuid4())
    form = {
        "action": "preview_resolve",
        "reason": "Fixed & ready",
        "decision": "cancel",
        "admin_report": "yes",
    }
    done = "Mail is still paused, and no preview was made."
    sends = ReportEmailPreparation.objects.filter(campaign_id=item.campaign.pk)

    def assert_kept(answer, words):
        """The page itself, with the form as it was sent."""
        assert_outdated(answer, words, "resolution-reason", "Fixed & ready")
        text = answer.content.decode()
        assert 'name="admin_report" value="yes" checked' in text
        assert '<option value="cancel" selected>' in text

    with unguarded():
        assert sends.update(phase="fanout")
    with campaign_clock(configuration.ends_at + timedelta(hours=1)), web_login():
        assert item.browser.get(CONTROLS).status_code == 200
        assert_kept(
            post(item.browser, CONTROLS, form),
            f"{done} A report is not ready yet. Wait until Background work shows it "
            "as done, or try it again there if it failed, then choose Preview "
            "held-message resolution again.",
        )
        # A release keeps its ticks only while Release is offered: else the list
        # falls to Cancel, which must not take them over.
        release = form | {"decision": "release"}
        ticked = 'name="admin_report" value="yes" checked'
        assert ticked in post(item.browser, CONTROLS, release).content.decode()
        choices = commands.resolution_choices
        with monkeypatch.context() as patch:
            patch.setattr(
                commands,
                "resolution_choices",
                lambda *args: choices(*args) | {"release": False},
            )
            answer = post(item.browser, CONTROLS, release)
        assert answer.status_code == 409
        text = answer.content.decode()
        assert 'name="admin_report" value="yes"' in text and ticked not in text
        assert '<option value="release">' not in text and "Fixed &amp; ready" in text
    with unguarded():
        sends.update(phase="complete")
    with campaign_clock(configuration.ends_at + timedelta(hours=1)), web_login():
        # Receipts were ticked on a page that still listed some.
        gone = {name: form[name] for name in ("action", "reason", "decision")}
        answer = post(item.browser, CONTROLS, gone | {"receipt": "yes"})
        words = (
            f"{done} The held messages changed after you opened this page. Check your "
            "choices, then choose Preview held-message resolution again."
        )
        assert_outdated(answer, words, "resolution-reason", "Fixed & ready")
        assert '<option value="cancel" selected>' in answer.content.decode()
        answer = post(
            item.browser, CONTROLS, {"action": "preview_resume", "reason": "Go on"}
        )
        words = f"{done} The campaign has ended, so mail can't be resumed."
        assert_outdated(answer, words, "resolution-reason")
        chosen = {name: form[name] for name in ("decision", "admin_report")}
        other = previewed(item, "preview_resolve", "Other", **chosen)
        assert post(item.browser, CONTROLS, other).status_code == 302
        assert_outdated(
            post(item.browser, CONTROLS, form),
            "Mail is no longer paused, so nothing is left to resolve.",
        )


def test_a_refused_resolution_says_that_nothing_was_released(scheduled, monkeypatch):
    """Held reports after the close: too old, or another Administrator resolved some
    of the mail meanwhile (#4296). The decision and the types are kept."""
    item = scheduled
    harness = SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
    configuration = item.campaign.active_configuration
    with campaign_clock(configuration.starts_at + timedelta(days=2, hours=12)):
        allocated(harness)
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Hold mail")
            commands.confirm(*item.arguments, token=token)
        close_campaign(item.campaign, uuid4())
    chosen = {"decision": "cancel", "admin_report": "yes"}
    nothing = "Your Confirm released and cancelled nothing."
    with campaign_clock(configuration.ends_at + timedelta(hours=1)), web_login():
        assert item.browser.get(CONTROLS).status_code == 200
        mine = previewed(item, "preview_resolve", **chosen)
        with previews_aged(monkeypatch):
            answer = post(item.browser, CONTROLS, mine)
        again = "Choose Preview held-message resolution again, then confirm."
        words = f"{nothing} The preview is out of date. {again}"
        assert_outdated(answer, words, "resolution-reason", "Fixed & ready")
        text = answer.content.decode()
        assert 'name="admin_report" value="yes" checked' in text
        assert '<option value="cancel" selected>' in text
        # Reports are counted by another preview, then change under it.
        other = previewed(item, "preview_resolve", "Other", **chosen)
        with monkeypatch.context() as patch:
            real = commands.inventory
            patch.setattr(commands, "inventory", lambda pk: real(pk) | {"held": 1234})
            answer = post(item.browser, CONTROLS, mine)
        words = f"{nothing} The numbers changed after the preview. {again}"
        assert_outdated(answer, words, "resolution-reason", "Fixed & ready")
    # A report being prepared would refuse the new preview too.
    sends = ReportEmailPreparation.objects.filter(campaign_id=item.campaign.pk)
    with unguarded():
        assert sends.update(phase="fanout")
    with campaign_clock(configuration.ends_at + timedelta(hours=1)), web_login():
        answer = post(item.browser, CONTROLS, mine)
    words = (
        f"{nothing} The preview is out of date. A report is not ready yet. Wait until "
        "Background work shows it as done, or try it again there if it failed, then "
        "choose Preview held-message resolution again."
    )
    assert_outdated(answer, words, "resolution-reason", "Fixed & ready")
    with unguarded():
        sends.update(phase="complete")
    with campaign_clock(configuration.ends_at + timedelta(hours=1)), web_login():
        assert post(item.browser, CONTROLS, other).status_code == 302
        # That settled the last held email, which ends the pause.
        answer = post(item.browser, CONTROLS, mine)
        assert_outdated(
            answer, "Mail is no longer paused, so nothing is left to resolve."
        )
