"""An email whose every address bounced, against real rows (#3743).

A Production campaign sends its invitation, an Administrator reports that it
bounced, and the pages' read (``delivery_reach.refusal_unreached``, under the
web login's exact grants) says that no address has it and what comes next, as
planning then does: a reminder due while the address is set aside is skipped,
one due after the correction goes to the new address, and the invitation is
never sent again. An address reported on one email is in doubt for the
Family's other emails to it, whichever of them staff reported.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.schedule_models import (
    RestoreDeliveryHold,
    ScheduleDefinition,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.delivery_admin import (
    clear_recipient_refusal,
    report_recipient_bounce,
)
from parishkit.stewardship.jobs.delivery_reach import refusal_unreached
from parishkit.stewardship.jobs.delivery_states import DeliveryAction
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.source.snapshot_models import SourceCurrent

from . import response_builders
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock
from .outbox_builders import change
from .response_builders import activate_response_service
from .task_logins import task_login
from .test_bounce_report_postgresql import delivered
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    families,
    plan,
    prepare_all,
    send_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import (  # noqa: F401
    INSIDE,
    OUTSIDE,
    invited,
    reminders,
)
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_outbox_postgresql import submit
from .test_policy_postgresql import user
from .test_recipient_suppressions_postgresql import email, refresh
from .test_reminder_workgroup_postgresql import NAME, record, set_workgroup

pytestmark = pytest.mark.django_db(transaction=True)

ADDRESS = "valid@example.org"
CORRECTED = "corrected@example.org"


def report(harness, principal, message_id, address=ADDRESS):
    """An Administrator reports that the email bounced at ``address``."""
    with task_login(ServiceRole.WEB, exact=True):
        return report_recipient_bounce(
            harness.service.store,
            principal.pk,
            message_id=message_id,
            address=address,
            command_id=uuid4(),
            note="Mailbox not found.",
            observed=True,
        )


def clear(harness, principal, refusal):
    """An Administrator clears the refusal after checking the mailbox."""
    current = SourceCurrent.objects.get()
    with task_login(ServiceRole.WEB, exact=True):
        clear_recipient_refusal(
            harness.service.store,
            principal.pk,
            refusal_id=refusal.pk,
            command_id=uuid4(),
            source_snapshot_id=current.snapshot_id,
            source_generation=current.generation,
            note="The mailbox works.",
            verified=True,
        )


def read(message_id, principal):
    """The pages' answer, under the web login's exact grants."""
    with task_login(ServiceRole.WEB, exact=True):
        return refusal_unreached(message_id, principal.pk)


def family_one():
    """Family 1 of the current campaign."""
    return FamilyCampaign.objects.get(family_duid=1)


def invitations():
    """Family 1's invitations."""
    return OutboxMessage.objects.filter(purpose="initial", family=family_one())


def send_reminder(harness, path, due_at):
    """Send the reminder to every Family; Family 1's email."""
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    reminder = OutboxMessage.objects.get(purpose="reminder", family=family_one())
    assert reminder.state == "delivered"
    return reminder


def correct(harness):
    """A refresh brings Family 1's address, changed in ParishSoft."""
    data = response_builders.response_source()
    data.members[3]["emailAddress"] = CORRECTED
    refresh(harness, data)
    assert family_one().email_deliverable


@pytest.fixture
def bounced(invited):  # noqa: F811
    """Family 1's delivered invitation, reported bounced at its only address,
    with one reminder still to come."""
    harness, path, _provider, due_at = invited
    principal = user("admin@example.org")
    message = invitations().get()
    assert read(message.pk, principal) is None
    refusal = report(harness, principal, message.pk)
    return harness, path, principal, message, refusal, due_at


def test_a_skipped_reminder_still_waits_for_an_address(bounced):
    """The read follows planning: skipped in the two hours before its time, the
    reminder is made again once an address works (#4056)."""
    _harness, _path, principal, message, _refusal, due_at = bounced
    with campaign_clock(due_at - OUTSIDE):
        answer = read(message.pk, principal)
    assert (answer["has"], answer["doubted"]) == ("none", False)
    found = answer["next"]
    assert (found["state"], found["at"]) == ("reminder", due_at)
    assert not found["deliverable"] and found["needs_code"]
    with campaign_clock(due_at - INSIDE):
        assert read(message.pk, principal)["next"]["state"] == "reminder"
        plan()
        skipped = reminders().get(target=f"family:{message.family_id}")
        assert (skipped.state, skipped.reason) == (
            "skipped",
            "no_deliverable_recipient",
        )
        assert read(message.pk, principal)["next"]["state"] == "reminder"
    with campaign_clock(due_at):
        assert read(message.pk, principal)["next"]["state"] == "due"


