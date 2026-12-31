"""A follow-up to a second address ends once its email is moot (#4136).

The mail service takes a Production invitation or reminder for one of a
Family's two addresses and refuses the other for now, so the real follow-up
(#806) tries that address again later. Before each try it asks what planning
and dispatch ask about an email not sent yet: whether an Administrator stopped
the send, whether the Family has answered (online or on paper), and, for a
reminder only, whether the Family is in the No-reminders WorkGroup. Each ends
the follow-up unsent with its own reason, which the email's page says in
words. The address that took the email keeps it, and a Family to which none of
this applies still gets its second address tried.

When these tries are all that a send has left, Stop this send on the Mail queue
still ends them (#4139).
"""

from dataclasses import replace
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.delivery_control_models import FamilySendStop
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import address_retry, family_mail_delivery_tasks
from parishkit.stewardship.jobs.address_retry_models import AddressRetry
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from ..content_factory import content
from . import response_builders
from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .campaign_builders import campaign_clock, change, close_campaign
from .response_builders import response_source
from .task_logins import task_login
from .test_address_retry_postgresql import (
    ADDRESSES,
    GATES,
    follow_up_owner,
    never_sends,
    partly_accepted,
    replica,
    run_follow_up,
)
from .test_family_closing_postgresql import ends_at
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    families,
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import invited  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import (
    invitation,
    made_at,
    rest_on_page,
    send_everything,
)
from .test_family_send_stop_carry_postgresql import apply, email_change
from .test_family_send_stop_postgresql import (
    PAGE,
    assert_stopped,
    post,
    production,
    stop,
    token_of,
)
from .test_open_form_postgresql import open_form, redeem
from .test_recipient_suppressions_postgresql import refresh
from .test_reminder_workgroup_postgresql import NAME, record, set_workgroup
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)

TRIED_NO_MORE = "refused for now; not tried again because "
WORDS = {
    "family_responded": TRIED_NO_MORE + "the Family has answered",
    "workgroup_excluded": TRIED_NO_MORE + "the Family is in the No-reminders WorkGroup",
    "send_stopped": TRIED_NO_MORE + "the send was stopped",
    "campaign_closed": TRIED_NO_MORE + "the campaign has closed",
}


def answers(sent):
    """The Family submits the form itself."""
    form, given = form_and_answers(sent.harness)
    assert submit(sent.harness, form, given).submission.entered_by_id is None


def answers_on_paper(sent):
    """Staff enter the Family's paper form with Open form."""
    family = FamilyCampaign.objects.get(family_duid=1)
    redeemed = redeem(sent.browser, open_form(sent.browser, family.pk)[1])
    staff = replace(sent.harness, request=redeemed.wsgi_request)
    form, given = form_and_answers(staff)
    assert submit(staff, form, given).submission.entered_by_id is not None


def answers_while_paused(sent):
    """The Family submits the form, and mail is paused."""
    answers(sent)
    replica(GATES["paused"][0])


def joins_workgroup(sent):
    """A refresh finds the Family in the No-reminders WorkGroup."""
    record(NAME, {1})


def send_stops(sent):
    """An Administrator stops the schedule's current send."""
    stop(
        sent.harness.campaign,
        definition=ScheduleDefinition.objects.get(pk=sent.definition.pk),
    )


def text_changes(sent):
    """An Administrator changes the email's text: the schedule's new revision."""
    values = sent.definition.current_revision.values
    email = content(
        str(sent.harness.campaign.pk),
        kind="email",
        slot=sent.definition.kind,
        subject=values["subject"],
        html="<p>Changed {{ family_name }}: {{ family_code }} {{ family_url }}</p>",
        text="Changed {{ family_name }}: {{ family_code }} {{ family_url }}",
    )
    patch = [
        {"operation": "add", "section": "content", **email},
        {
            "operation": "update",
            "section": "schedules",
            "id": str(sent.definition.pk),
            "values": {"template_version": email["id"]},
        },
    ]
    store = sent.harness.service.store
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    now = ScheduleDefinition.objects.get(pk=sent.definition.pk)
    assert now.current_revision_id != sent.definition.current_revision_id


def text_changes_then_send_stops(sent):
    """The changed text is wrong too: the stop names the new revision."""
    text_changes(sent)
    send_stops(sent)


def nothing(sent):
    """Nothing changes."""


def partly(value, settings, mail, **kwargs):
    """The mail service refuses the second address of an email to two."""
    count = len(mail.recipients)
    return FamilyDeliveryResult(
        Status.ACCEPTED, count, transient=(1,) if count == 2 else ()
    )


