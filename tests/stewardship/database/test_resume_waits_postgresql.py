"""Resume mail never overtakes a confirmed correction (#4111).

The invitation goes out with a mistake while one of its emails is Not sure it
arrived. An Administrator pauses mail and corrects the text, and the change
waits for that email. Once it is settled the installer applies the change at its
next try, up to a minute later: a resume before then would send the old text.
The mail sender, the installer, the pages and the commands are the real ones;
only the mail service is a stand-in.

Nor does an email that is tried again, or a correction that was not applied, go
unsaid (#4122).
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import re
from datetime import timedelta
from html import unescape
from uuid import uuid4

import pytest
from django.db import OperationalError, connection
from django.db.models import F
from django.urls import reverse

from parishkit.stewardship.accounts import change_waits
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.campaigns.admission import CampaignAdmissionUnavailable
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import delivery_resolution, family_mail_delivery_tasks
from parishkit.stewardship.jobs.delivery_resolution import ChangePending
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.mail_halt_models import MailboxCheck, MailHaltClear
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.storage import _status as task_status

from ..campaign_factory import schedule
from ..content_factory import content
from ..test_content_forms import fields as text_fields
from .auth_builders import (  # noqa: F401
    auth_service,
    google,
    signed_in,
    unguarded,
)
from .campaign_builders import campaign_clock
from .family_mail_builders import claim
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login
from .taskrun_builders import act
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_change_waits_postgresql import (
    confirmed,
    corrected_text,
    install,
    recorded,
    reviewed,
)
from .test_configuration_service_postgresql import config_role  # noqa: F401
from .test_delivery_resolution_postgresql import resolve
from .test_family_mail_bulk_postgresql import (
    Provider,
    _one_batch,
    families,  # noqa: F401
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import add_reminder
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import production, retry_now
from .test_go_live_cleanup_postgresql import ready_cleanup  # noqa: F401
from .test_mail_halt_clear_page_postgresql import PAGE as HEALTH
from .test_mail_halt_clear_page_postgresql import STATUS as POLL
from .test_mail_halt_clear_page_postgresql import halted, token_of
from .test_mail_halt_clear_postgresql import dispatch_settle
from .test_policy_postgresql import user
from .test_setup_staging_postgresql import setup_service  # noqa: F401
from .test_testing_pause_postgresql import control as switch_testing

pytestmark = pytest.mark.django_db(transaction=True)

PAUSE = reverse("admin:delivery_control")


def plain(html):
    """The words of ``html`` as a reader sees them, each time as TIME."""
    html = re.sub(r"(?s)<(script|style|svg|template).*?</\1>", " ", html)
    html = re.sub(r"(?s)<time .*?</time>", "TIME", html)
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def words(response):
    """The words of a page's main part."""
    text = response.content.decode()
    return plain(text[text.find("<main") :])


class Texts(Provider):
    """A mail service that remembers which text each email had."""

    def __init__(self):
        """Nothing sent yet."""
        super().__init__()
        self.sent, self.texts = [], []

    def __call__(self, value, settings, mail, **options):
        """Accept the email and note its text."""
        self.texts.append(mail.text)
        self.sent.append("new" if "Corrected" in mail.text else "old")
        return super().__call__(value, settings, mail, **options)


