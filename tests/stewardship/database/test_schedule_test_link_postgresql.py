"""A schedule email's test link never dead-ends on a live campaign (#923).

The New and Edit scheduled email pages link each chosen email's test page
(#446, #878), but that
page sends only while the campaign is a Testing draft, or in Production while
live email delivery is paused. A live campaign used to land on "This
information changed. Reload before trying again.", which no reload fixes.
"""

# ruff: noqa: F811 -- pytest injects imported fixture dependencies by name.

import re
from datetime import timedelta
from functools import partial
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts.next_mail import (
    held_by_a_pause,
    planned_invitation,
)
from parishkit.stewardship.campaigns.models import Campaign, ScheduleRevision
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition

from ..campaign_factory import schedule
from ..content_factory import content
from . import campaign_builders
from .campaign_builders import campaign_clock
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import web_login
from .test_campaign_mail_postgresql import campaign_test  # noqa: F401
from .test_family_send_stop_postgresql import stop
from .test_setup_views_postgresql import post
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)

NOT_OPEN = (
    "Test emails can be sent only while the campaign is being tested, or while "
    "live email delivery is paused."
)


def test_live_campaign_explains_instead_of_asking_for_a_reload(scheduled):
    """No test link while delivery runs; the test page says why, then works paused.

    The test page used to answer the SQL admission's refusal with the stale
    message (409); it now refuses with the reason and a link to Pause and
    resume mail. Pausing live delivery opens both the link and the page. The
    link lives on the New and Edit scheduled email pages, not the list (#878).
    """
    item = scheduled
    new_page = reverse("admin:schedule_new")
    with web_login():
        test_path = reverse(
            "admin:campaign_mail",
            args=[commands.page(*item.arguments)["test_template"]],
        )
        # The New page, where the Administrator chooses an email, says why
        # instead of linking a test that cannot work.
        entry = item.browser.get(new_page)
        assert entry.status_code == 200
        assert b"data-test-url" not in entry.content
        assert NOT_OPEN.encode() in entry.content
        assert b"data-edit-url" in entry.content
        refused = item.browser.get(test_path)
        assert refused.status_code == 404, refused.content
        refusal = refused.json()["refusal"]
        assert refusal["message"] == NOT_OPEN
        assert refusal["link"] == {
            "url": reverse("admin:delivery_control"),
            "label": "Pause and resume mail",
        }
        assert refusal["fix"].endswith("first, and resume it afterwards.")
        # A person sees the same explanation as a page, not "This
        # information changed".
        shown = item.browser.get(test_path, HTTP_ACCEPT="text/html")
        assert shown.status_code == 404
        assert NOT_OPEN.encode() in shown.content
        assert b"This information changed" not in shown.content
        _, token = commands.preview_pause(*item.arguments, reason="Check sender")
        commands.confirm(*item.arguments, token=token)
        entry = item.browser.get(new_page)
        assert f'data-test-url="{test_path}"'.encode() in entry.content
        assert b"data-test-note" not in entry.content
        # The pause that lets the test go also holds the campaign's emails, so
        # the page says to resume mail, and where (#4146).
        tested = item.browser.get(test_path)
        assert tested.status_code == 200
        (line,) = re.findall(
            r"<p data-resume-after-test>(.*?)</p>", tested.content.decode()
        )
        assert "wait until you resume mail" in line
        assert f'href="{reverse("admin:delivery_control")}"' in line


def test_the_email_list_offers_a_test_only_when_one_can_be_sent(scheduled):
    """Pages and emails follows the same rule (#4451): while delivery runs its
    test links stay, unavailable, with the reason; paused, they open."""
    item = scheduled
    emails = reverse("admin:content_catalog") + "?tab=emails"
    with web_login():
        test_path = reverse(
            "admin:campaign_mail",
            args=[commands.page(*item.arguments)["test_template"]],
        )
        running = item.browser.get(emails).content.decode()
        assert f'<p class="help" id="email-test-closed">{NOT_OPEN}</p>' in running
        assert 'aria-describedby="email-test-closed"' in running
        assert test_path not in running
        _, token = commands.preview_pause(*item.arguments, reason="Check sender")
        commands.confirm(*item.arguments, token=token)
        paused = item.browser.get(emails).content.decode()
    assert f'<a href="{test_path}">Preview and send test' in paused
    assert "email-test-closed" not in paused


