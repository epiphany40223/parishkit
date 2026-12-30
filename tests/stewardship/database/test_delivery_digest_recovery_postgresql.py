"""Resume preserves per-recipient delivery proof across report replacement.

The reports are report emails (#1786), which replaced the Daily and Weekly
digests: a report shaped as the converted Daily, two Administrators in its
cohort, sent by the real report producer, worker and mail dispatch role.
"""

from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.http import QueryDict
from django.urls import reverse
from django.utils.html import strip_tags

from parishkit.stewardship import mail_halt_clear
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
)
from parishkit.stewardship.campaigns.recovery_coverage import covered_dates
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.delivery_reads import read_detail
from parishkit.stewardship.jobs.delivery_resolution import SendAgainUnavailable
from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.reports.report_email_manual import request_send_now
from parishkit.stewardship.reports.report_email_models import ReportEmailRecipient

from .campaign_builders import campaign_clock
from .family_mail_builders import claim
from .report_builders import add_digest, begin, execute, prepare_due, produce, set_user
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login, web_login
from .test_delivery_control_postgresql import accepted_sender_check
from .test_delivery_resolution_postgresql import resolve
from .test_policy_postgresql import user
from .test_report_delivery_postgresql import submit
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)
SECOND = "second@example.org"


def latest_recipients():
    """The recipients of the newest report send, by address."""
    newest = ReportEmailRecipient.objects.order_by("-snapshot__created_at").first()
    return {
        row.address: row
        for row in ReportEmailRecipient.objects.filter(
            snapshot_id=newest.snapshot_id
        ).select_related("outbox", "snapshot__preparation")
    }


