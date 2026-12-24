"""The schedule reviews of an email whose send time has passed (#3740).

Through real Admin sessions, with the campaign, its pause, go-live's catch-up
and its send stops read from PostgreSQL: New with Once, an ordinary Edit, an
Edit that keeps a passed time, a series edit and the date-change review each
say when the email goes out, and Apply still accepts what it accepted. The
clock the review reads is pinned, as in
``test_schedule_apply_recheck_postgresql.py``. The words of every state are in
``test_schedule_past_sends.py``, without a database.
"""

# ruff: noqa: F811 -- imported pytest fixtures are injected by name.

from datetime import UTC, datetime, timedelta
from html import unescape
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import campaign_wizard
from parishkit.stewardship.campaigns.runtime_models import ActivationCatchUpDemand

from .auth_builders import signed_in
from .campaign_builders import complete_empty_catchup
from .response_builders import activate_response_service
from .test_admin_generic_campaign_postgresql import generic, reviewed
from .test_campaign_series_postgresql import FIRST, reminder, series_deployment
from .test_campaign_views_postgresql import apply, post
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_outbox_boundaries_postgresql import control
from .test_parish_views_postgresql import token
from .test_schedule_apply_recheck_postgresql import clock  # noqa: F401
from .test_schedule_entry_postgresql import LIST, NEW, definition, entry, setup
from .test_schedule_series_page_postgresql import edit_post
from .test_schedule_views_postgresql import fields as window_fields
from .test_schedule_views_postgresql import setup as campaign_with_reminder
from .test_system_health_postgresql import insert_row

pytestmark = pytest.mark.django_db(transaction=True)

# 8:00 AM in New York on October 25, 2054, the saved reminder's day.
MORNING = datetime(2054, 10, 25, 12, tzinfo=UTC)
# 9:05 AM in New York on the invitation's day: its 9:00 AM has passed.
INVITED = datetime(2054, 10, 1, 13, 5, tzinfo=UTC)
LINKS = "It goes out once the campaign's Family links are made, to the Testing"
AT_ONCE = "It goes out right after this change is applied, to the "
UNTRUE = ("No more sends", "it does not send any email", "nothing is sent now")


@pytest.fixture
def reviews(monkeypatch):
    """New and Edit show their review: inside the campaign wizard, which a
    Testing draft is in, they save directly instead (#1404)."""
    monkeypatch.setattr(campaign_wizard, "shown", lambda *_, **__: False)


def text_of(response):
    """An accepted review's text, with none of the untrue sentences."""
    assert response.status_code == 200, response.content
    text = unescape(response.content.decode())
    assert not any(words in text for words in UNTRUE)
    assert 'id="schedule-review-past"' in text
    return text


def test_edit_and_new_in_setup_say_the_email_waits_and_still_apply(
    auth_service, google, clock, reviews
):
    """A draft without its Family links: the email waits for them, and Apply
    accepts the passed time as before."""
    store = auth_service.store
    _, emails = setup(store)
    browser, _ = signed_in()
    clock.at(MORNING)
    fields = {"date": "2054-10-25", "template_version": emails["reminder"]["id"]}
    row = definition("reminder")
    review = post(
        browser,
        f"/admin/campaign/schedules/{row.pk}/",
        entry(store, time="07:00", **fields),
    )
    text = text_of(review)
    assert LINKS in text and "Once you go live" in text
    assert "data-review-accept" not in text and "data-pk-confirm" not in text
    added = post(browser, NEW, entry(store, kind="reminder", time="07:30", **fields))
    text = text_of(added)
    assert LINKS in text and 'data-review-title="Add this scheduled email?"' in text
    apply(store, post(browser, LIST, {"action": "confirm", "preview": token(review)}))
    row.refresh_from_db()
    assert row.current_revision.values["time"] == "07:00:00"


def test_a_time_still_ahead_keeps_the_usual_words(auth_service, google, clock, reviews):
    """No notice, and the confirmation's own sentence."""
    store = auth_service.store
    _, emails = setup(store)
    browser, _ = signed_in()
    clock.at(MORNING)
    review = post(
        browser,
        NEW,
        entry(
            store,
            kind="reminder",
            date="2054-10-25",
            time="08:30",
            template_version=emails["reminder"]["id"],
        ),
    )
    text = review.content.decode()
    assert review.status_code == 200 and "nothing is sent now" in text
    assert "schedule-review-past" not in text