def test_a_pause_says_that_the_planned_mail_waits(scheduled):
    """Home and Production activation give the planned time as waiting (#4146).

    A send that fell due since the pause began is still the next one; one due
    before it isn't held.
    """
    item = scheduled
    home = reverse("admin:index")
    waits = "Mail is paused, so it goes out only once mail is resumed."
    with web_login():
        assert waits not in item.browser.get(item.path).content.decode()
        assert "once mail is resumed" not in item.browser.get(home).content.decode()
        # The preview names the invitation, which no unsent message is yet (#4479).
        shown = post(
            item.browser,
            reverse("admin:delivery_control"),
            {"action": "preview_pause", "reason": "Check sender"},
        )
        assert shown.status_code == 200, shown.content
        assert shown.context["preview"]["inventory"]["queued"] == 0
        (mailing,) = shown.context["holds_up"]
        assert (mailing["kind"], mailing["held"]) == ("initial", "ahead")
        assert b'data-pause-holds-up="initial">The invitation planned for' in (
            shown.content
        )
        _, token = commands.preview_pause(*item.arguments, reason="Check sender")
        commands.confirm(*item.arguments, token=token)
        page = item.browser.get(item.path)
        assert page.context["invitation_held"] == "ahead"
        assert waits in page.content.decode()
        label = "<dt>Next Family mailing, once mail is resumed</dt>"
        assert label in item.browser.get(home).content.decode()
    campaign = Campaign.objects.get()
    hour = timedelta(hours=1)
    due = page.context["invitation_at"]
    planned = partial(planned_invitation, campaign.pk, due + hour)
    assert planned() is None
    assert planned(paused_at=due - hour) == {
        "kind": "initial",
        "due_at": due,
        "held": "overdue",
    }
    assert planned(paused_at=due + hour / 2) is None
    # Confirmed before its time, whose mail is still being prepared after it
    # (#4479); one that was due already is among the emails due at once.
    assert planned(confirmed_at=due - hour)["held"] == "preparing"
    assert planned(confirmed_at=due) is None
    # A pause after its time takes neither answer away (#4493), only the reason: it
    # goes out once mail is resumed.
    late = partial(planned, paused_at=due + hour / 2)
    assert late(confirmed_at=due - hour)["held"] == "overdue"
    assert late(confirmed_at=due) is None


def test_a_stopped_invitation_does_not_wait_for_the_resume(scheduled):
    """Stopped while paused, it goes to nobody after the resume, so neither
    page says that it will: Production activation has no line, and Home names
    the reminder after it (#4146). The stop names the revision its schedule
    selected, not the one the later configuration gave it."""
    item = scheduled
    store = item.arguments[1].store
    owner = str(item.campaign.pk)
    invitation = ScheduleDefinition.objects.get(kind="initial")
    due = invitation.current_revision.due_at
    template = content(owner, kind="email", slot="reminder")
    reminder = schedule(
        owner,
        kind="reminder",
        date=(due + timedelta(days=3)).date().isoformat(),
        template_version=template["id"],
        subject=template["values"]["subject"],
    )
    added = [
        {"operation": "add", "section": "content", **template},
        {"operation": "add", "section": "schedules", **reminder},
    ]
    done = campaign_builders.change(store, store.active(), uuid4(), added)
    assert done.state == "applied"
    applied = ScheduleRevision.objects.filter(kind="initial").latest("created_at")
    assert applied.pk != invitation.current_revision_id
    assert applied.due_at == due

    def pages():
        """Production activation's and Home's answers now."""
        with web_login():
            return tuple(
                item.browser.get(path) for path in (item.path, reverse("admin:index"))
            )

    # A minute after the invitation's time none of its emails is made, so the
    # count is 0: the preview names it first, then the reminder (#4479).
    control = reverse("admin:delivery_control")
    with campaign_clock(due + timedelta(minutes=1)), web_login():
        assert item.browser.get(control).status_code == 200
        shown = post(
            item.browser, control, {"action": "preview_pause", "reason": "Wrong text"}
        )
    assert shown.status_code == 200, shown.content
    assert shown.context["preview"]["inventory"]["queued"] == 0
    first, then = shown.context["holds_up"]
    assert first == {"kind": "initial", "due_at": due, "held": "making"}
    assert (then["kind"], then["held"]) == ("reminder", "ahead")
    assert b"is being prepared. Its emails not made yet wait too." in shown.content
    with web_login():
        _, token = commands.preview_pause(*item.arguments, reason="Wrong text")
        commands.confirm(*item.arguments, token=token)
    # The start itself has not been worked yet, so the page is still the
    # scheduled one.
    with campaign_clock(due + timedelta(hours=1)):
        page, home = pages()
        assert page.context["invitation_held"] == "overdue"
        assert b"The invitation to Families was planned for" in page.content
        assert home.context["dashboard"]["next_mail"]["kind"] == "initial"
        stop(item.campaign, definition=invitation)
        page, home = pages()
    assert page.status_code == home.status_code == 200
    assert page.context["invitation_at"] is None
    assert b"data-planned-invitation" not in page.content
    following = home.context["dashboard"]["next_mail"]
    assert (following["kind"], following["held"]) == ("reminder", "ahead")
    assert following["due_at"] > due
    # Nor would another pause hold up the stopped invitation (#4479).
    live = Campaign.objects.get()
    for moment in (due - timedelta(hours=1), due + timedelta(hours=1)):
        with campaign_clock(moment):
            (waiting,) = held_by_a_pause(live, moment)
        assert waiting["kind"] == "reminder"