class Send:
    """A live invitation send: one email unsure, one accepted after it, the
    others prepared."""

    def __init__(self, harness, path, monkeypatch):
        """Prepare every email, lose one's outcome and send the next."""
        _one_batch(monkeypatch)
        self.harness, self.path = production(harness), path
        self.store = self.harness.service.store
        self.definition = ScheduleDefinition.objects.get()
        self.browser, _ = signed_in()
        self.admin = PortalUser.objects.get(email="admin@example.org")
        self.provider = Texts()
        monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", self.provider)
        plan()
        prepare_all(self.harness)
        self.unsure, following, *_ = OutboxMessage.objects.filter(purpose="initial")
        self.lose(self.unsure, Status.UNKNOWN)
        # An accepted email after it, so that no sender check is needed.
        single(self.harness, self.path, following.task_id)
        assert self.provider.sent == ["old"]

    def lose(self, message, status):
        """Hand ``message`` to the mail service, which answers ``status``."""
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            run = claim(message)
            begin_submission(
                message.pk,
                run.claim,
                private=self.harness.rings.private,
                public_origin="http://localhost:8000",
            )
            finish_submission(message.pk, run.claim, FamilyDeliveryResult(status, 1))
        failed = TaskRun.objects.get(pk=message.task_id)
        act(task_status(failed), "permanent_failure")
        message.refresh_from_db()

    def refused(self):
        """Another email of the send, which the mail service refused: Failed."""
        message = OutboxMessage.objects.filter(state="pending").first()
        self.lose(message, Status.PERMANENT)
        assert message.state == "permanent_failure"
        return message

    def retry(self, message, action="retry_failed"):
        """Send ``message`` again and let the mail sender have it; False when
        the server refuses."""
        try:
            receipt = resolve(self.harness, self.admin, message, action)
        except ChangePending:
            return False
        single(self.harness, self.path, receipt.retry_task_id)
        return True

    def get(self, path=PAUSE):
        """A page under the restricted web login."""
        with task_login(ServiceRole.WEB, reconnect=True):
            return self.browser.get(path)

    def post(self, path=PAUSE, **values):
        """A form's post under the restricted web login."""
        token = self.browser.cookies["pk_admin_csrf"].value
        with task_login(ServiceRole.WEB, reconnect=True):
            return self.browser.post(
                path, {"csrfmiddlewaretoken": token, **values}, HTTP_ACCEPT="text/html"
            )

    def preview(self, action="resume"):
        """The answer to Preview pause or Preview resume."""
        return self.post(action=f"preview_{action}", reason="Wrong time in the text")

    def confirm(self, shown):
        """Confirm the preview ``shown``, or None when it offers no Confirm."""
        token = shown.context and shown.context.get("control_token")
        return token and self.post(action="confirm", preview=token)

    def pause(self):
        """Pause live mail."""
        assert self.confirm(self.preview("pause")).status_code == 302

    def correct(self, **options):
        """Confirm a corrected text; the change's id."""
        return recorded(self.store, corrected_text(self.definition), **options)

    def installed(self, change):
        """One try of the installer: the change's state, or "waits"."""
        try:
            return install(self.store, change).state
        except CampaignAdmissionUnavailable:
            return "waits"

    def settle(self, answer="confirm_unsent"):
        """Settle the unsure email."""
        self.unsure.refresh_from_db()
        resolve(self.harness, self.admin, self.unsure, answer)

    def paused(self):
        """Whether live mail is paused now."""
        self.harness.campaign.refresh_from_db()
        return self.harness.campaign.delivery_paused

    def run(self):
        """Prepare and send whatever may go out now; the texts sent since."""
        before = len(self.provider.sent)
        plan()
        prepare_all(self.harness)
        retry_now(OutboxMessage.objects.exclude(state="delivered"))
        send_all(self.harness, self.path)
        return self.provider.sent[before:]


@pytest.fixture
def send(families, auth_service, google, monkeypatch):
    """The send, on the invitation's due time."""
    due = ScheduleDefinition.objects.get().current_revision.due_at
    with campaign_clock(due):
        yield Send(*families, monkeypatch)


def status_link(change):
    """The link to a change's status."""
    return f'<a href="{reverse("admin:configuration_request", args=[change])}">'


def assert_waits(answer, status, *reasons):
    """The page with Preview resume unavailable for exactly these reasons."""
    text = answer.content.decode()
    assert answer.status_code == status, text
    assert "This information changed" not in text
    assert 'value="preview_resume"' not in text and 'value="confirm"' not in text
    [reason] = re.findall(
        r'(?s)<p class="mail-reason" id="resume-unavailable-reason">(.*?)</p>', text
    )
    shown = plain(reason)
    assert shown == " ".join(reasons)
    if status == 409:
        # The refusal at the top has the same words.
        assert answer.stewardship_reason == "resume_refused"
        [notice] = re.findall(r'(?s)data-mail-refused="resume">(.*?)</div></div>', text)
        assert plain(notice) == f"Mail was not resumed. {shown}"


