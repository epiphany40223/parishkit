"""Resume mail never overtakes a confirmed correction (#4111).

The invitation goes out with a mistake while one of its emails is Not sure it
arrived. An Administrator pauses mail and corrects the text, and the change
waits for that email. Once it is settled the installer applies the change at its
next try, up to a minute later: a resume before then would send the old text.
The mail sender, the installer, the pages and the commands are the real ones;
only the mail service is a stand-in.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import re
from datetime import timedelta
from html import unescape

import pytest
from django.db import connection
from django.urls import reverse

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.campaigns.admission import CampaignAdmissionUnavailable
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_delivery_tasks
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.mail_halt_models import MailboxCheck, MailHaltClear
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.storage import _status as task_status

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
from .test_change_waits_postgresql import corrected_text, install, recorded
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
        self.sent = []

    def __call__(self, value, settings, mail, **options):
        """Accept the email and note its text."""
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
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            run = claim(self.unsure)
            begin_submission(
                self.unsure.pk,
                run.claim,
                private=self.harness.rings.private,
                public_origin="http://localhost:8000",
            )
            finish_submission(
                self.unsure.pk, run.claim, FamilyDeliveryResult(Status.UNKNOWN, 1)
            )
        failed = TaskRun.objects.get(pk=self.unsure.task_id)
        act(task_status(failed), "permanent_failure")
        # An accepted email after it, so that no sender check is needed.
        single(self.harness, self.path, following.task_id)
        assert self.provider.sent == ["old"]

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