def test_clearing_brings_the_reminder_but_never_the_invitation(bounced):
    """Cleared without a correction: the address counts again, the email is
    still not there unless the report was wrong, and planning makes no new
    invitation."""
    harness, _path, principal, message, refusal, due_at = bounced
    clear(harness, principal, refusal)
    with campaign_clock(due_at - OUTSIDE):
        plan()
        answer = read(message.pk, principal)
    assert (answer["has"], answer["doubted"]) == ("none", True)
    assert (answer["next"]["state"], answer["next"]["at"]) == ("reminder", due_at)
    assert answer["next"]["deliverable"]
    assert invitations().count() == 1


def test_a_corrected_address_gets_the_reminder_and_not_the_invitation(bounced):
    """A refresh brings the correction: no address has the invitation yet,
    the reminder goes to the new one, and then nothing more is needed."""
    harness, path, principal, message, _refusal, due_at = bounced
    correct(harness)
    with campaign_clock(due_at - OUTSIDE):
        plan()
        answer = read(message.pk, principal)
    assert (answer["has"], answer["doubted"]) == ("none", False)
    assert answer["next"]["state"] == "reminder" and answer["next"]["deliverable"]
    assert invitations().count() == 1
    reminder = send_reminder(harness, path, due_at)
    with campaign_clock(due_at):
        answer = read(message.pk, principal)
    assert reminder.render.routed_recipients == [CORRECTED]
    assert (answer["next"]["state"], answer["next"]["at"]) == (
        "later",
        reminder.finished_at,
    )
    assert not answer["next"]["needs_code"]
    assert invitations().count() == 1


@pytest.mark.parametrize("reported", ["initial", "reminder"])
def test_a_bounce_reported_after_a_reminder_counts_for_both(
    invited,  # noqa: F811
    reported,
):
    """The invitation and a reminder both went to the bad address before staff
    reported it, on one of them only: neither page says that the other email
    reached the Family, and each says to give the code."""
    harness, path, _provider, due_at = invited
    principal = user("admin@example.org")
    messages = {
        "initial": invitations().get(),
        "reminder": send_reminder(harness, path, due_at),
    }
    assert messages["reminder"].render.routed_recipients == [ADDRESS]
    report(harness, principal, messages[reported].pk)
    for purpose, message in messages.items():
        with campaign_clock(due_at):
            answer = read(message.pk, principal)
        assert answer["has"] == ("none" if purpose == reported else "doubt")
        assert answer["next"]["state"] == "none"
        assert answer["next"]["earlier"] is None
        assert answer["next"]["needs_code"]


def test_a_reminder_after_a_clearance_reached_the_family(bounced):
    """The mailbox was checked and cleared before the reminder went out, so
    the old report does not speak against the reminder."""
    harness, path, principal, message, refusal, due_at = bounced
    clear(harness, principal, refusal)
    reminder = send_reminder(harness, path, due_at)
    with campaign_clock(due_at):
        answer = read(message.pk, principal)["next"]
        assert read(reminder.pk, principal) is None
    assert (answer["state"], answer["at"]) == ("later", reminder.finished_at)
    assert not answer["needs_code"]


def test_a_bounced_reminder_after_an_invitation_that_arrived(invited):  # noqa: F811
    """The address changed in ParishSoft after the invitation arrived, and
    the reminder bounced at the new one: the Family has its code already."""
    harness, path, _provider, due_at = invited
    principal = user("admin@example.org")
    invitation = invitations().get()
    correct(harness)
    reminder = send_reminder(harness, path, due_at)
    assert reminder.render.routed_recipients == [CORRECTED]
    report(harness, principal, reminder.pk, CORRECTED)
    with campaign_clock(due_at):
        answer = read(reminder.pk, principal)
    assert (answer["has"], answer["next"]["state"]) == ("none", "none")
    assert answer["next"]["earlier"] == invitation.finished_at
    assert not answer["next"]["needs_code"]


