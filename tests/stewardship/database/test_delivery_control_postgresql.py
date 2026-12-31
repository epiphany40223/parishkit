"""Current-Admin pause commits exact control and unsent holds without rerouting."""

# ruff: noqa: F811 -- pytest injects imported fixture dependencies by name.

from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils.html import strip_tags

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts import delivery_control_views as views
from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
)
from parishkit.stewardship.campaigns.models import (
    ActivationCatchUpDemand,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.recovery_coverage import covered_dates
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.campaigns.schedule_evaluation import SchedulePlan
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.storage import StaleRecordError

from ..campaign_factory import schedule
from ..content_factory import content
from . import test_setup_preview_postgresql as preview_inputs
from .activation_builders import activation_window, assert_site_busy, installer_busy
from .auth_builders import unguarded
from .campaign_builders import advance, campaign_clock, change
from .preview_builders import previews_aged
from .report_builders import add_digest
from .setup_inputs import stage
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import web_login
from .test_campaign_mail_postgresql import deliver
from .test_family_send_stop_postgresql import stop
from .test_outbox_postgresql import claim
from .test_setup_views_postgresql import post
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)
from .test_withdrawal_work_postgresql import fail_retained, future_message

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def delivery_scheduled(request, monkeypatch):
    """Add three later reminders through the real setup owner before activation."""
    original = preview_inputs.with_schedules

    def reminders(service, patch):
        """Keep one setup for HTTP, SQL and complete-group policy acceptance."""
        login, status, initial, row = original(service, patch)
        reminder = content(str(status.attempt_id), kind="email", slot="reminder")
        with web_login():
            records = [row] + [
                schedule(
                    str(status.attempt_id),
                    kind="reminder",
                    date=row["values"]["date"],
                    time=f"{hour:02d}:00:00",
                    template_version=reminder["id"],
                    subject=reminder["values"]["subject"],
                )
                for hour in (10, 11, 12)
            ]
            status = stage(
                login,
                status.attempt_id,
                {"email_reminder": reminder, "schedules": {"records": records}},
            )
        return login, status, initial, row

    monkeypatch.setattr(preview_inputs, "with_schedules", reminders)
    return request.getfixturevalue("scheduled")


def raw_values(item, binding):
    """Mirror the exact bound command for independent restricted-SQL probes."""
    login = item.arguments[0].portal_session
    return dict(
        campaign_id=item.campaign.pk,
        control_id=uuid4(),
        action="pause",
        session_id=login.pk,
        authenticated_at=login.authenticated_at,
        actor_id=login.principal_id,
        correlation_id=uuid4(),
        preview_at=datetime.fromisoformat(binding["observed"]),
        expires_at=datetime.fromisoformat(binding["expires"]),
        expected_campaign_version=binding["campaign_version"],
        expected_runtime_version=binding["runtime_version"],
        inventory=binding["inventory"],
        selection={},
        reason=binding["reason"],
    )


def assert_sql_pause_boundary(item, binding):
    """Exercise direct restricted INSERT without trusting signed-form validation.

    The same genuine setup supports all negative probes; failed commands each
    roll back independently before the ordinary HTTP/service acceptance path.
    """
    values = raw_values(item, binding)
    with pytest.raises(DatabaseError) as failure:
        DeliveryControlCommand.objects.create(**values)
    assert failure.value.__cause__.sqlstate == "42501"
    for changed in (
        {"actor_id": uuid4()},
        {"session_id": uuid4()},
        {"authenticated_at": values["authenticated_at"] - timedelta(minutes=6)},
        {"expected_campaign_version": binding["campaign_version"] + 1},
        {"expected_runtime_version": binding["runtime_version"] + 1},
        {"expires_at": values["preview_at"]},
        {"expires_at": values["expires_at"] + timedelta(seconds=1)},
        {"inventory": binding["inventory"] | {"queued": 10}},
        {"selection": {"force": True}},
        {"reason": " "},
        {"control_id": None},
        {"action": "resume"},
        {"action": "resolve"},
    ):
        with (
            pytest.raises(DatabaseError) as failure,
            campaign_transaction(item.campaign.pk, correlation_id=uuid4()),
        ):
            DeliveryControlCommand.objects.create(**(values | changed))
        assert failure.value.__cause__.sqlstate in {"42501", "23514"}, changed
    assert not DeliveryControlCommand.objects.exists()