WAITING = (
    "A change to the campaign's emails, their dates or the sender's settings, which "
    "{who} made at TIME, is waiting to be applied. If mail resumed now, "
    "it would go out without the change."
)
STATUS = "Wait until Change status says Applied, then open this page again."
OVERDUE = (
    "A change to the campaign's emails, their dates or the sender's settings, which "
    "you made at TIME, has still not been applied. If you resume now, email "
    "goes out without it. To have "
    "it go out with the change, ask the server operator why it is not applied, and "
    "resume once Change status says Applied."
)


def test_a_resume_never_sends_the_text_that_was_corrected(send):
    """Pause, correct, settle, and resume before the installer's next try. The
    page says what Resume waits for, before and after the button is pressed."""
    send.pause()
    change = send.correct()
    assert send.installed(change) == "waits"
    send.settle()
    shown = send.preview()
    send.confirm(shown)
    assert send.run() == [], "the old text went out"
    assert send.paused()
    waits = f"{WAITING.format(who='you')} {STATUS}"
    assert_waits(shown, 409, waits)
    page = send.get()
    assert_waits(page, 200, waits)
    assert status_link(change) in page.content.decode()

    assert send.installed(change) == "applied"
    assert "data-resume-change" not in send.get().content.decode()
    assert send.confirm(send.preview()).status_code == 302
    texts = send.run()
    assert texts and set(texts) == {"new"}


def test_a_change_confirmed_after_the_preview_stops_the_resume(send):
    """Two Administrators: one previews Resume, the other confirms a correction.
    The first is refused and reads whose change it is, without a link to a status
    that only its maker may see. Applied meanwhile, it needs a new preview."""
    send.settle()
    send.pause()
    shown = send.preview()
    assert shown.status_code == 200
    other = user("second@example.org").pk
    change = send.correct(actor_id=other)
    answer = send.confirm(shown)
    waits = (
        f"{WAITING.format(who='second@example.org')} "
        "Wait a minute, then open this page again."
    )
    assert_waits(answer, 409, waits)
    assert status_link(change) not in answer.content.decode()
    assert send.paused()

    assert send.installed(change) == "applied"
    assert send.confirm(shown).status_code == 409
    assert send.paused()
    assert send.confirm(send.preview()).status_code == 302
    assert set(send.run()) == {"new"}


def reply_to(store):
    """The patch of a corrected Reply-to address, as Email settings makes it."""
    [record] = [
        row
        for row in store.active().document()["sections"]["integrations"]
        if row["values"]["kind"] == "email"
    ]
    settings = record["values"]["settings"] | {"reply_to": "right@example.org"}
    return [
        {
            "operation": "update",
            "section": "integrations",
            "id": record["id"],
            "values": {"settings": settings},
        }
    ]


def test_a_corrected_reply_to_address_holds_the_resume(send):
    """The email takes the address when it is sent, so it would go out with the
    wrong one."""
    send.settle()
    send.pause()
    change = recorded(send.store, reply_to(send.store))
    assert_waits(send.preview(), 409, f"{WAITING.format(who='you')} {STATUS}")
    assert send.installed(change) == "applied"
    assert "resume-change" not in send.get().content.decode()


def test_a_testing_resume_waits_for_the_change_too(ready_cleanup):
    """Resume sends the held Testing email, so it needs the change as well."""
    request, service, campaign = ready_cleanup
    switch_testing(request, service, campaign, "pause", "Wrong end date")
    change = recorded(
        service.store,
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(campaign.pk),
                "values": {
                    "end_date": str(
                        campaign.active_configuration.end_date + timedelta(days=1)
                    )
                },
            }
        ],
        actor_id=PortalUser.objects.first().pk,
    )
    with pytest.raises(commands.ResumeRefused) as refused:
        switch_testing(request, service, campaign, "resume", "Too early")
    [block] = refused.value.blocks
    assert block["kind"] == "change" and not block["wait"].overdue
    assert install(service.store, change).state == "applied"
    switch_testing(request, service, campaign, "resume", "Applied")
    assert not campaign.delivery_paused


