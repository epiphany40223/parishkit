"""The last evening: an email refused for now whose next try is after the close (#4426).

Mail dispatch only cancels such an invitation or reminder, hours after the
close. Until then no page may promise another try, nor count the email as one
still to send. A confirmation does go out after the close, so its pages keep
their words. Each email is made, refused and cancelled by the real producers
and workers under their own logins; the pages are read as the web login.
"""

# ruff: noqa: F811 -- pytest resolves the imported fixtures by name.

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship import mail_halt_clear, system_health
from parishkit.stewardship.accounts.delivery_control_commands import (
    read_inventory,
    shown_inventory,
)
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_delivery_tasks
from parishkit.stewardship.jobs.delivery_reads import read_sending_holds
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.mail_holds import Hold
from parishkit.stewardship.jobs.mail_queue import read_queue
from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from .auth_builders import signed_in
from .campaign_builders import campaign_clock, close_campaign
from .family_mail_builders import claim
from .task_logins import task_login, web_login
from .test_family_closing_postgresql import ends_at, move_end
from .test_family_mail_bulk_postgresql import (
    Provider,
    due,
    families,  # noqa: F401
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import add_reminder, invite
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import production
from .test_finish_campaign_postgresql import rows
from .test_mail_halt_clear_page_postgresql import halted, post, region
from .test_mail_waits_postgresql import dispatched, waits, write
from .test_outbox_boundaries_postgresql import control
from .test_receipt_dispatch_postgresql import begin, receipt
from .test_send_progress_postgresql import read_current
from .test_sent_mail_postgresql import sent_mail
from .test_system_health_postgresql import running_services

pytestmark = pytest.mark.django_db(transaction=True)

MINUTE = timedelta(minutes=1)


def refuse(value, settings, mail, **options):
    """The mail service refuses every address for now: the longer backoff."""
    count = len(mail.recipients)
    return FamilyDeliveryResult(Status.TRANSIENT, count, transient=tuple(range(count)))


@pytest.fixture
def evening(families, monkeypatch, google):
    """Make one email of ``kind`` wait for its next try, the rest delivered.

    Returns a function that gives the harness, the mail key's path, the
    provider, the waiting email and a signed-in Administrator's browser.
    """
    harness, path = families

    def refused(kind):
        """The send of ``kind``, of which one email is refused for now."""
        nonlocal harness
        if kind == "reminder":
            harness, provider = invite(harness, path, monkeypatch)
            at = add_reminder(harness)
        else:
            harness, provider, at = production(harness), Provider(), due()
            monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
        with campaign_clock(at):
            plan()
            prepare_all(harness)
            message = OutboxMessage.objects.filter(purpose=kind).first()
            with monkeypatch.context() as patch:
                patch.setattr(family_mail_delivery_tasks, "submit_family", refuse)
                single(harness, path, message.task_id)
            send_all(harness, path)
        waiting = OutboxMessage.objects.exclude(state="delivered").get()
        assert waiting.pk == message.pk and waiting.state == "retry_wait"
        assert waiting.not_before > database_now()
        return SimpleNamespace(
            harness=harness,
            path=path,
            provider=provider,
            message=waiting,
            browser=signed_in()[0],
        )

    return refused


def page(browser, path):
    """One Admin page as the web login serves it."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response = browser.get(path)
    assert response.status_code == 200, path
    return response.content.decode()


def email_page(browser, message):
    """The email's own page."""
    return page(browser, f"/admin/mail/sent/{message.pk}/")


def holds():
    """What the note above Sent mail and Mail queue reads."""
    with web_login():
        return read_sending_holds(database_now())


def make_due(message):
    """The next try is due now, as it is some hours after the close."""
    for table, key in (("outbox_message", message.pk), ("task_run", message.task_id)):
        write(
            f"UPDATE stewardship_{table} SET not_before=clock_timestamp() WHERE id=%s",
            key,
        )


def cancelled(item):
    """At its time the mail worker cancels the email and asks no mail service."""
    asked = len(item.provider.calls)
    make_due(item.message)
    single(item.harness, item.path, item.message.task_id)
    item.message.refresh_from_db()
    assert (item.message.state, item.message.reason) == ("cancelled", "campaign_closed")
    assert len(item.provider.calls) == asked
    assert "Not sent (cancelled)" in email_page(item.browser, item.message)


@pytest.mark.parametrize("kind", ["initial", "reminder"])
def test_no_page_promises_another_try_after_the_close(evening, kind):
    """Before the end the pages name the next try. From the end on, also before
    the closing task ran, they say that the email won't be sent, and count it
    nowhere as one still to send."""
    item = evening(kind)
    end = ends_at(item.harness)

    with campaign_clock(end - MINUTE):
        assert waits(item.message)["reason"] == Hold.NOT_DUE
        assert holds()["throttled"] == 1
        assert read_queue("production").column("retry_wait") == 1
        assert read_current().remaining == 1
        assert system_health._retries("production")[2] == item.message.not_before
        assert "Next attempt:" in email_page(item.browser, item.message)
        queue = page(item.browser, "/admin/mail/queue/")
        assert "The next retry is due at" in queue and "stop_preview" in queue

    with campaign_clock(end):
        assert waits(item.message)["reason"] == Hold.CLOSED
        assert holds() is None and read_queue("production").total == 0
        assert not read_current().in_progress

    close_campaign(item.harness.campaign, uuid4())
    with campaign_clock(end + 6 * MINUTE):
        shown = email_page(item.browser, item.message)
        assert "Waiting to be cancelled" in shown and "Next attempt:" not in shown
        assert "won&#x27;t be sent, because the campaign has closed" in shown
        queue = page(item.browser, "/admin/mail/queue/")
        assert "No Family email send is in progress right now" in queue
        assert "delivery-holds" not in queue and "stop_preview" not in queue
        status, listed = sent_mail(
            item.browser, state="still_sending", mode="production"
        )
        assert status == 200 and "delivery-holds" not in listed
        assert 'data-wait="closed"' in listed
        assert "Won&#x27;t be sent: the campaign has closed" in listed
        found = rows(page(item.browser, "/admin/campaign/finish/").encode())
        assert found["held"].words.startswith("Done")
        assert system_health._retries("production") == (1, 0, None)
        # Without its services the Mail tile would name that problem instead.
        running_services()
        health = page(item.browser, "/admin/system/health/")
        assert "1 email waiting to be cancelled" in health
        assert "1 Family email won't be sent, because the campaign" in health
        assert "waits to retry" not in health
        before = read_current()
        cancelled(item)
        after = read_current()
    # It was counted already as what it became.
    assert (before.sent, before.not_needed) == (after.sent, after.not_needed)
    assert before.not_needed >= 1 and not before.stoppable


def test_a_halt_at_the_close_counts_no_email_that_is_only_cancelled(evening):
    """Clear the halt's preview counts the email while it may still go out, and
    not from the campaign's end on (#4439)."""
    item = evening("reminder")
    halted()
    end = ends_at(item.harness)

    def preview():
        """The preview's words on the waiting emails."""
        answer = post(item.browser, action="clear_preview")
        assert answer.status_code == 200
        return region(answer.content.decode())

    with campaign_clock(end - MINUTE):
        assert "1 email is waiting to be sent." in preview()
    with campaign_clock(end):
        assert "0 emails are waiting to be sent." in preview()
    close_campaign(item.harness.campaign, uuid4())
    with campaign_clock(end + 6 * MINUTE):
        assert "0 emails are waiting to be sent." in preview()


def test_a_later_end_keeps_the_next_try(evening):
    """The end is moved later just before the close: the email is tried again,
    and the pages say when."""
    item = evening("initial")
    first = ends_at(item.harness)
    move_end(item.harness, "2054-11-10")
    assert ends_at(item.harness) > first
    with campaign_clock(first + MINUTE):
        assert waits(item.message)["reason"] == Hold.NOT_DUE
        assert holds()["throttled"] == 1
        assert read_queue("production").column("retry_wait") == 1
        assert "Next attempt:" in email_page(item.browser, item.message)
        make_due(item.message)
        single(item.harness, item.path, item.message.task_id)
    item.message.refresh_from_db()
    assert item.message.state == "delivered"


def test_a_pause_at_the_close_promises_no_try_either(evening):
    """Mail is paused as the campaign closes. The email's page speaks of the
    close, not of Resume; Mail queue and Pause and resume mail count the same
    emails; and the worker cancels it in spite of the pause."""
    item = evening("initial")
    campaign = item.harness.campaign
    control(campaign, "pause")
    end = ends_at(item.harness)
    close_campaign(campaign, uuid4())
    assert campaign.state == "closed" and campaign.delivery_paused
    with campaign_clock(end + MINUTE):
        assert waits(item.message)["reason"] == Hold.CLOSED
        shown = email_page(item.browser, item.message)
        assert "won&#x27;t be sent, because the campaign has closed" in shown
        assert "it waits until mail is resumed" not in shown
        assert "Next attempt:" not in shown
        queue = read_queue("production")
        with web_login():
            held = shown_inventory(*read_inventory(campaign.pk))["held"]
        assert queue.total == queue.column("paused") == held
        assert not read_current().in_progress
        cancelled(item)
        assert read_queue("production").total == 0


def test_a_confirmation_still_goes_out_after_the_close(live_response_service, google):
    """It is no part of this: it stays queued, its page names the next try, and
    it is sent."""
    harness = live_response_service
    message = receipt(harness, production=True)
    browser, _ = signed_in()
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        assert begin(message, execution) is not None
        finish_submission(
            message.pk,
            execution.claim,
            FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,)),
        )
        execution.transition("retryable_failure", retry_seconds=900)
    message.refresh_from_db()
    assert message.state == "retry_wait"
    end = ends_at(harness)
    close_campaign(harness.campaign, uuid4())
    with campaign_clock(end + MINUTE):
        assert waits(message)["reason"] == Hold.NOT_DUE
        assert read_queue("production").column("retry_wait") == 1
        assert mail_halt_clear._waiting() == 1
        shown = email_page(browser, message)
        assert "Next attempt:" in shown and "campaign has closed" not in shown
        found = rows(page(browser, "/admin/campaign/finish/").encode())
        assert found["held"].words.startswith("To do")
        make_due(message)
        assert dispatched(message) == "sent"
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(message)
            assert begin(message, execution) is not None
            finish_submission(
                message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
            )
    message.refresh_from_db()
    assert message.state == "delivered"