def two_addresses(harness, source=None):
    """A refresh gives Family 1 both ADDRESSES. ``source`` is the refresh's
    data, by default without the EXTRA Families, who then leave."""
    source = source or response_source()
    source.members[3]["emailAddress"] = "; ".join(ADDRESSES)
    refresh(harness, source)


@pytest.fixture
def reminded(request, invited, auth_service, google, monkeypatch):  # noqa: F811
    """A reminder one address of Family 1 took and the other refused for now.

    With the parameter "one", the other Families' emails still wait."""
    harness, path, _, due = invited
    with campaign_clock(due - timedelta(hours=3)):
        set_workgroup(harness, NAME)
        others = getattr(request, "param", None) == "one"
        two_addresses(harness, response_builders.response_source() if others else None)
        record(NAME, set())
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", partly)
    monkeypatch.setattr(address_retry, "RECIPIENT_RETRY_SECONDS", (1, 1, 1, 1))
    with campaign_clock(due):
        plan()
        prepare_all(harness)
        if others:
            mine = OutboxMessage.objects.get(purpose="reminder", family__family_duid=1)
            single(harness, path, mine.task_id)
        else:
            send_all(harness, path)
        browser, _ = signed_in()
        retry = AddressRetry.objects.get()
        assert retry.message.purpose == "reminder"
        assert retry.message.state == "delivered"
        yield SimpleNamespace(
            harness=harness,
            path=path,
            retry=retry,
            browser=browser,
            definition=ScheduleDefinition.objects.get(kind="reminder"),
        )


@pytest.fixture
def first_sent(dispatch_worker, google, monkeypatch):  # noqa: F811
    """An invitation one address took and the other refused for now."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        harness, path, _, _ = partly_accepted(dispatch_worker, monkeypatch)
        set_workgroup(harness, NAME)
        record(NAME, set())
        browser, _ = signed_in()
        yield SimpleNamespace(
            harness=harness,
            path=path,
            retry=AddressRetry.objects.get(),
            browser=browser,
            definition=ScheduleDefinition.objects.get(),
        )


def followed_up(sent, monkeypatch, reason):
    """Run the follow-up; it sends to the second address, or ends for ``reason``.

    Either way the first address keeps the email, and the email's page says
    what became of the second.
    """
    mails = []
    if reason is None:

        def provider(value, settings, mail, **kwargs):
            """Take it."""
            mails.append(mail.recipients)
            return FamilyDeliveryResult(Status.ACCEPTED, len(mail.recipients))

        monkeypatch.setattr(address_retry, "submit_family", provider)
    else:
        never_sends(monkeypatch)
    retry = run_follow_up(follow_up_owner(sent.harness, sent.path), sent.retry)
    task = TaskRun.objects.get(pk=retry.task_id)
    if reason is None:
        assert mails == [(ADDRESSES[1],)]
        assert (retry.state, retry.reason) == ("finished", "")
        assert task.state == "succeeded"
    else:
        assert (retry.state, retry.reason) == ("cancelled", reason)
        assert retry.attempt == 0 and retry.sealed_substitutions is None
        assert task.state == "cancelled"
    retry.message.refresh_from_db()
    assert retry.message.state == "delivered"
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page = sent.browser.get(f"/admin/mail/sent/{retry.message_id}/")
    html = " ".join(page.content.decode().split())
    second = "delivered" if reason is None else WORDS[reason]
    assert f"{ADDRESSES[0]} (delivered), {ADDRESSES[1]} ({second})</p>" in html


@pytest.mark.parametrize(
    ("then", "reason"),
    [
        (nothing, None),
        (answers, "family_responded"),
        (answers_on_paper, "family_responded"),
        (answers_while_paused, "family_responded"),
        (joins_workgroup, "workgroup_excluded"),
        (send_stops, "send_stopped"),
        (text_changes, None),
        (text_changes_then_send_stops, "send_stopped"),
    ],
)
def test_a_reminders_follow_up(reminded, monkeypatch, then, reason):
    """It goes to the second address, unless the reminder is moot by then."""
    then(reminded)
    followed_up(reminded, monkeypatch, reason)


@pytest.mark.parametrize(
    ("then", "reason"),
    [
        (joins_workgroup, None),
        (answers, "family_responded"),
        (send_stops, "send_stopped"),
    ],
)
def test_an_invitations_follow_up(first_sent, monkeypatch, then, reason):
    """The No-reminders WorkGroup stops no invitation; the others end it."""
    then(first_sent)
    followed_up(first_sent, monkeypatch, reason)


@pytest.mark.parametrize(
    ("then", "reason"),
    [
        (answers, "family_responded"),
        (joins_workgroup, "workgroup_excluded"),
        (send_stops, "send_stopped"),
    ],
)
def test_what_arrives_between_the_look_and_the_send_counts(
    reminded, monkeypatch, then, reason
):
    """The follow-up looks again in the transaction that commits the send:
    it sends nothing, and its next turn ends it for the reason."""
    read, defer, arrived = address_retry.read_private, address_retry._defer, []

    def between(path):
        """The key is read after the first look, before the second."""
        if not arrived:
            arrived.append(then)
            with connection.cursor() as cursor:
                cursor.execute("RESET SESSION AUTHORIZATION")
                then(reminded)
                cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch")
        return read(path)

    monkeypatch.setattr(address_retry, "read_private", between)
    monkeypatch.setattr(address_retry, "_defer", lambda task, _: defer(task, 1))
    never_sends(monkeypatch)
    owner = follow_up_owner(reminded.harness, reminded.path)
    retry = run_follow_up(owner, reminded.retry)
    assert arrived and (retry.state, retry.attempt) == ("waiting", 0)
    followed_up(reminded, monkeypatch, reason)


@pytest.mark.parametrize("corrected", [False, True])
def test_a_stop_from_before_send_to_the_rest_does_not_count(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
    corrected,
):
    """The invitation is stopped before it goes out, its text corrected or
    not (the stop is then carried to the new revision), and sent to the rest.
    That email's second address is refused for now, and is still tried."""
    harness, path = families
    harness = production(harness)
    browser, _ = signed_in()
    due = invitation().current_revision.due_at
    monkeypatch.setattr(address_retry, "RECIPIENT_RETRY_SECONDS", (1, 1, 1, 1))
    with campaign_clock(due):
        two_addresses(harness)
        plan()
        prepare_all(harness)
        first = OutboxMessage.objects.get(family__family_duid=1)
        stop(harness.campaign)
        for message in OutboxMessage.objects.filter(purpose="initial"):
            single(harness, path, message.task_id)
        assert_stopped(first)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", partly)
    later = due + timedelta(hours=1)
    with campaign_clock(later):
        if corrected:
            apply(harness, email_change(harness))
        assert rest_on_page(harness, browser) >= 1
    made_at(invitation(), later)
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(harness, path)
        retry = AddressRetry.objects.get()
        assert retry.message_id != first.pk
        sent = SimpleNamespace(harness=harness, path=path, retry=retry, browser=browser)
        followed_up(sent, monkeypatch, None)