def aged(minutes, *tables):
    """Move the times of these tables' rows back, as only the owner could."""
    columns = {
        "stewardship_config_request": "created_at",
        "stewardship_delivery_resolution": "created_at",
        "stewardship_campaign": "paused_at",
        "stewardship_outbox_message": "finished_at",
    }
    with unguarded(), connection.cursor() as cursor:
        for table in tables or columns:
            cursor.execute(
                f"UPDATE {table} SET {columns[table]}="
                f"{columns[table]}-make_interval(mins=>%s)",
                [minutes],
            )


def test_a_change_that_is_never_applied_does_not_hold_mail_for_good(send):
    """The installer is stopped, say, or an older release left the change behind.
    A change that waited hours for an email still holds Resume just after that
    email was settled; one that nothing held for 20 minutes only warns, on the page
    and in the preview, and the person decides (#4098)."""
    send.pause()
    change = send.correct()
    aged(180, "stewardship_config_request", "stewardship_campaign")
    send.settle()
    assert_waits(send.get(), 200, f"{WAITING.format(who='you')} {STATUS}")
    aged(19)
    assert send.preview().status_code == 409

    aged(2)
    for page in (send.get(), send.preview()):
        text = page.content.decode()
        assert page.status_code == 200, text
        assert text.count("data-resume-change") == 1
        assert OVERDUE in words(page) and status_link(change) in text
        assert 'id="preview_resume"' in text
    assert send.confirm(page).status_code == 302
    assert not send.paused()


def test_only_a_change_that_can_still_come_holds_mail(send):
    """A change of something else, one that failed, and one made from settings
    that were replaced since hold nothing back."""
    send.settle()
    send.pause()
    late = send.correct()
    ahead = send.correct()
    assert send.installed(late) == "applied"
    # Not failed yet, but made from the earlier settings.
    assert "data-resume-change" not in send.get().content.decode()
    shown = send.preview()
    assert shown.status_code == 200
    assert send.installed(ahead) == "failed"
    recorded(
        send.store,
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(send.harness.campaign.pk),
                "values": {"name": "Another name"},
            }
        ],
    )
    assert send.confirm(shown).status_code == 302
    assert set(send.run()) == {"new"}


def test_the_mail_queue_page_knows_that_mail_is_paused(send):
    """Its note on why email waits names Paused, as its tiles count it."""
    halted()
    note = "These emails are counted below as {}Queued or Waiting to retry."
    queue = reverse("admin:mail_queue")
    assert note.format("") in words(send.get(queue))
    send.pause()
    assert note.format("Paused, ") in words(send.get(queue))


def test_clear_the_halt_warns_of_a_change_that_is_never_applied(send):
    """Nothing has held it for 20 minutes: the preview warns that email goes out
    without it, as a resume does, and the person decides."""
    change = send.correct()
    send.settle()
    aged(21)
    halted()
    preview = send.post(HEALTH, action="clear_preview")
    text = preview.content.decode()
    assert "Warning: A change to the campaign's emails" in words(preview)
    assert "If you clear the halt now, email goes out without it." in words(preview)
    assert status_link(change) in text
    dispatch_settle(MailboxCheck.objects.get(), "passed")
    assert 'data-clear-reason="ready"' in send.get(POLL).content.decode()
    send.post(HEALTH, action="clear_confirm", token=token_of(text))
    assert MailHaltClear.objects.count() == 1