def assert_unmaterialized_backlog(item):
    """A rolled-back real pause proves complete counts before any outbox exists."""
    due = (
        ScheduleDefinition.objects.filter(kind="reminder")
        .order_by("-current_revision__due_at")
        .values_list("current_revision__due_at", flat=True)
        .first()
    )
    families = FamilyCampaign.objects.filter(
        campaign=item.campaign,
        active=True,
        email_eligible=True,
        effective_submission_id__isnull=True,
    )
    eligible, deliverable = (
        families.count(),
        families.filter(email_deliverable=True).count(),
    )
    with campaign_clock(due), web_login():
        binding, _ = commands.preview_pause(
            *item.arguments, reason="Check complete backlog"
        )
        with (
            campaign_transaction(item.campaign.pk, correlation_id=uuid4()),
            transaction.atomic(),
        ):
            DeliveryControlCommand.objects.create(**raw_values(item, binding))
            impact = commands.family_recovery_impact(item.campaign.pk)
            assert impact["selected"] == deliverable
            assert impact["coalesced"] == 3 * deliverable
            assert impact["skipped"] == 4 * (eligible - deliverable)
            assert impact["unmaterialized"] == 4 * eligible
            assert impact["blocked"] == 0
            with (
                pytest.raises(DatabaseError) as failure,
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute("SELECT * FROM stewardship_delivery_family_recovery")
            assert failure.value.__cause__.sqlstate == "42501"
            transaction.set_rollback(True)
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused
    assert not DeliveryControlCommand.objects.exists()


def test_pause_is_atomic_exact_and_keeps_delivery_payload(
    delivery_scheduled, monkeypatch, tmp_path
):
    """Pause holds current work despite live inventory churn, preserving its bytes."""
    item = delivery_scheduled
    path = reverse("admin:delivery_control")
    with web_login():
        page = item.browser.get(path)
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert (
            item.browser.post(
                path, {"action": "preview_pause", "reason": "Check"}
            ).status_code
            == 403
        )
        assert (
            post(
                item.browser,
                path,
                {"action": "preview_pause", "reason": "Check", "override": "yes"},
            ).status_code
            == 400
        )
        before = commands.page(*item.arguments)
        assert before["next_due"]["count"] == 1
        assert before["next_due"]["types"] == {"initial": 1}
        binding, stale = commands.preview_pause(*item.arguments, reason="Check sender")
        assert before["available"] and binding["inventory"]["queued"] == 0
        assert_sql_pause_boundary(item, binding)
    assert_unmaterialized_backlog(item)
    _, message = future_message(item)
    original = OutboxMessage.objects.get(pk=message.message_id)
    with web_login():
        token = stale
        receipt = commands.confirm(*item.arguments, token=token)
        assert receipt.inventory["queued"] == 1
        assert commands.confirm(*item.arguments, token=token).pk == receipt.pk
        status = commands.page(*item.arguments)
        # An ordinary pause, with no sender trouble, needs no sender check
        # (#1288); the tests below make one required.
        assert status["health"]["ready"] and not status["health"]["required"]
        assert status["inventory"]["held"] == 1
        assert status["campaign"].delivery_paused
        page = item.browser.get(path)
        assert page.status_code == 200
        assert page.context["admin_chrome"]["delivery_pause"]["inventory"]["held"] == 1
        assert (
            page.context["admin_chrome"]["delivery_pause"]["reason"] == "Check sender"
        )
        assert item.browser.get(reverse("admin:background")).status_code == 200
    item.campaign.refresh_from_db()
    held = OutboxMessage.objects.get(pk=original.pk)
    assert held.pause_hold_id is not None and held.action == "hold"
    assert held.state == original.state == "pending" and held.attempt == 0
    assert held.render_id == original.render_id
    assert held.sealed_substitutions == original.sealed_substitutions
    assert held.routing == original.routing == "production"
    assert item.campaign.state == "scheduled"
    assert SystemConfiguration.objects.get().mode == "production"
    assert DeliveryControlCommand.objects.count() == 1
    test_path = reverse("admin:campaign_mail", args=[status["test_template"]])
    resume_token = None
    for outcome, ready in (
        (DeliveryOutcome.NOT_SENT, False),
        (DeliveryOutcome.ACCEPTED, True),
        (DeliveryOutcome.UNKNOWN, False),
        (DeliveryOutcome.ACCEPTED, True),
    ):
        with web_login():
            page = item.browser.get(test_path)
            assert page.status_code == 200, page.content
            # A paused live campaign's one test is the made-up Family's (#4168).
            assert page.context["go_live"] is None
            assert b">Send a sample test</h2>" in page.content
            assert b"tests never use a real Family." in page.content
            assert b"Choose Families to try" not in page.content
            token = page.context["form"]["preview_token"].value()
            assert (
                post(
                    item.browser,
                    test_path,
                    {"preview_token": token, "acknowledge_unknown": True},
                ).status_code
                == 302
            )
            assert not commands.health(item.campaign.pk)["ready"]
            if resume_token:
                # A test in progress makes the earlier check not current; the
                # refusal is the in-place sender check one (#1288).
                with pytest.raises(commands.SenderCheckRequired):
                    commands.confirm(*item.arguments, token=resume_token)
        monkeypatch.setattr(
            "parishkit.stewardship.accounts.campaign_mail_tasks.submit_sample",
            lambda *args, result=outcome, **kwargs: result,
        )
        result = deliver(
            (
                item.arguments[1],
                None,
                None,
                tmp_path / "google_workspace" / "credential",
            )
        )
        assert result.state == outcome.value
        with web_login():
            proof = commands.health(item.campaign.pk)
            assert proof["ready"] is ready
            if ready:
                assert proof["proof"] == str(result.pk)
                page = post(
                    item.browser,
                    path,
                    {"action": "preview_resume", "reason": "Sender verified"},
                )
                assert page.status_code == 200, page.content
                resume_token = page.context["control_token"]
        held.refresh_from_db()
        item.campaign.refresh_from_db()
        assert held.pause_hold_id and item.campaign.delivery_paused
        assert held.attempt == 0 and held.routing == "production"
    assert CampaignMailTest.objects.filter(state="delivery_unknown").count() == 1
    with web_login():
        # An expired preview resumes nothing, and the page says how mail stands
        # (#398, #4296).
        with previews_aged(monkeypatch):
            expired = {"action": "confirm", "preview": resume_token}
            answer = post(item.browser, path, expired)
        assert answer.status_code == 409
        assert (
            "Mail is still paused, and your Confirm sent nothing. The preview is "
            "out of date. Choose Preview resume again, then confirm soon."
        ) in answer.content.decode()
        item.campaign.refresh_from_db()
        assert item.campaign.delivery_paused
        assert DeliveryControlCommand.objects.count() == 1
        # A newer accepted test can supersede a prior uncertain test, but no
        # uncertain live outbox is silently resolved by this sender check.
        response = post(
            item.browser, path, {"action": "confirm", "preview": resume_token}
        )
        assert response.status_code == 302, response.content
        resumed = commands.confirm(*item.arguments, token=resume_token)
        assert resumed.action == "resume"
    item.campaign.refresh_from_db()
    held.refresh_from_db()
    assert not item.campaign.delivery_paused
    assert held.pause_hold_id is None and held.action == "release_hold"
    assert held.render_id == original.render_id and held.attempt == 0
    assert held.sealed_substitutions == original.sealed_substitutions
    assert item.campaign.state == "scheduled"
    assert_family_resume(item, monkeypatch, tmp_path)


BUSY = (
    "Another change is being applied at this moment, so nothing was done. "
    "Try again in a few seconds."
)


def assert_busy_page(answer, field, typed):
    """The page itself, saying that the site is busy, with ``typed`` kept."""
    body = answer.content.decode()
    assert answer.status_code == 409, body
    assert answer.stewardship_reason == "site_busy"
    assert body.count(BUSY) == 1 and 'data-mail-refused="busy"' in body
    assert "This information changed" not in body
    area = body.split(f'id="{field}"', 1)[1].split("</textarea>", 1)[0]
    assert area.split(">", 1)[1] == typed
    # The preview is gone with its Confirm button: it is previewed again.
    assert "preview" not in answer.context and 'value="confirm"' not in body


def test_pause_and_resume_beside_another_change_say_so(scheduled, monkeypatch):
    """The installer's lock is taken, or the settings file is ahead of the
    database (#4099): the page says so and keeps the reason; nothing is
    paused or resumed until it is asked again."""
    item = scheduled
    path = reverse("admin:delivery_control")
    store = item.arguments[1].store

    def previewed(action, reason):
        """The confirmation that ``action``'s preview offers."""
        page = post(item.browser, path, {"action": action, "reason": reason})
        assert page.status_code == 200, page.content
        return {"action": "confirm", "preview": page.context["control_token"]}

    with web_login():
        assert item.browser.get(path).status_code == 200
        for number, (action, field) in enumerate(
            (("preview_pause", "pause-reason"), ("preview_resume", "resume-reason"))
        ):
            typed = {"action": action, "reason": f"Check & look {number}"}
            kept = f"Check &amp; look {number}"
            values = previewed(action, typed["reason"])
            with installer_busy():
                assert_busy_page(post(item.browser, path, values), field, kept)
            # Drawn once the change is applied, whichever step met it.
            for met in (values, typed):
                with activation_window(store, waited_out=True):
                    assert_busy_page(post(item.browser, path, met), field, kept)
            # A change that takes longer: the same words, without the page.
            with monkeypatch.context() as patch:
                patch.setattr(views, "WEB_HOLD_SECONDS", 0.1)
                with activation_window(store):
                    assert_site_busy(post(item.browser, path, values))
            assert DeliveryControlCommand.objects.count() == number
            again = previewed(action, typed["reason"])
            assert post(item.browser, path, again).status_code == 302
            assert DeliveryControlCommand.objects.count() == number + 1


def said(answer):
    """The words of the page's line about what was just done, or None."""
    body = answer.content.decode()
    if "data-mail-done" not in body:
        return None
    line = body.split("data-mail-done", 1)[1].split("<p>", 1)[1]
    return " ".join(strip_tags(line.split("</p>", 1)[0]).split())


def test_a_confirmed_pause_or_resume_is_said_once(scheduled):
    """The page after the confirmation says what was done (#4422): not on its own
    address, which a reload asks for, not on a refused confirm, and not once
    mail is no longer so."""
    item = scheduled
    path = reverse("admin:delivery_control")

    def token(action):
        """The confirmation that ``action``'s preview offers."""
        page = post(item.browser, path, {"action": action, "reason": "Look"})
        assert page.status_code == 200 and said(page) is None
        return {"action": "confirm", "preview": page.context["control_token"]}

    with web_login():
        assert said(item.browser.get(path)) is None
        paused, late = token("preview_pause"), token("preview_pause")
        answer = post(item.browser, path, paused)
        assert (answer.status_code, answer["Location"]) == (302, f"{path}?mail=paused")
        assert said(item.browser.get(answer["Location"])) == "Mail is paused."
        assert said(item.browser.get(path)) is None
        # Refused, since mail is paused already: only the refusal is said.
        refused = post(item.browser, path, late)
        assert refused.status_code == 409 and said(refused) is None
        assert 'data-mail-refused="changed"' in refused.content.decode()
        # An old address with the other mark says nothing untrue.
        assert said(item.browser.get(f"{path}?mail=resumed")) is None
        # Nor does that of held messages, which are resolved after the close.
        assert said(item.browser.get(f"{path}?mail=resolved")) is None

        answer = post(item.browser, path, token("preview_resume"))
        assert (answer.status_code, answer["Location"]) == (302, f"{path}?mail=resumed")
        page = item.browser.get(answer["Location"])
        assert said(page) == (
            "Mail is resumed. Mail queue shows what is still waiting to go out."
        )
        assert f'<a href="{reverse("admin:mail_queue")}">Mail queue</a> shows' in (
            page.content.decode()
        )
        assert said(item.browser.get(path)) is None
        assert said(item.browser.get(f"{path}?mail=paused")) is None
        # Any other query is refused, as before.
        assert item.browser.get(f"{path}?mail=other").status_code == 400
    assert DeliveryControlCommand.objects.count() == 2


def test_a_reason_for_pausing_is_not_offered_for_resuming(scheduled):
    """Another Administrator's pause was the other change (#4099): the page
    then offers Resume, whose reason is still to be given."""
    item = scheduled
    path = reverse("admin:delivery_control")
    with web_login():
        assert item.browser.get(path).status_code == 200
        _, mine = commands.preview_pause(*item.arguments, reason="Mine")
        _, other = commands.preview_pause(*item.arguments, reason="Other")
        commands.confirm(*item.arguments, token=other)
        with installer_busy():
            answer = post(item.browser, path, {"action": "confirm", "preview": mine})
        assert_busy_page(answer, "resume-reason", "")


def assert_family_resume(item, monkeypatch, tmp_path):
    """Recover held and unmaterialized reminders in the same real transaction."""
    # Future activation has no missed-work demand; advancing only the domain
    # clock exercises ordinary due planning without fabricating a completion.
    assert not ActivationCatchUpDemand.objects.filter(campaign=item.campaign).exists()
    reminder = (
        ScheduleDefinition.objects.select_related("current_revision")
        .filter(kind="reminder")
        .order_by("current_revision__due_at")
        .first()
    )
    _, old = future_message(item, definition=reminder)
    second = (
        ScheduleDefinition.objects.select_related("current_revision")
        .filter(kind="reminder")
        .exclude(pk=reminder.pk)
        .order_by("current_revision__due_at")
        .first()
    )
    running_row, running_mail = future_message(item, definition=second)
    due = (
        ScheduleDefinition.objects.filter(kind="reminder")
        .order_by("-current_revision__due_at")
        .values_list("current_revision__due_at", flat=True)
        .first()
    )
    with campaign_clock(due):
        running_task = claim(running_mail)
        advance(
            running_row,
            running_task.worker_id,
            "running",
            task_id=running_task.run_id,
            fence=running_task.fence,
        )
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Review backlog")
            commands.confirm(*item.arguments, token=token)
            status = commands.page(*item.arguments)
            assert status["family_recovery"]["selected"] == 1
            assert status["family_recovery"]["coalesced"] == 3
            assert status["family_recovery"]["unmaterialized"] == 1
            test_path = reverse("admin:campaign_mail", args=[status["test_template"]])
            page = item.browser.get(test_path)
            assert page.status_code == 200
            token = page.context["form"]["preview_token"].value()
            assert (
                post(
                    item.browser,
                    test_path,
                    {
                        "preview_token": token,
                        "acknowledge_unknown": True,
                    },
                ).status_code
                == 302
            )
        monkeypatch.setattr(
            "parishkit.stewardship.accounts.campaign_mail_tasks.submit_sample",
            lambda *args, **kwargs: DeliveryOutcome.ACCEPTED,
        )
        assert (
            deliver(
                (
                    item.arguments[1],
                    None,
                    None,
                    tmp_path / "google_workspace" / "credential",
                )
            ).state
            == "accepted"
        )
        with web_login():
            preview, token = commands.preview_resume(
                *item.arguments, reason="Release selected backlog"
            )
            assert preview["selection"]["plan"] == "family"
            commands.confirm(*item.arguments, token=token)
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused
    assert ScheduleOccurrence.objects.filter(state="coalesced").count() == 3
    assert ScheduleFulfillment.objects.filter(disposition="coalesced").count() == 3
    cancelled = OutboxMessage.objects.get(pk=old.message_id)
    assert cancelled.state == "cancelled" and cancelled.pause_hold_id is None
    assert cancelled.sealed_substitutions is None
    assert TaskRun.objects.get(pk=cancelled.task_id).state == "cancelled"
    assert OutboxMessage.objects.get(pk=running_mail.message_id).state == "cancelled"
    assert TaskRun.objects.get(pk=running_task.run_id).state == "running"


def test_failed_initial_defers_only_its_family_not_campaign_resume(
    delivery_scheduled, monkeypatch, tmp_path
):
    """Resume preserves ordinary per-Family recovery without a campaign deadlock."""
    item = delivery_scheduled
    occurrence, message = future_message(item)
    fail_retained(occurrence, message)
    reminder = ScheduleDefinition.objects.filter(kind="reminder").order_by("id").first()
    _, waiting = future_message(item, definition=reminder)
    due = item.campaign.active_configuration.starts_at + timedelta(days=1)
    with campaign_clock(due):
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Review failed initial"
            )
            commands.confirm(*item.arguments, token=token)
            impact = commands.family_recovery_impact(item.campaign.pk)
            assert impact["blocked"] == 0 and impact["deferred"] == 1
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            _, token = commands.preview_resume(
                *item.arguments, reason="Resume other work"
            )
            commands.confirm(*item.arguments, token=token)
        item.campaign.refresh_from_db()
        occurrence.refresh_from_db()
        assert not item.campaign.delivery_paused and occurrence.state == "failed"
        assert not ScheduleFulfillment.objects.filter(occurrence=occurrence).exists()
        from parishkit.stewardship.deployment import ServiceRole
        from parishkit.stewardship.jobs.family_mail_dispatch import FamilyDeliveryHeld

        from .family_mail_builders import claim as claim_delivery
        from .report_builders import begin
        from .task_logins import task_login

        held_reminder = OutboxMessage.objects.get(pk=waiting.message_id)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim_delivery(held_reminder)
            with pytest.raises(FamilyDeliveryHeld, match="recovery is held"):
                begin(held_reminder, execution)