OFFER = 'value="stop_preview"'
TRYING = "is still being tried at an address that refused it for now."
COUNTED = (
    "Still being tried at an address that refused it for now: 1 email. That address "
    "doesn't get it, unless a try is under way at this moment."
)


def emailed():
    """How many reminder emails were made."""
    return OutboxMessage.objects.filter(purpose="reminder").count()


def mail_queue(sent, **fields):
    """The Mail queue as the web login serves it, or its answer to a step."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        answer = post(sent.browser, **fields) if fields else sent.browser.get(PAGE)
    return answer.status_code, " ".join(answer.content.decode().split()), answer


@pytest.mark.parametrize("then", [nothing, text_changes])
def test_the_last_tries_alone_can_be_stopped(reminded, monkeypatch, then):
    """Every email went out, and only Family 1's second address is still tried.
    Stop this send is offered, counts it and ends it, also once the text was
    corrected, when the stop names the schedule's new version."""
    then(reminded)
    current = ScheduleDefinition.objects.get(pk=reminded.definition.pk)
    status, page, _ = mail_queue(reminded)
    assert status == 200 and OFFER in page
    assert f"1 email {TRYING}" in page
    assert "Reminder email, finished" in page and f"{emailed()} sent, 0 failed" in page
    status, preview, answer = mail_queue(reminded, action="stop_preview")
    assert status == 200
    assert COUNTED in preview
    assert "Cancelled now: 0 emails" in preview
    status, done, _ = mail_queue(
        reminded, action="stop_confirm", token=token_of(answer)
    )
    assert status == 200 and "data-stop-done" in done
    assert "Addresses that refused an email for now aren't tried again." in done
    recorded = FamilySendStop.objects.get()
    assert recorded.revision_id == current.current_revision_id
    assert recorded.impact["skipped"] == 0 and "retrying" not in recorded.impact
    # The try ends at its next turn; until then nothing is left to stop.
    status, page, _ = mail_queue(reminded)
    assert OFFER not in page and "data-send-stopped" in page
    assert f"{emailed()} sent, 0 failed" in page
    assert TRYING not in page
    assert mail_queue(reminded, action="stop_preview")[0] == 409
    followed_up(reminded, monkeypatch, "send_stopped")