def test_clear_the_halt_waits_for_the_change_too(send):
    """The same wait, with a halted mail sender instead of a pause: clearing would
    send the old text. While mail is paused as well, Resume does the waiting."""
    change = send.correct()
    send.settle()
    halted()
    preview = send.post(HEALTH, action="clear_preview")
    assert (
        "is waiting to be applied. If the halt were cleared now, email would go out "
        "without it. Wait until Change status says Applied, then confirm."
    ) in words(preview)
    assert status_link(change) in preview.content.decode()
    token = token_of(preview.content.decode())
    dispatch_settle(MailboxCheck.objects.get(), "passed")

    def shown():
        """The reason the polled status gives for Confirm."""
        text = send.get(POLL).content.decode()
        [found] = set(re.findall(r'data-clear-reason="(\w+)"', text))
        return found

    assert shown() == "change_waiting"
    refused = send.post(HEALTH, action="clear_confirm", token=token)
    assert refused.status_code == 409
    assert "is waiting to be applied, and email sent now would go out" in words(refused)
    assert not MailHaltClear.objects.exists()

    send.pause()
    assert shown() == "ready"
    preview = send.post(HEALTH, action="clear_preview")
    assert "data-clear-change" not in preview.content.decode()
    assert send.installed(change) == "applied"
    assert shown() == "ready"
    cleared = send.post(HEALTH, action="clear_confirm", token=token)
    assert cleared.status_code in {200, 302, 303}
    assert MailHaltClear.objects.count() == 1


NOT_APPLIED = (
    "A change to the campaign's emails, their dates or the sender's settings, which "
    "you made at TIME, was not applied. Change status says why. If it is still "
    "needed, make it again first: otherwise email goes out without it."
)


def test_a_correction_that_was_not_applied_is_named(send):
    """Two corrections made from the same settings: the first is applied, and the
    second never can be. Resume is offered and would send the first text, so the
    page and the preview name the second, until it was made again (#4122)."""
    send.pause()
    first, second = send.correct(), send.correct()
    send.settle()
    assert "data-resume-lost" not in send.get().content.decode()
    assert send.installed(first) == "applied"

    def named():
        """The page and the preview name the second change alone, once."""
        for page in (send.get(), send.preview()):
            text = page.content.decode()
            assert page.status_code == 200, text
            assert text.count("data-resume-lost") == 1
            assert NOT_APPLIED in words(page)
            assert status_link(second) in text and status_link(first) not in text
            assert 'id="preview_resume"' in text

    # Before the installer has refused it, and after.
    named()
    assert send.installed(second) == "failed"
    named()

    # Made again: the page says that this one waits, and no more that one is lost.
    again = send.correct()
    text = send.get().content.decode()
    assert "data-resume-lost" not in text and status_link(again) in text
    assert send.installed(again) == "applied"
    shown = send.preview()
    assert "data-resume-lost" not in shown.content.decode()
    assert send.confirm(shown).status_code == 302
    assert set(send.run()) == {"new"}


WAITS_TO_SEND = (
    "A change to the campaign's emails, their dates or the sender's settings, which "
    "you made at TIME, is waiting to be applied. Email sent now would go out without "
    "it. {held}Wait until Change status says Applied, then open this page again."
)


def bulk(send, *messages):
    """The review of Send again for ``messages``, ticked on Sent mail."""
    return send.post(
        reverse("admin:deliveries"),
        action="preview",
        kind="retry_failed",
        scope="page",
        delivery=[str(message.pk) for message in messages],
    )