def accept(message):
    """Deliver one report message through the exact mail dispatch role."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        assert begin(message, execution) is not None
        finish_submission(
            message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
        )


def test_prepared_report_resume_keeps_accepted_recipient_delivery(
    scheduled,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """One accepted message is never resent when its held sibling is replaced.

    Resume coalesces the held send into a recovery send covering the same
    report days; the accepted message keeps its delivery, the held one is
    cancelled, and an uncertain outcome of the recovery send blocks resume.
    """
    item = scheduled
    store = item.arguments[1].store
    add_digest(store, item.campaign)
    set_user(store, "second@example.org", "administrator", name="Second, Admin")
    due = item.campaign.active_configuration.starts_at + timedelta(days=2, hours=12)
    with campaign_clock(due):
        statuses = produce()
        assert statuses
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Inspect report preparation"
            )
            commands.confirm(*item.arguments, token=token)
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login(), pytest.raises(commands.ResumeRefused) as early:
            commands.preview_resume(*item.arguments, reason="Too early")
        [block] = early.value.blocks
        assert block["kind"] == "digests" and block["count"]
        for status in statuses:
            execute(status)
        with web_login():
            _, token = commands.preview_resume(
                *item.arguments, reason="Finish prepared report"
            )
            commands.confirm(*item.arguments, token=token)
        # The same dates now belong to a new recovery send. The actual worker
        # prepares its recipients; no test fabricates snapshot evidence.
        prepare_due()
        latest = latest_recipients()
        first = next(row for address, row in latest.items() if address != SECOND)
        first, second = first.outbox, latest[SECOND].outbox
        accept(first)
        first.refresh_from_db()
        accepted_version = first.version
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Combine held sibling"
            )
            commands.confirm(*item.arguments, token=token)
            impact = commands.digest_recovery_impact(item.campaign.pk)
            assert impact["prepared"] == impact["selected"] == 1
            assert impact["blocked"] == 0
        old_occurrence = ScheduleOccurrence.objects.get(
            pk=latest[SECOND].snapshot.preparation.occurrence_id
        )
        expected_dates = covered_dates(old_occurrence.pk)
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            _, token = commands.preview_resume(
                *item.arguments, reason="Release one owed recipient"
            )
            original_create = DeliveryControlCommand.objects.create

            def interrupted(**values):
                """Crash after the real SQL effects but before the outer commit."""
                original_create(**values)
                raise RuntimeError("Synthetic lost request before commit")

            with (
                patch.object(
                    DeliveryControlCommand.objects, "create", side_effect=interrupted
                ),
                pytest.raises(RuntimeError, match="before commit"),
            ):
                commands.confirm(*item.arguments, token=token)
        item.campaign.refresh_from_db()
        second.refresh_from_db()
        old_occurrence.refresh_from_db()
        assert item.campaign.delivery_paused and second.pause_hold_id
        assert second.state == old_occurrence.state == "pending"
        with web_login():
            commands.confirm(*item.arguments, token=token)
        first.refresh_from_db()
        second.refresh_from_db()
        assert first.state == "delivered" and first.version == accepted_version
        assert second.state == "cancelled" and second.pause_hold_id is None
        assert TaskRun.objects.get(pk=second.task_id).state == "cancelled"
        old_occurrence.refresh_from_db()
        assert old_occurrence.state == "coalesced"
        selected = ScheduleOccurrence.objects.get(pk=old_occurrence.replacement_id)
        assert covered_dates(selected.pk) == expected_dates
        prepare_due()
        recipients = latest_recipients()
        # The recovery send skips the Administrator whose message for those
        # slots the provider already accepted (#1835, report-emails spec
        # "Already-accepted recipients"): a covered row naming that message
        # and no message of its own. The other Administrator is owed one.
        # The accepted message itself is never resent or changed.
        assert set(recipients) == set(latest)
        covered = next(row for address, row in recipients.items() if address != SECOND)
        assert covered.disposition == "covered" and covered.outbox_id is None
        assert covered.covered_messages == [str(first.pk)]
        assert recipients[SECOND].disposition == "queued"
        assert recipients[SECOND].outbox.state == "pending"
        assert first.pk not in {row.outbox_id for row in recipients.values()}
        assert recipients[SECOND].snapshot.preparation.occurrence_id == selected.pk
        replacement = recipients[SECOND].outbox
        assert replacement.pk != second.pk and replacement.state == "pending"
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(replacement)
            assert begin(replacement, execution) is not None
            finish_submission(
                replacement.pk,
                execution.claim,
                FamilyDeliveryResult(Status.UNKNOWN, 1),
            )
        with web_login():
            _, token = commands.preview_pause(
                *item.arguments, reason="Reconcile unknown provider outcome"
            )
            commands.confirm(*item.arguments, token=token)
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login():
            assert commands.digest_recovery_impact(item.campaign.pk)["blocked"] == 1
            with pytest.raises(commands.ResumeRefused) as unsure:
                commands.preview_resume(
                    *item.arguments, reason="Must not resend uncertain mail"
                )
            assert unsure.value.blocks == [{"kind": "unknown", "count": 1}]
        replacement = OutboxMessage.objects.get(pk=replacement.pk)
        assert replacement.state == "delivery_unknown" and replacement.attempt == 1


def test_an_unsure_report_settled_as_not_sent_frees_the_resume_and_the_halt(
    scheduled,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """Nobody can tell whether a report arrived (#4118): "It was not sent"
    and No let mail resume and no longer hold a halt, and the resume makes
    the report again."""
    item = scheduled
    add_digest(item.arguments[1].store, item.campaign)
    due = item.campaign.active_configuration.starts_at + timedelta(days=1, hours=12)
    with campaign_clock(due):
        prepare_due()
        # One email for each Administrator of the campaign, all unsure.
        reports = {a: row.outbox for a, row in latest_recipients().items()}
        for report in reports.values():
            assert submit(report, Status.UNKNOWN).state == "delivery_unknown"
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Unsure report")
            commands.confirm(*item.arguments, token=token)
        accepted_sender_check(item, monkeypatch, tmp_path)
        with web_login(), pytest.raises(commands.ResumeRefused) as unsure:
            commands.preview_resume(*item.arguments, reason="Too early")
        assert unsure.value.blocks == [{"kind": "unknown", "count": len(reports)}]
        assert mail_halt_clear._unsettled()[0] == len(reports)
        harness = SimpleNamespace(
            service=item.arguments[1],
            rings=SimpleNamespace(general=None, public=None),
        )
        for report in reports.values():
            resolve(harness, user("admin@example.org"), report, "confirm_unsent")
        assert mail_halt_clear._unsettled()[0] == 0
        with web_login():
            _, token = commands.preview_resume(*item.arguments, reason="Settled")
            commands.confirm(*item.arguments, token=token)
        item.campaign.refresh_from_db()
        assert not item.campaign.delivery_paused
        prepare_due()
    again = {a: row.outbox for a, row in latest_recipients().items()}
    assert again.keys() == reports.keys()
    assert {message.state for message in again.values()} == {"pending"}
    old = {message.pk for message in reports.values()}
    assert old.isdisjoint(message.pk for message in again.values())


def control(item, action):
    """Preview and confirm a pause or a resume of campaign mail."""
    preview = {"pause": commands.preview_pause, "resume": commands.preview_resume}
    with web_login():
        _, token = preview[action](*item.arguments, reason=f"{action} mail")
        commands.confirm(*item.arguments, token=token)


def yes_unavailable(message):
    """Why an unsure email's page offers no Yes to "Send it again?", or None."""
    with task_login(ServiceRole.WEB, exact=True):
        choices = read_detail(message.pk, QueryDict())["choices"]
    return {row["choice"]: row["unavailable"] for row in choices}["resend"]


def settle(item, message, action):
    """Answer an unsure report email's question as an Administrator."""
    harness = SimpleNamespace(
        service=item.arguments[1], rings=SimpleNamespace(general=None, public=None)
    )
    return resolve(harness, user("admin@example.org"), message, action)


@pytest.mark.parametrize("answered", ["before", "during"])
@pytest.mark.parametrize("answer", ["resend", "confirm_unsent"])
def test_one_answer_about_an_unsure_report_is_enough(
    scheduled,  # noqa: F811
    monkeypatch,
    tmp_path,
    answer,
    answered,
):
    """One recipient's report is unsure, the others have it. "It was not sent"
    settles it, with Yes or No and before the pause or during it: the resume makes
    the report again for that recipient alone, which waits for no second answer
    (#4128). It used to wait after Yes, since the resume cancels that email."""
    item = scheduled
    store = item.arguments[1].store
    add_digest(store, item.campaign)
    set_user(store, SECOND, "administrator", name="Second, Admin")
    due = item.campaign.active_configuration.starts_at + timedelta(days=1, hours=12)
    with campaign_clock(due):
        prepare_due()
        reports = latest_recipients()
        unsure = submit(reports.pop(SECOND).outbox, Status.UNKNOWN)
        for row in reports.values():
            accept(row.outbox)
        if answered == "during":
            control(item, "pause")
        assert yes_unavailable(unsure) is None
        settle(item, unsure, answer)
        if answered == "before":
            control(item, "pause")
        accepted_sender_check(item, monkeypatch, tmp_path)
        control(item, "resume")
        prepare_due()
    again = latest_recipients()
    assert again.keys() == reports.keys() | {SECOND}, "the report waits"
    new = again.pop(SECOND).outbox
    assert new.state == "pending" and new.pk != unsure.pk
    # The others have it already, so they get no second one.
    assert {(row.disposition, row.outbox_id) for row in again.values()} == {
        ("covered", None)
    }
    unsure.refresh_from_db()
    if answer == "resend":
        # The email that was replaced asks nothing more.
        assert unsure.state == "cancelled"
        with task_login(ServiceRole.WEB, exact=True):
            assert read_detail(unsure.pk, QueryDict())["choices"] == []


def test_an_unsure_report_to_a_removed_recipient_keeps_its_own_refusal(
    scheduled,  # noqa: F811
):
    """Nobody who no longer gets the report is sent it again, paused or not."""
    item = scheduled
    store = item.arguments[1].store
    add_digest(store, item.campaign)
    set_user(store, SECOND, "administrator", name="Second, Admin")
    due = item.campaign.active_configuration.starts_at + timedelta(days=1, hours=12)
    with campaign_clock(due):
        prepare_due()
        unsure = submit(latest_recipients()[SECOND].outbox, Status.UNKNOWN)
        control(item, "pause")
        assert yes_unavailable(unsure) is None
        set_user(store, SECOND, "staff")
        assert yes_unavailable(unsure) == "not_admitted"
        with pytest.raises(SendAgainUnavailable) as refused:
            settle(item, unsure, "resend")
        assert "not currently admitted" in str(refused.value.__cause__)
        assert not DeliveryResolution.objects.exists()


def test_an_unsure_send_now_can_be_sent_again_during_a_pause(
    scheduled,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """The resume only releases a Send now, so Yes during the pause sends that
    same email afterwards."""
    item = scheduled
    store = item.arguments[1].store
    definition = add_digest(store, item.campaign)
    due = item.campaign.active_configuration.starts_at + timedelta(days=1, hours=12)
    with campaign_clock(due):
        prepare_due()
        for row in latest_recipients().values():
            accept(row.outbox)
        with web_login():
            task = request_send_now(
                store,
                user("admin@example.org").pk,
                item.campaign.pk,
                definition,
                ScheduleDefinition.objects.get(pk=definition).current_revision_id,
                command_id=uuid4(),
                configuration_id=(
                    SystemConfiguration.objects.get().active_configuration_id
                ),
            )
        execute(task)
        sent = [row.outbox for row in latest_recipients().values()]
        for message in sent:
            submit(message, Status.UNKNOWN)
        control(item, "pause")
        for message in sent:
            assert yes_unavailable(message) is None
            settle(item, message, "resend")
        accepted_sender_check(item, monkeypatch, tmp_path)
        control(item, "resume")
        for message in sent:
            message.refresh_from_db()
            assert message.state == "pending" and message.pause_hold_id is None


def by_the_mail_service(messages):
    """Make the journal say that the mail service itself answered each of these
    emails that were sent again, so that no person has settled one. No answer on the
    pages leads there any more (#4128); the wait stays as a safeguard."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            "UPDATE stewardship_outbox_event SET action='retry_unaccepted' "
            "WHERE action='authorize_resend' AND message_id=ANY(%s)",
            [[message.pk for message in messages]],
        )
        assert cursor.rowcount == len(messages)


def test_the_pause_page_says_what_a_waiting_report_waits_for(
    scheduled,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """An unsure report that no person settled is cancelled by a resume, which
    makes the report again. That one waits for the answer. At a second pause
    Resume waits for that report: no report has failed and waiting doesn't help, so
    the page links the email to settle. Then its task has yet to try again (#4132)."""
    item = scheduled
    add_digest(item.arguments[1].store, item.campaign)
    due = item.campaign.active_configuration.starts_at + timedelta(days=1, hours=12)

    def said():
        """The reason of the refused preview, as the page and the refusal say it."""
        with web_login():
            page = item.browser.get(reverse("admin:delivery_control"))
            answer = item.browser.post(
                reverse("admin:delivery_control"),
                {"action": "preview_resume", "reason": "Go on"},
                HTTP_X_CSRFTOKEN=item.browser.cookies["pk_admin_csrf"].value,
                HTTP_ACCEPT="text/html",
            )
        assert (page.status_code, answer.status_code) == (200, 409)
        text = " ".join(unescape(strip_tags(page.content.decode())).split())
        refused = " ".join(unescape(strip_tags(answer.content.decode())).split())
        assert "uncertain delivery" not in text
        for words in ("still being prepared.", "up to 10 minutes."):
            # Under Overdue report emails and beside the button; the refusal adds
            # its notice.
            assert (text.count(words), refused.count(words)) == (2, 3)
        return text, page.content.decode()

    with campaign_clock(due):
        prepare_due()
        unsure = [
            submit(row.outbox, Status.UNKNOWN) for row in latest_recipients().values()
        ]
        for message in unsure:
            settle(item, message, "resend")
        by_the_mail_service(unsure)
        control(item, "pause")
        accepted_sender_check(item, monkeypatch, tmp_path)
        control(item, "resume")
        prepare_due()
        control(item, "pause")
        accepted_sender_check(item, monkeypatch, tmp_path)
        text, html = said()
        assert "settled." in text and "look for a failed report" not in text
        link = (
            reverse("admin:delivery", args=[unsure[0].pk])
            if len(unsure) == 1
            else reverse("admin:deliveries")
        )
        assert f'<a href="{link}">' in html

        for message in unsure:
            message.refresh_from_db()
            settle(item, message, "count_unsent")
        text, _ = said()
        assert "settled." not in text and "look for a failed report" in text