def test_an_unsettled_email_promises_no_reminder(bounced):
    """Dispatch holds every email of a Family with one not sure it arrived,
    so the page names that email and not the reminder's time."""
    harness, _path, principal, message, _refusal, due_at = bounced
    correct(harness)
    with campaign_clock(due_at - OUTSIDE):
        assert read(message.pk, principal)["next"]["state"] == "reminder"
    status = submit(email(harness, address=CORRECTED))
    change(status, DeliveryAction.MARK_UNKNOWN)
    with campaign_clock(due_at - OUTSIDE):
        answer = read(message.pk, principal)["next"]
    assert (answer["state"], answer["unsettled"]) == ("unsure", status.message_id)
    assert answer["at"] is None and answer["needs_code"]


def test_a_reminder_held_since_a_restore_waits_for_a_decision(bounced):
    """An undecided hold is no promise, but not the end either: an
    Administrator can still send the reminder from Held emails."""
    _harness, _path, principal, message, _refusal, due_at = bounced
    with unguarded():
        RestoreDeliveryHold.objects.create(
            restore_id=uuid4(),
            definition=ScheduleDefinition.objects.get(kind="reminder"),
            mode="production",
            target=f"family:{message.family_id}",
            slot="once",
            backup_at=due_at,
            window_start=due_at,
            window_end=due_at,
            discovery="inventory",
            actor_id=principal.pk,
            correlation_id=uuid4(),
        )
    with campaign_clock(due_at - OUTSIDE):
        answer = read(message.pk, principal)["next"]
    assert (answer["state"], answer["at"]) == ("held", None)
    assert answer["needs_code"]


def test_an_answer_the_campaigns_end_and_the_workgroup_end_the_reminders(bounced):
    """No reminder goes to a Family that answered, after the campaign's end,
    or to one in the No-reminders WorkGroup."""
    harness, _path, principal, message, _refusal, due_at = bounced
    harness.campaign.refresh_from_db()
    with campaign_clock(harness.campaign.active_configuration.ends_at):
        assert read(message.pk, principal)["next"]["state"] == "closed"
    set_workgroup(harness, NAME)
    record(NAME, {1})
    with campaign_clock(due_at - timedelta(days=1)):
        assert read(message.pk, principal)["next"]["state"] == "none"
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_family_campaign SET effective_submission_id=%s "
            "WHERE id=%s",
            [uuid4(), message.family_id],
        )
    with campaign_clock(due_at - timedelta(days=1)):
        answer = read(message.pk, principal)["next"]
    assert answer["state"] == "answered" and not answer["needs_code"]


def test_one_of_two_addresses_then_both(response_service):
    """While one address has the email nothing new is said; once both
    bounced, nobody has it."""
    harness = activate_response_service(response_service)
    principal = user("admin@example.org")
    both = ("other@example.org", ADDRESS)
    status = delivered(harness, intended=both, routed=both)
    report(harness, principal, status.message_id, both[0])
    assert read(status.message_id, principal) is None
    report(harness, principal, status.message_id, both[1])
    assert read(status.message_id, principal)["has"] == "none"


def test_the_pages_say_so_before_and_after_clearing(response_service, google):
    """The email's page and the refused address's page, as the web serves
    them: neither says that another address has the email, and clearing the
    report does not turn the email back into one with nothing left to do."""
    harness = activate_response_service(response_service)
    principal = user("admin@example.org")
    status = delivered(harness)
    refusal = report(harness, principal, status.message_id)
    browser, _ = signed_in()
    email = f"/admin/mail/sent/{status.message_id}/"
    for cleared in (False, True):
        if cleared:
            clear(harness, principal, refusal)
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = browser.get(email)
            address = browser.get(f"/admin/mail/refusals/{refusal.pk}/")
        assert page.status_code == address.status_code == 200
        assert b"No address has this email" in page.content
        assert b"The other addresses have this email" not in page.content
        assert b"Nothing is left to do." not in page.content
        assert (b"If a bounce was reported in error" in page.content) is cleared
        assert b"clearing does not send it again." in address.content
        assert b"another Member of the Family already" not in address.content