def test_a_lost_reminder_is_named_until_it_is_added_again_or_removed(send):
    """A reminder added again has a new id, and a lost correction of a reminder that
    was removed since is of no use: neither is called lost (#4122)."""
    send.pause()
    send.settle()

    def added(campaign_id=str(send.harness.campaign.pk)):
        """The patch of a new reminder, as the calendar makes it."""
        text = content(campaign_id, kind="email", slot="reminder")
        row = schedule(
            campaign_id,
            kind="reminder",
            date="2054-10-03",
            template_version=text["id"],
            subject=text["values"]["subject"],
        )
        return [
            {"operation": "add", "section": "content", **text},
            {"operation": "add", "section": "schedules", **row},
        ]

    def lost(patch):
        """Record ``patch`` behind another change, which is applied; its status."""
        first = recorded(send.store, reply_to(send.store))
        second = recorded(send.store, patch)
        assert send.installed(first) == "applied"
        assert send.installed(second) == "failed"
        return status_link(second)

    link = lost(added())
    assert link in send.get().content.decode()
    again = added()
    assert send.installed(recorded(send.store, again)) == "applied"
    assert link not in send.get().content.decode()

    identifier = again[1]["id"]
    link = lost(
        [
            {
                "operation": "update",
                "section": "schedules",
                "id": identifier,
                "values": {"date": "2054-10-04"},
            }
        ]
    )
    assert link in send.get().content.decode()
    removal = [{"operation": "remove", "section": "schedules", "id": identifier}]
    assert send.installed(recorded(send.store, removal)) == "applied"
    assert link not in send.get().content.decode()


def test_a_failed_email_is_not_sent_again_with_the_old_text(send):
    """Mail isn't paused. An email that the mail service refused waits for the
    corrected text, on its page, in the review of many and in the command itself;
    then its Family gets the new one (#4122)."""
    failed = send.refused()
    change = send.correct()
    send.settle()
    send.retry(failed)
    assert send.provider.sent == ["old"], "the old text went out again"
    failed.refresh_from_db()
    assert failed.state == "permanent_failure"

    path = reverse("admin:delivery", args=[failed.pk])
    page = send.get(path)
    assert WAITS_TO_SEND.format(held="") in words(page)
    assert status_link(change) in page.content.decode()
    assert 'disabled aria-describedby="reason-retry-change_waiting"' in (
        page.content.decode()
    )
    refused = send.post(
        reverse("admin:delivery_resolve", args=[failed.pk]),
        command_id=str(uuid4()),
        expected_version=str(failed.version),
        action="retry_failed",
        note="Try it again",
    )
    assert refused.status_code == 409
    assert "is waiting to be applied, and email sent now would go out" in plain(
        refused.content.decode()
    )
    review = bulk(send, failed)
    assert review.status_code == 409
    assert "Nothing was sent. " + WAITS_TO_SEND.format(held="") in plain(
        review.content.decode()
    )

    assert send.installed(change) == "applied"
    texts = send.run()
    assert texts and set(texts) == {"new"}
    assert OutboxMessage.objects.filter(
        family_id=failed.family_id, state="delivered"
    ).exists()


def answered(send, message, action, version=None):
    """The answer to a form of ``message``'s page, posted as a browser does."""
    return send.post(
        reverse("admin:delivery_resolve", args=[message.pk]),
        command_id=str(uuid4()),
        expected_version=str(version or message.version),
        action=action,
        note="Checked with the Family",
    )


def assert_email_page_refusal(answer, message, words, reason):
    """The words, with a link back to the email, and not the page about access."""
    text = answer.content.decode()
    assert answer.status_code == 409, text
    assert words in plain(text)
    page = reverse("admin:delivery", args=[message.pk])
    assert f'<a href="{page}">Open the email</a>' in text
    assert "Return to the previous page" not in text
    assert answer.stewardship_reason == reason


def test_a_failed_email_that_cannot_be_sent_again_now_says_so(send):
    """Mail was paused after the email's page was opened. That is no missing
    permission, which keeps its own page (#4296)."""
    failed = send.refused()
    send.settle()
    send.pause()
    refused = answered(send, failed, "retry_failed")
    assert_email_page_refusal(
        refused,
        failed,
        "This email can't be sent again right now, so it was not sent again. Open "
        "the email to see why.",
        "send_again_unavailable",
    )
    failed.refresh_from_db()
    assert failed.state == "permanent_failure" and send.provider.sent == ["old"]
    # The page that the link opens does say why.
    page = send.get(reverse("admin:delivery", args=[failed.pk]))
    assert "Campaign email is paused; it can be sent again once" in words(page)

    PortalUser.objects.filter(pk=send.admin.pk).update(
        disabled=True, version=F("version") + 1
    )
    denied = answered(send, failed, "retry_failed")
    assert denied.status_code == 403
    assert "sent again right now" not in plain(denied.content.decode())