def reminders_due():
    """The reminder schedules' current send times, in order."""
    return list(
        ScheduleDefinition.objects.filter(kind="reminder")
        .order_by("current_revision__due_at")
        .values_list("current_revision__due_at", flat=True)
    )


def test_resume_preview_says_that_a_reminder_follows(delivery_scheduled):
    """A held invitation and a reminder due within two days: the preview gives
    the reminder's time. Once the reminders are moved, which a pause allows,
    or their times have passed, it says nothing (#4034)."""
    item = delivery_scheduled
    path = reverse("admin:delivery_control")
    words = "A reminder goes out soon after these invitations"
    first, *_, last = reminders_due()
    initial = ScheduleDefinition.objects.select_related("current_revision").get(
        kind="initial"
    )
    invited = initial.current_revision.due_at

    def preview():
        """The Resume preview as the page draws it, and the time it gives."""
        with web_login():
            response = post(
                item.browser, path, {"action": "preview_resume", "reason": "Ready"}
            )
        assert response.status_code == 200, response.content
        shown = response.context["preview"]
        assert shown["selection"]["family"]["selected"] == 1
        assert (words in response.content.decode()) is bool(shown["reminder"])
        return shown["reminder"]

    with campaign_clock(invited), web_login():
        # The page sets the CSRF cookie that the posts below need.
        assert item.browser.get(path).status_code == 200
        _, token = commands.preview_pause(*item.arguments, reason="Look first")
        commands.confirm(*item.arguments, token=token)
    with campaign_clock(invited):
        assert preview() == first.isoformat()
    with campaign_clock(last):
        assert preview() is None
    store = item.arguments[1].store
    with campaign_clock(invited):
        rows = [
            {
                "operation": "update",
                "section": "schedules",
                "id": str(row.pk),
                "values": row.current_revision.values
                | {
                    "date": (
                        datetime.fromisoformat(row.current_revision.values["date"])
                        + timedelta(days=3)
                    )
                    .date()
                    .isoformat()
                },
            }
            for row in ScheduleDefinition.objects.select_related(
                "current_revision"
            ).filter(kind="reminder")
        ]
        assert change(store, store.active(), uuid4(), rows).state == "applied"
        assert min(reminders_due()) > invited + timedelta(days=2)
        assert preview() is None
    item.campaign.refresh_from_db()
    assert item.campaign.delivery_paused


