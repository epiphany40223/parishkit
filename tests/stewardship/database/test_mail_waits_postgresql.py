"""A waiting Family email says what dispatch waits for, on real rows (#3734).

Each case puts an email in one held state, asks mail dispatch's own decision
under its locks, and reads the pages as the web login: the reason must be the
same one, since both run the same code (``jobs.hold_facts``).
"""

import re
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import hold_facts
from parishkit.stewardship.jobs.delivery_reads import read_detail, with_waits
from parishkit.stewardship.jobs.delivery_states import DeliveryAction
from parishkit.stewardship.jobs.family_mail_dispatch import (
    FamilyDeliveryHeld,
    bound_dispatch,
    disposition,
)
from parishkit.stewardship.jobs.mail_holds import Hold
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.storage import _status

from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock, complete_empty_catchup
from .outbox_builders import change as change_outbox
from .response_builders import activate_response_service, login, response_source
from .task_logins import task_login
from .test_delivery_reach_postgresql import clear
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_test_postgresql import (
    family_test,  # noqa: F401
    go_live_gate,
    prepare_tests,
    request_tickets,
)
from .test_outbox_boundaries_postgresql import control
from .test_outbox_postgresql import submit
from .test_policy_postgresql import user
from .test_receipt_dispatch_postgresql import receipt
from .test_recipient_suppressions_postgresql import email, refresh, refused, remember
from .test_restore_review_delivery_postgresql import held_reminder, prepared
from .test_sent_mail_postgresql import sent_mail

pytestmark = pytest.mark.django_db(transaction=True)


def write(sql, *values):
    """Make a state that only a race or another owner's work makes."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(sql, values)


def dispatched(message):
    """The reason mail dispatch holds the email for, as its own login reads it
    under its locks; "sent" when it would go out now."""
    with (
        task_login(ServiceRole.MAIL_DISPATCH, exact=True),
        work_transaction(),
    ):
        row = bound_dispatch(_status(TaskRun.objects.get(pk=message.task_id)))
        try:
            found = disposition(row)
        except FamilyDeliveryHeld as error:
            return error.reason
    return {"delivery_paused": Hold.PAUSED, None: "sent"}[found]


def waits(message):
    """The reason its page gives, or None, read as the web login; the same as
    the list's."""
    with task_login(ServiceRole.WEB, exact=True):
        page = read_detail(message.pk, QueryDict())
        (row,) = with_waits([page["delivery"]])
    assert row["wait"] == page["wait"]
    return page["wait"]


def held(message, reason):
    """Dispatch and the pages agree on ``reason``; return what the pages say."""
    assert dispatched(message) == reason
    found = waits(message)
    assert found["reason"] == reason
    return found


@pytest.fixture
def confirmation(live_response_service):
    """A Production confirmation that nothing holds."""
    message = receipt(live_response_service, production=True)
    assert dispatched(message) == "sent" and waits(message) is None
    return message


def test_a_confirmation_waits_for_an_uncertain_email(
    live_response_service,
    confirmation,
    google,
):
    """It names and links the oldest one, on its page and in the list, while
    one being handed over is only a normal wait."""
    other = submit(email(live_response_service))
    assert not held(confirmation, Hold.SENDING)["attention"]
    change_outbox(other, DeliveryAction.MARK_UNKNOWN)
    found = held(confirmation, Hold.UNSETTLED)
    assert found["attention"] and found["other"]["id"] == other.message_id
    link = f"/admin/mail/sent/{other.message_id}/"
    assert found["href"] == link
    admin, _ = signed_in()
    status, html = sent_mail(admin, state="still_sending", mode="production")
    assert status == 200
    (cell,) = re.findall(r'data-wait="unsettled">(.*?)</span>', html)
    assert f'<a href="{link}">' in cell and "Warning:" in cell
    # The email that needs a person is the uncertain one.
    _, html = sent_mail(admin, state="needs_attention", mode="production")
    assert link in html and str(confirmation.pk) not in html


@pytest.mark.parametrize(
    ("member", "reason"),
    [
        ({"emailAddress": ""}, Hold.NO_ADDRESS),
        ({"memberStatus": "Inactive"}, Hold.LEFT),
    ],
)
def test_a_refresh_can_leave_a_confirmation_without_an_address(
    live_response_service, confirmation, member, reason
):
    """ParishSoft lost the address or the head: the confirmation waits, and
    goes out once a refresh brings either back."""
    data = response_source()
    data.members[3].update(member)
    refresh(live_response_service, data)
    assert held(confirmation, reason)["attention"]
    refresh(live_response_service, response_source())
    assert dispatched(confirmation) == "sent" and waits(confirmation) is None


def test_a_confirmation_goes_out_once_its_refused_address_is_cleared(
    live_response_service, confirmation
):
    """The mail service refused the Family's only address; Clear is enough."""
    refusal = remember(refused(live_response_service))
    found = held(confirmation, Hold.REFUSED)
    assert found["attention"] and found["href"].endswith("?duid=1")
    clear(live_response_service, user("admin@example.org"), refusal)
    assert dispatched(confirmation) == "sent" and waits(confirmation) is None