def test_an_email_whose_family_answered_says_that_it_was_not_sent_again(
    send, monkeypatch
):
    """The Family answers while the failed email's page is open, which only the
    database's own rule knows (#4296). An unknown database error never says so."""
    failed = send.refused()
    send.settle()

    def lost(**command):
        """The database goes away in the middle of the command."""
        raise OperationalError("lost")

    with monkeypatch.context() as patch:
        patch.setattr(delivery_resolution, "retry_failed", lost)
        outage = answered(send, failed, "retry_failed")
    assert outage.status_code == 503
    assert "was not sent again" not in plain(outage.content.decode())

    with unguarded():
        FamilyCampaign.objects.filter(pk=failed.family_id).update(
            effective_submission_id=uuid4()
        )
    assert_email_page_refusal(
        answered(send, failed, "retry_failed"),
        failed,
        "This email can't be sent again right now, so it was not sent again.",
        "send_again_unavailable",
    )
    failed.refresh_from_db()
    assert failed.state == "permanent_failure" and send.provider.sent == ["old"]
    page = send.get(reverse("admin:delivery", args=[failed.pk]))
    assert "The Family has already responded" in words(page)


def test_the_second_answer_about_an_email_says_that_it_was_not_recorded(send):
    """Two Administrators settle the same email: the second is told, also for a
    note, which is not called an answer (#4296)."""
    seen = send.unsure.version
    send.settle()
    for action, words in (
        (
            "accept",
            "Somebody already answered this, the email changed, or its result is "
            "still being recorded, so your answer was not recorded.",
        ),
        # These two never wait for the email's result (#4332).
        (
            "count_delivered",
            "Somebody already answered this, or the email changed, so your answer "
            "was not recorded.",
        ),
        (
            "note",
            "Somebody already answered this, or the email changed, so your note was "
            "not saved.",
        ),
    ):
        assert_email_page_refusal(
            answered(send, send.unsure, action, seen),
            send.unsure,
            f"{words} Open the email to see how it stands.",
            "stale_page",
        )
    send.unsure.refresh_from_db()
    assert send.unsure.state == "permanent_failure"


def test_send_it_again_is_never_refused_for_a_change(send):
    """The unsure email holds the change, so answering Yes to "Send it again?" is
    one way to let the change go; a failed one names that email (#4122)."""
    failed = send.refused()
    change = send.correct()
    assert send.installed(change) == "waits"
    page = send.get(reverse("admin:delivery", args=[failed.pk]))
    held = "An email it affects is marked Not sure it arrived. Open the email. "
    assert WAITS_TO_SEND.format(held=held) in words(page)
    unsure = send.get(reverse("admin:delivery", args=[send.unsure.pk]))
    assert "is waiting to be applied" not in words(unsure)
    receipt = resolve(send.harness, send.admin, send.unsure, "resend")
    assert receipt.action == "resend"
    assert send.installed(change) == "applied"
    assert set(send.run()) == {"new"}


def test_a_change_that_is_never_applied_does_not_hold_a_failed_email(send):
    """Nothing has held it for 20 minutes: the email's page and the review of many
    warn, and the person decides (#4122)."""
    failed = send.refused()
    change = send.correct()
    send.settle()
    aged(21)
    warning = (
        "has still not been applied. Email sent now goes out without it. To have it "
        "go out with the change, ask the server operator why it is not applied, and "
        "wait until Change status says Applied."
    )
    page = send.get(reverse("admin:delivery", args=[failed.pk]))
    assert warning in words(page) and status_link(change) in page.content.decode()
    review = bulk(send, failed)
    assert review.status_code == 200
    assert warning in plain(review.content.decode())
    # One after another: the first doesn't start the 20 minutes again.
    another = send.refused()
    aged(21)
    assert send.retry(failed) and send.retry(another)
    assert send.provider.sent == ["old"] * 3


