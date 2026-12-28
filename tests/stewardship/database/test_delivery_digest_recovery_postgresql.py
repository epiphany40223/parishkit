"""Resume preserves per-recipient delivery proof across report replacement.

The reports are report emails (#1786), which replaced the Daily and Weekly
digests: a report shaped as the converted Daily, two Administrators in its
cohort, sent by the real report producer, worker and mail dispatch role.
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from parishkit.stewardship import mail_halt_clear
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.campaigns.delivery_control_models import (
    DeliveryControlCommand,
)
from parishkit.stewardship.campaigns.recovery_coverage import covered_dates
from parishkit.stewardship.campaigns.schedule_models import ScheduleOccurrence
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.reports.report_email_models import ReportEmailRecipient
from parishkit.stewardship.storage import StaleRecordError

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
        with web_login(), pytest.raises(StaleRecordError, match="report preparation"):
            commands.preview_resume(*item.arguments, reason="Too early")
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
            with pytest.raises(StaleRecordError, match="resolved delivery"):
                commands.preview_resume(
                    *item.arguments, reason="Must not resend uncertain mail"
                )
        replacement = OutboxMessage.objects.get(pk=replacement.pk)
        assert replacement.state == "delivery_unknown" and replacement.attempt == 1


def test_an_unsure_report_settled_as_not_sent_frees_the_resume_and_the_halt(
    scheduled,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    """Nobody can tell whether a report arrived (#4118): "It was not sent"
    and No let mail resume and no longer hold a halt, and the resume makes
    the report again. After Yes it would wait: the resume cancels an email
    that was once unknown, which its successor waits on (#1872)."""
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
        with web_login(), pytest.raises(StaleRecordError, match="resolved delivery"):
            commands.preview_resume(*item.arguments, reason="Too early")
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