@pytest.mark.parametrize("slot", ["initial", "reminder"])
def test_every_schedulable_email_previews_in_a_testing_draft(campaign_test, slot):
    """Each mail type New scheduled email adds opens its test page.

    Report emails replaced the digests (#1786), so New adds Family mail only.
    """
    service, browser, _path, _ = campaign_test
    campaign = Campaign.objects.get()
    template = content(str(campaign.pk), kind="email", slot=slot)
    assert (
        campaign_builders.change(
            service.store,
            service.store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **template}],
        ).state
        == "applied"
    )
    with web_login():
        # The New scheduled email page offers every email with its test link.
        page = browser.get(reverse("admin:schedule_new"))
        assert page.status_code == 200
        test_path = reverse("admin:campaign_mail", args=[template["id"]])
        assert f'data-test-url="{test_path}"'.encode() in page.content
        assert b"data-test-note" not in page.content
        # So does Pages and emails, whose link says Preview when no schedule
        # sends the email (#4168).
        listed = browser.get(reverse("admin:content_catalog") + "?tab=emails")
        assert f'<a href="{test_path}">Preview<'.encode() in listed.content
        assert b"email-test-closed" not in listed.content
        preview = browser.get(test_path)
        assert preview.status_code == 200, preview.content
        assert preview.context["form"]["preview_token"].value()


def test_live_campaign_offers_no_test_of_unsaved_text_until_paused(scheduled):
    """Send a test of this text (#446) follows the same admission as the link.

    While live delivery runs, New draws the button's reason (data-closed)
    and the server refuses a send with the same explanation; pausing opens
    both. Nothing is queued while it is refused.
    """
    from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    item = scheduled
    new_page = reverse("admin:schedule_new")
    send = reverse("admin:schedule_email_test")
    revision = commands.page(*item.arguments)["test_template"]
    values = {
        "template_version": revision,
        "subject": "Edited",
        "html": "<p>{{ family_code }} {{ family_url }}</p>",
        "generate_text": "on",
    }
    tests = CampaignMailTest.objects.count()
    with web_login():
        entry = item.browser.get(new_page)
        # The New page sets the CSRF cookie: the fixture opens no Admin page
        # since the Prepare Family links page retired (#1585).
        values["csrfmiddlewaretoken"] = item.browser.cookies["pk_admin_csrf"].value
        assert f'data-closed="{NOT_OPEN}"'.encode() in entry.content
        refused = item.browser.post(send, values)
        assert refused.status_code == 404, refused.content
        assert refused.json()["refusal"]["message"] == NOT_OPEN
        assert CampaignMailTest.objects.count() == tests
        _, token = commands.preview_pause(*item.arguments, reason="Check sender")
        commands.confirm(*item.arguments, token=token)
        entry = item.browser.get(new_page)
        assert b"data-closed" not in entry.content
        # Paused, the same text is sent: to the Testing recipient only,
        # with the sample's fictional Family values.
        values["html"] = (
            "<p>For {{ family_name }}: {{ family_code }} {{ family_url }}</p>"
        )
        sent = item.browser.post(send, values)
        assert sent.status_code == 200, sent.content
    row = CampaignMailTest.objects.latest("created_at")
    assert CampaignMailTest.objects.count() == tests + 1
    assert str(row.template.record_id) == str(revision)
    recipient = SystemConfiguration.objects.get().testing_recipient
    assert recipient and row.mail["recipient"] == recipient
    for body in (row.mail["html"], row.mail["text"]):
        assert "For Sample" in body and "sample-household-link" in body
        assert "{{" not in body