def test_no_reminder_follows_an_invitation_that_resume_does_not_send(
    delivery_scheduled,
):
    """Not before the invitation is due, nor to a Family that answered, nor
    once its email has failed. A stopped reminder gives way to the next."""
    item = delivery_scheduled
    first, second, *_ = reminders_due()
    occurrence, message = future_message(item)

    def soon(moment):
        """What the preview would say at ``moment``."""
        with campaign_clock(moment), web_login():
            return commands.reminder_soon(item.campaign.pk)

    due = occurrence.due_at
    assert soon(due - timedelta(minutes=1)) is None
    assert soon(due) == first.isoformat()
    # A reminder still to come can be stopped once it is prepared.
    reminder = ScheduleDefinition.objects.select_related("current_revision").get(
        kind="reminder", current_revision__due_at=first
    )
    future_message(item, definition=reminder)
    with campaign_clock(due):
        stop(item.campaign, definition=reminder)
    assert soon(due) == second.isoformat()
    families = FamilyCampaign.objects.filter(campaign=item.campaign)
    with unguarded():
        families.update(effective_submission_id=uuid4())
    assert soon(due) is None
    with unguarded():
        families.update(effective_submission_id=None)
    assert soon(due) == second.isoformat()
    fail_retained(occurrence, message)
    assert soon(due) is None