def test_a_series_edits_own_reminder_is_named(auth_service, google, clock):
    """The edited reminder, removed and added again with a passed time."""
    store = auth_service.store
    series_deployment(store)
    browser, _ = signed_in()
    clock.at(datetime(2054, 10, 18, 12, tzinfo=UTC))
    identifier = reminder(store, FIRST)
    fields = edit_post(store, identifier, time="07:00") | {"series-scope": "following"}
    text = text_of(post(browser, f"/admin/campaign/schedules/{identifier}/", fields))
    assert text.count("This email's send time has passed: Reminder (") == 1


def test_a_new_time_zone_names_the_email_it_puts_in_the_past(
    auth_service, google, clock
):
    """9:00 AM in New York is 8:00 AM there once the draft is in Halifax."""
    store = auth_service.store
    campaign, path = campaign_with_reminder(store)
    browser, _ = signed_in()
    clock.at(datetime(2054, 10, 1, 12, 30, tzinfo=UTC))
    data, _ = window_fields(store, campaign)
    review = post(browser, path, data | {"window-timezone": "America/Halifax"})
    text = text_of(review)
    assert "send time has passed: Initial invitation (" in text and LINKS in text


def invitation_edit(harness, browser, time="09:00"):
    """Review an Edit of the harness's invitation to ``time`` on its day."""
    row = definition("initial")
    return post(
        browser,
        f"/admin/campaign/schedules/{row.pk}/",
        entry(
            harness.service.store,
            date="2054-10-01",
            time=time,
            template_version=row.current_revision.values["template_version"],
        ),
    )


def test_a_rehearsals_email_goes_to_the_testing_recipient(family_mail, google, clock):
    """Testing with its links: at once, or when Testing email resumes."""
    browser, _ = signed_in()
    clock.at(INVITED)
    text = text_of(invitation_edit(family_mail, browser, "09:01"))
    assert AT_ONCE + "Testing recipient only, for the Families still owed it" in text
    assert "data-irreversible-caution" in text
    assert 'data-review-accept="Apply and send"' in text
    # The command line's Apply needs --yes only while it sends (#3772).
    assert 'data-pk-confirm="destructive"' in text
    control(family_mail.campaign, "pause")
    text = text_of(invitation_edit(family_mail, browser, "09:01"))
    assert "Testing email is paused, so it goes out when Testing email" in text
    assert "data-pk-confirm" not in text


def test_a_live_campaigns_email_follows_golives_preparation_and_the_pause(
    family_mail, google, clock
):
    """Production: after go-live's catch-up, at once, or when mail resumes."""
    harness = activate_response_service(family_mail)
    browser, _ = signed_in()
    clock.at(INVITED)
    assert ActivationCatchUpDemand.objects.filter(completed_at__isnull=True).exists()
    text = text_of(invitation_edit(harness, browser, "09:01"))
    assert "Go-live is still preparing the mail already due." in text
    complete_empty_catchup(harness.campaign, uuid4())
    text = text_of(invitation_edit(harness, browser, "09:01"))
    assert AT_ONCE + "Families still owed it, and cannot be recalled." in text
    assert "data-irreversible-caution" in text
    assert 'data-review-title="Apply this change and send email now?"' in text
    assert 'data-pk-confirm="destructive"' in text
    # One held sender of two holds nothing; both do. The rows report at the
    # pinned clock, which the review compares them with.
    ago = datetime.now(UTC) - INVITED
    insert_row("mail-dispatch", sender="halted", age=ago)
    insert_row("mail-dispatch", process="mail", sender="running", age=ago)
    text = text_of(invitation_edit(harness, browser, "09:01"))
    assert AT_ONCE + "Families still owed it, and cannot be recalled." in text
    later = ago - timedelta(seconds=30)
    insert_row("mail-dispatch", process="mail", sender="halted", age=later)
    text = text_of(invitation_edit(harness, browser, "09:01"))
    assert "Mail sending is on hold (System health says why)." in text
    assert "data-irreversible-caution" in text
    control(harness.campaign, "pause")
    text = text_of(invitation_edit(harness, browser, "09:01"))
    assert "Campaign email is paused, so it goes out when mail resumes" in text
    assert "data-pk-confirm" not in text
    assert "data-irreversible-caution" not in text


def test_the_host_command_reads_the_same_notice(
    auth_service, google, clock, reviews, monkeypatch, tmp_path
):
    """``pk-admin post`` of the Edit form answers with the page's notice."""
    store = auth_service.store
    setup(store)
    run, secret, _ = generic(auth_service, monkeypatch, tmp_path)
    clock.at(MORNING)
    identifier = definition("reminder").pk
    code, edit, _ = run(
        "get", "schedule_edit", f"schedule_id={identifier}", secret=secret
    )
    assert code == 0, edit
    review = reviewed(run, secret, edit, "schedule-entry-form", "schedule-time=07:00")
    assert any(LINKS in notice["text"] for notice in review["notices"]), review