def test_every_reviewed_email_goes_without_an_overdue_change(send):
    """The installer is stopped and several emails failed. The review warns of the
    change once, and one confirmation sends them all, even if something holds the
    change again meanwhile (#4122)."""
    failed = [send.refused() for _ in range(3)]
    send.correct()
    send.settle()
    aged(21)
    review = bulk(send, *failed)
    assert review.status_code == 200, plain(review.content.decode())
    # An email settled since the review starts the 20 minutes again.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_delivery_resolution SET created_at=clock_timestamp()"
        )
    assert bulk(send, *failed).status_code == 409
    answer = send.post(
        reverse("admin:deliveries"),
        action="confirm",
        preview=review.context["review"]["token"],
        note="The change never comes",
    )
    result = answer.context["bulk_result"]
    assert (result.newly, result.skipped, result.remaining) == (3, 0, 0)
    send.run()
    states = {OutboxMessage.objects.get(pk=message.pk).state for message in failed}
    assert states == {"delivered"}


def test_only_a_schedules_email_starts_the_20_minutes_again(send, monkeypatch):
    """Families answer all day, and each gets a confirmation. It never holds a
    change, so one sent now is not counted: here the invitation stands for an email
    that no schedule sends (#4122)."""
    failed = send.refused()
    send.correct()
    send.settle()
    aged(21)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_outbox_message SET finished_at=clock_timestamp() "
            "WHERE state='delivered'"
        )
        assert cursor.rowcount == 1
    assert bulk(send, failed).status_code == 409
    monkeypatch.setattr(change_waits, "_SCHEDULED", ("reminder",))
    assert bulk(send, failed).status_code == 200


def test_a_change_of_the_address_leaves_the_failed_email_to_be_sent(send):
    """The new Reply-to address replaces no schedule, so the email stays Failed once
    it is applied, and is sent again by hand, as the help says (#4122)."""
    failed = send.refused()
    send.settle()
    change = recorded(send.store, reply_to(send.store))
    assert not send.retry(failed)
    assert send.installed(change) == "applied"
    assert OutboxMessage.objects.get(pk=failed.pk).state == "permanent_failure"
    assert send.retry(failed)


PAUSE_FIRST = (
    "If it changes an email that could go out before then, pause mail (new tab) "
    "first: otherwise that email goes out as it is now."
)


@pytest.mark.parametrize("paused", [False, True])
def test_a_reminders_correction_behind_an_earlier_one(send, paused):
    """An unsure invitation holds the invitation's correction, and that one holds
    the reminder's. The reminder is due: it goes out with its old text, unless mail
    was paused first, as the correction's review says (#4122)."""
    due = add_reminder(send.harness)
    reminder = ScheduleDefinition.objects.get(kind="reminder")
    path = "/admin/campaign/content/email/reminder/{}/".format(
        reminder.current_revision.values["template_version"]
    )

    def correction():
        """The email editor's form with the reminder's corrected text."""
        return text_fields(
            base_digest=send.store.active().digest,
            subject="Reminder",
            html="<p>Corrected reminder {{ family_code }} {{ family_url }}</p>",
        )

    first = send.correct()
    assert send.installed(first) == "waits"
    answer, notice = reviewed(send.browser, path, correction())
    assert notice.endswith(PAUSE_FIRST)
    if paused:
        send.pause()
        answer, notice = reviewed(send.browser, path, correction())
        assert PAUSE_FIRST not in notice
    second = confirmed(send.browser, path, answer)
    before = len(send.provider.texts)
    with campaign_clock(due):
        send.run()
        texts = send.provider.texts[before:]
        old = [text for text in texts if text.startswith("Reminder")]
        assert bool(old) is not paused
        if not paused:
            return
        assert texts == []
        send.settle()
        assert send.installed(first) == "applied"
        assert send.installed(second) == "failed"
        assert status_link(second) in send.get().content.decode()