def test_reasons_that_cannot_be_read_take_no_page_down(
    live_response_service, confirmation, google, monkeypatch, caplog
):
    """A failed statement costs the hint alone: the list and the email's page
    still open, in the transaction it failed in, and the log says so."""
    change_outbox(submit(email(live_response_service)), DeliveryAction.MARK_UNKNOWN)
    admin, _ = signed_in()

    def shown():
        """Whether the list, and the email's page, say what it waits for."""
        status, html = sent_mail(admin, state="still_sending", mode="production")
        assert status == 200 and str(confirmation.pk) in html
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = admin.get(f"/admin/mail/sent/{confirmation.pk}/")
        assert page.status_code == 200
        return "data-wait" in html, 'id="delivery-wait"' in page.content.decode()

    assert shown() == (True, True)

    def broken(message_ids):
        """As a time limit or a refused read ends a statement."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(hold_facts, "read_waits", broken)
    caplog.clear()
    assert shown() == (False, False)
    assert "task_failed" in caplog.text


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("UPDATE stewardship_campaign_credentials SET population_dirty=true", "source"),
        ("UPDATE stewardship_campaign_credentials SET go_live_gate=true", "campaign"),
    ],
)
def test_a_confirmation_waits_for_its_family_and_campaign(confirmation, sql, reason):
    """A refresh being applied and other campaign work."""
    write(sql)
    held(confirmation, Hold(reason))


def test_a_paused_confirmation_still_names_an_uncertain_email(
    live_response_service, confirmation
):
    """A pause holds it; an uncertain email of the Family is named as well,
    since a person can settle it now."""
    other = submit(email(live_response_service))
    control(live_response_service.campaign, "pause")
    held(confirmation, Hold.PAUSED)
    change_outbox(other, DeliveryAction.MARK_UNKNOWN)
    assert dispatched(confirmation) == Hold.PAUSED
    assert waits(confirmation)["other"]["id"] == other.message_id


def test_an_invitation_waits_for_going_live_and_for_other_emails(
    family_mail,  # noqa: F811
):
    """The scheduled emails' own decision: go-live's preparation of mail
    already due, then another email, then its own time."""
    harness = activate_response_service(family_mail)
    complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        assert dispatched(message) == "sent" and waits(message) is None
        with CaptureQueriesContext(connection) as queries:
            with_waits([dict(id=message.pk, shown_state="pending", purpose="initial")])
        # Fifteen reads, and the savepoint or transaction around them.
        assert len(queries) <= 17
        write(
            "UPDATE stewardship_outbox_message"
            " SET not_before=clock_timestamp() + interval '1 hour' WHERE id=%s",
            message.pk,
        )
        assert not held(message, Hold.NOT_DUE)["text"]
        other = submit(email(harness))
        held(message, Hold.SENDING)
        change_outbox(other, DeliveryAction.MARK_UNKNOWN)
        assert held(message, Hold.UNSETTLED)["other"]["id"] == other.message_id
        write("UPDATE stewardship_activation_catchup SET completed_at=NULL")
        held(message, Hold.PREPARING)


def test_a_testing_invitation_waits_for_the_links(family_mail):  # noqa: F811
    """Each Testing email carries its Family's link."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        assert dispatched(message) == "sent" and waits(message) is None
        write("UPDATE stewardship_campaign SET active_token_generation_id=NULL")
        held(message, Hold.LINKS)


def test_a_chosen_family_test_waits_as_any_family_email(family_test):  # noqa: F811
    """It waits while going live, and for another email to its Family."""
    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    assert dispatched(message) == "sent" and waits(message) is None
    go_live_gate(harness.campaign, True)
    held(message, Hold.CAMPAIGN)
    go_live_gate(harness.campaign, False)
    other = submit(email(harness, mode="testing"))
    held(message, Hold.SENDING)
    change_outbox(other, DeliveryAction.MARK_UNKNOWN)
    assert held(message, Hold.UNSETTLED)["other"]["id"] == other.message_id


def test_a_reminder_waits_for_a_decision_after_a_restore(family_mail):  # noqa: F811
    """Its own hold, still undecided."""
    harness, _, hold, first, _ = held_reminder(
        family_mail, decide_first="resend_authorized"
    )
    with campaign_clock(first.current_revision.due_at + timedelta(hours=1)):
        message = prepared(harness)
        assert waits(message) is None
        write(
            "UPDATE stewardship_restore_delivery_hold SET state='unreviewed'"
            " WHERE id=%s",
            hold.pk,
        )
        held(message, Hold.RESTORE)


def test_the_queries_do_not_grow_with_the_emails(live_response_service, confirmation):
    """A page's waiting emails are judged together, without a lock, and a page
    with none costs nothing."""

    def cost(rows):
        """The statements for these rows."""
        with (
            task_login(ServiceRole.WEB, exact=True),
            CaptureQueriesContext(connection) as queries,
        ):
            found = with_waits(rows)
        statements = [query["sql"] for query in queries]
        assert not [each for each in statements if " FOR " in each.upper()]
        return len(statements), [row["wait"] and row["wait"]["reason"] for row in found]

    more = []
    for _ in range(4):
        # The Family signs in and submits again.
        _, response = login(live_response_service.code)
        again = replace(live_response_service, request=response.wsgi_request)
        more.append(receipt(again, production=True))
    change_outbox(submit(email(live_response_service)), DeliveryAction.MARK_UNKNOWN)
    rows = [
        dict(
            id=each.pk, shown_state="pending", purpose="receipt", family__family_duid=1
        )
        for each in (confirmation, *more)
    ]
    one, reasons = cost(rows[:1])
    assert reasons == ["unsettled"]
    assert cost(rows) == (one, ["unsettled"] * 5)
    assert one <= 12
    assert cost([row | {"shown_state": "delivered"} for row in rows]) == (0, [None] * 5)
    assert OutboxMessage.objects.filter(state="pending").count() == 5