def accepted_sender_check(item, monkeypatch, tmp_path):
    """A test email the mail service accepts: a sender check that passes."""
    sender_check(item, monkeypatch, tmp_path, DeliveryOutcome.ACCEPTED)


def sender_check(item, monkeypatch, tmp_path, outcome):
    """Exercise the real explicit-test owner; only the provider result is fake.

    A ``NOT_SENT`` or ``UNKNOWN`` outcome is sender trouble since the pause,
    so a sender check becomes required (#1288). With ``outcome`` None the
    test is only queued, so it is still in progress.
    """
    with web_login():
        status = commands.page(*item.arguments)
        path = reverse("admin:campaign_mail", args=[status["test_template"]])
        page = item.browser.get(path)
        assert page.status_code == 200
        token = page.context["form"]["preview_token"].value()
        assert (
            post(
                item.browser,
                path,
                {"preview_token": token, "acknowledge_unknown": True},
            ).status_code
            == 302
        )
    if outcome is None:
        return
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.campaign_mail_tasks.submit_sample",
        lambda *args, **kwargs: outcome,
    )
    assert (
        deliver(
            (
                item.arguments[1],
                None,
                None,
                tmp_path / "google_workspace" / "credential",
            )
        ).state
        == outcome.value
    )


def test_resume_materializes_every_due_digest_day(scheduled, monkeypatch, tmp_path):
    """Resume is independent of scheduler page size and retains original coverage."""
    item = scheduled
    identifiers = {
        add_digest(item.arguments[1].store, item.campaign),
        add_digest(item.arguments[1].store, item.campaign, weekly=True),
    }
    # One minute before the 00:15 local digests on campaign day 15. Step in
    # local wall time: the campaign starts two days from the real clock, so
    # a UTC offset would slip an hour whenever the span crosses DST (#1416).
    configuration = item.campaign.active_configuration
    zone = ZoneInfo(configuration.values["timezone"])
    due = datetime.combine(
        configuration.starts_at.astimezone(zone).date() + timedelta(days=15),
        time(0, 14),
        tzinfo=zone,
    ).astimezone(UTC)
    definitions = list(
        ScheduleDefinition.objects.select_related("current_revision").filter(
            pk__in=identifiers
        )
    )
    expected = {
        d.pk: tuple(
            slot.key
            for slot in SchedulePlan.from_values(
                d.current_revision.values, item.campaign.active_configuration.values
            )
            .page(through=due, limit=100)
            .slots
        )
        for d in definitions
    }
    with campaign_clock(due):
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Review overdue reports"
            )
            commands.confirm(*item.arguments, token=token)
            impact = commands.digest_recovery_impact(item.campaign.pk)
            assert impact["selected"] == 2 and impact["blocked"] == 0
            assert (
                impact["slots"]
                == impact["unmaterialized"]
                == sum(map(len, expected.values()))
            )
            for private in (
                "stewardship_delivery_digest_recovery",
                "stewardship_delivery_digest_effect",
            ):
                with (
                    pytest.raises(DatabaseError) as failure,
                    transaction.atomic(),
                    connection.cursor() as cursor,
                ):
                    cursor.execute(f"SELECT * FROM {private}")
                assert failure.value.__cause__.sqlstate == "42501"
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            preview, token = commands.preview_resume(
                *item.arguments, reason="Release combined reports"
            )
            assert preview["selection"]["digests"] == impact
            forged = raw_values(item, preview) | {
                "action": "resume",
                "selection": preview["selection"]
                | {"digests": impact | {"slots": impact["slots"] + 1}},
            }
            with (
                pytest.raises(DatabaseError) as failure,
                campaign_transaction(item.campaign.pk, correlation_id=uuid4()),
            ):
                DeliveryControlCommand.objects.create(**forged)
            assert failure.value.__cause__.sqlstate == "23514"
        with (
            campaign_clock(due + timedelta(minutes=2)),
            web_login(),
            pytest.raises(StaleRecordError, match="preview is out of date"),
        ):
            commands.confirm(*item.arguments, token=token)
        with web_login():
            commands.confirm(*item.arguments, token=token)
    item.campaign.refresh_from_db()
    assert not item.campaign.delivery_paused
    for definition in definitions:
        rows = ScheduleOccurrence.objects.filter(definition=definition).order_by(
            "due_at"
        )
        assert tuple(rows.values_list("slot", flat=True)) == expected[definition.pk]
        selected = rows.get(state="pending")
        assert (
            tuple(day.isoformat() for day in covered_dates(selected.pk))
            == expected[definition.pk]
        )
        assert (
            rows.filter(state="coalesced", replacement=selected).count()
            == len(expected[definition.pk]) - 1
        )
        assert selected.task_id is None and selected.outbox_id is None