def test_the_close_ends_the_last_tries_and_the_panel_says_so(reminded, monkeypatch):
    """Up to the campaign's end the second address is still tried. From then on the
    panel says that it isn't (#4439), as its next turn shows. What a stop may end
    doesn't change."""
    ended = (
        "1 email isn't tried again at the address that refused it for now, "
        "because the campaign has closed."
    )

    def panel():
        """The Mail queue's words, with the stop still offered."""
        status, page, _ = mail_queue(reminded)
        assert status == 200 and OFFER in page
        return unescape(page)

    def stop_preview():
        """The words of Stop this send's preview."""
        status, page, _ = mail_queue(reminded, action="stop_preview")
        assert status == 200
        return unescape(page)

    def second():
        """What the email's own page says after its second address."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = reminded.browser.get(
                f"/admin/mail/sent/{reminded.retry.message_id}/"
            )
        html = " ".join(page.content.decode().split())
        return html.split(f"{ADDRESSES[1]} (", 1)[1].split(")", 1)[0]

    end = ends_at(reminded.harness)
    with campaign_clock(end - timedelta(minutes=1)):
        page = panel()
        assert f"1 email {TRYING}" in page and ended not in page
        assert COUNTED in stop_preview()
        assert second() == "refused for now, trying again"
    with campaign_clock(end):
        page = panel()
        assert ended in page
        assert TRYING not in page and "To end that" not in page
        page = stop_preview()
        assert (
            "Not tried again at an address that refused it for now, because the "
            "campaign has closed: 1 email." in page
        )
        assert "Still being tried" not in page
        assert second() == WORDS["campaign_closed"]
    close_campaign(reminded.harness.campaign, uuid4())
    with campaign_clock(end + timedelta(minutes=6)):
        page = panel()
        assert ended in page and TRYING not in page
        assert "Still being tried" not in stop_preview()
        assert second() == WORDS["campaign_closed"]
        followed_up(reminded, monkeypatch, "campaign_closed")
        assert "data-send-retrying" not in mail_queue(reminded)[1]


def test_tries_that_end_by_themselves_leave_nothing_to_stop(reminded, monkeypatch):
    """The second address takes the email while the preview is open: the stop is
    refused, records nothing, and is offered no more."""
    status, _, answer = mail_queue(reminded, action="stop_preview")
    assert status == 200
    followed_up(reminded, monkeypatch, None)
    status, page, _ = mail_queue(
        reminded, action="stop_confirm", token=token_of(answer)
    )
    assert status == 409 and "it finished" in page
    assert OFFER not in page and TRYING not in page
    assert not FamilySendStop.objects.exists()
    assert mail_queue(reminded, action="stop_preview")[0] == 409


@pytest.mark.parametrize("reminded", ["one"], indirect=True)
def test_a_stop_counts_the_tries_beside_the_emails_left(reminded, monkeypatch):
    """The other Families' emails still wait: the preview counts both. Sent to
    the rest, the new send has only the old, already stopped try beside it, so
    it can't be stopped once it is over."""
    others = emailed() - 1
    assert others > 1
    status, preview, answer = mail_queue(reminded, action="stop_preview")
    assert status == 200 and f"Cancelled now: {others} emails" in preview
    assert COUNTED in preview
    assert mail_queue(reminded, action="stop_confirm", token=token_of(answer))[0] == 200
    assert FamilySendStop.objects.get().impact["skipped"] == others
    due = reminded.definition.current_revision.due_at
    later = due + timedelta(hours=1)
    with campaign_clock(later):
        assert rest_on_page(reminded.harness, reminded.browser) == others
    made_at(reminded.definition, later)
    with campaign_clock(later + timedelta(minutes=1)):
        send_everything(reminded.harness, reminded.path)
        assert (
            OutboxMessage.objects.filter(purpose="reminder", state="delivered").count()
            == others + 1
        )
        reminded.retry.refresh_from_db()
        assert reminded.retry.state == "waiting"
        status, page, _ = mail_queue(reminded)
        assert status == 200 and OFFER not in page
        followed_up(reminded, monkeypatch, "send_stopped")