def test_confirmed_unsent_initial_clears_the_real_resume_guard(
    delivery_scheduled, monkeypatch, tmp_path
):
    """The real resume refuses an unknown initial until it is settled as unsent.

    After confirm_unsent the failed occurrence is deferred Family recovery, as a
    provider's permanent failure is, so it no longer blocks the campaign resume.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.jobs.delivery_states import DeliveryAction as Action

    from .campaign_builders import advance
    from .outbox_builders import change
    from .taskrun_builders import act
    from .test_delivery_resolution_postgresql import (
        confirmed_unsent,
        resolve,
        unknown_inventory,
    )
    from .test_outbox_postgresql import submit
    from .test_policy_postgresql import user

    item = delivery_scheduled
    occurrence, status = future_message(item)
    with campaign_clock(occurrence.due_at):
        task = claim(status)
        advance(
            occurrence, task.worker_id, "running", task_id=task.run_id, fence=task.fence
        )
        change(submit(status, task=task), Action.MARK_UNKNOWN)
        advance(occurrence, task.worker_id, "delivery_unknown", fence=task.fence)
        act(task, "permanent_failure")
    due = item.campaign.active_configuration.starts_at + timedelta(days=1)
    with campaign_clock(due):
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Review unknown")
            commands.confirm(*item.arguments, token=token)
        accepted_sender_check(item, monkeypatch, tmp_path)
        assert unknown_inventory(item.campaign) == 1
        with web_login(), pytest.raises(commands.ResumeRefused) as refused:
            commands.preview_resume(*item.arguments, reason="Too early")
        assert refused.value.blocks == [{"kind": "unknown", "count": 1}]
        message = OutboxMessage.objects.get(pk=status.message_id)
        # Resolution is keyless for confirm_unsent, so no key rings are needed.
        harness = SimpleNamespace(
            service=item.arguments[1],
            rings=SimpleNamespace(general=None, public=None),
        )
        command = resolve(
            harness,
            user("admin@example.org"),
            message,
            "confirm_unsent",
            general=None,
            public=None,
        )
        confirmed_unsent(message, command)
        occurrence.refresh_from_db()
        assert occurrence.state == "failed"
        assert not ScheduleFulfillment.objects.filter(occurrence=occurrence).exists()
        assert unknown_inventory(item.campaign) == 0
        with web_login():
            impact = commands.family_recovery_impact(item.campaign.pk)
            assert impact["blocked"] == 0 and impact["deferred"] == 1
            _, token = commands.preview_resume(*item.arguments, reason="Settled")
            commands.confirm(*item.arguments, token=token)
        item.campaign.refresh_from_db()
        assert not item.campaign.delivery_paused
        occurrence.refresh_from_db()
        assert occurrence.state == "failed"
