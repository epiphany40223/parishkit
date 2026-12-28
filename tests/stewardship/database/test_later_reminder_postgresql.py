"""No earlier reminder is sent once a later one reached the Family (#4143, #4145).

A Production campaign has two reminders. The mail service refuses Family 1's
first one, and the second goes out at its time. Whether the first can still be
sent again then depends on what became of the second: not once it was delivered
or may have arrived, but still when it failed too. Sent mail's boxes, a review
made before, the email's page and the command itself all say the same, under the
web login's exact grants. Nor do planning, dispatch and a resume send it, after a
change of its text or time or Send to the rest (#4145), under theirs.
"""

from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from parishkit.stewardship.accounts import admin_editing, content_views
from parishkit.stewardship.accounts.content_forms import revision_patch
from parishkit.stewardship.accounts.past_sends import LATER_REMINDER_SKIPS
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.restore_review import (
    later_reminder_reached,
    message_overtaken,
    overtaken_reminders,
)
from parishkit.stewardship.campaigns.runtime import _now
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.schedules import occurrence_key
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import delivery_bulk, delivery_reach, delivery_views
from parishkit.stewardship.jobs.delivery_reads import LATER_REMINDER_TEXT
from parishkit.stewardship.jobs.delivery_resolution import LaterReminder
from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution
from parishkit.stewardship.jobs.send_progress import (
    count_send,
    owed_afresh,
    owed_statement,
)

from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .campaign_builders import campaign_clock
from .earlier_guards import FILES
from .plan_work import rows_visited
from .task_logins import web_login
from .test_bulk_try_again_postgresql import apply, left_out, review
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    families,
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import (  # noqa: F401
    add_reminder,
    invite,
    invited,
)
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import (
    PAGE,
    install,
    made_at,
    offer_state,
    pending_change,
    post,
    prepare_each,
    send_everything,
)
from .test_family_send_stop_postgresql import stop
from .test_outbox_boundaries_postgresql import control
from .test_reminder_again_postgresql import edit, emails, family_one
from .test_schedule_past_sends_postgresql import new_text
from .test_send_progress_postgresql import explain
from .test_send_rest_after_reminder_postgresql import (
    add_second_reminder,
    recovery_rows,
    reminder,
)
from .test_stuck_mail_postgresql import administrator, resolve

pytestmark = pytest.mark.django_db(transaction=True)
HOUR = timedelta(hours=1)


def send_due(harness, path, provider, status, at):
    """Send what is due at ``at``: the mail service answers ``status`` to Family
    1's email and takes every other Family's."""
    with campaign_clock(at):
        plan()
        prepare_all(harness)
        mine = str(ScheduleOccurrence.objects.get(outbox_id=emails()[-1].pk).pk)

        def on_call(_count):
            """Look whose email this is."""
            own = str(provider.keys[-1]) == mine
            provider.status = status if own else Status.ACCEPTED

        provider.on_call = on_call
        send_all(harness, path)


@pytest.fixture
def two_reminders(invited, auth_service, google, monkeypatch):  # noqa: F811
    """Family 1's first reminder failed, the others' went out. Yields the harness,
    the key path, the provider, a browser, the second reminder's due time and
    ``go(status, at)``, which sends the reminder due then and answers so to
    Family 1's email."""
    harness, path, provider, first_at = invited
    second_at = add_second_reminder(harness, "2054-10-05")
    browser, _ = signed_in()
    monkeypatch.setattr(
        delivery_views,
        "_retry_inputs",
        lambda purpose: dict(
            general=harness.rings.general,
            public=harness.rings.public,
            public_origin="http://localhost:8000",
        ),
    )

    def go(status, at):
        """Send the reminder due then."""
        send_due(harness, path, provider, status, at)

    go(Status.PERMANENT, first_at)
    (first,) = emails()
    assert first.state == "permanent_failure"
    return harness, path, provider, browser, second_at, go


def agree(*overtaken):
    """Family 1's overtaken reminders are these: by Sent mail's rule for each of
    its emails, and by the statement that planning and the counts ask."""
    late = {definition.pk for definition in overtaken}
    for email in emails():
        row = ScheduleOccurrence.objects.get(outbox_id=email.pk)
        assert message_overtaken(email.pk) is (row.definition_id in late)
    definitions = list(
        ScheduleDefinition.objects.filter(
            kind="reminder", current_revision__isnull=False
        )
    )
    scope = row.mode, row.target, row.production_cycle
    assert overtaken_reminders(definitions, *scope) == late


def boxes():
    """The emails that Send again covers now."""
    with web_login():
        return [row["id"] for row in delivery_bulk.candidates("retry_failed")]


def page_of(browser, message):
    """The email's page."""
    with web_login():
        answer = browser.get(reverse("admin:delivery", args=[message.pk]))
    assert answer.status_code == 200
    return answer.content.decode()


OFFER = 'name="action" value="retry_failed"'


@pytest.mark.parametrize(
    ("second", "state"),
    [(Status.ACCEPTED, "delivered"), (Status.UNKNOWN, "delivery_unknown")],
)
def test_not_after_a_later_one_reached_the_family(two_reminders, second, state):
    """Offered until then, and nowhere afterwards."""
    harness, path, provider, browser, second_at, go = two_reminders
    (first,) = emails()
    with campaign_clock(second_at - HOUR):
        assert boxes() == [first.pk]
        assert OFFER in page_of(browser, first)
        reviewed = review(browser, first.pk, kind="retry_failed")
        assert reviewed.status_code == 200
    go(second, second_at)
    first, later = emails()
    assert (first.state, later.state) == ("permanent_failure", state)
    keys = [
        str(ScheduleOccurrence.objects.get(outbox_id=email.pk).pk)
        for email in (first, later)
    ]
    with campaign_clock(second_at + HOUR):
        assert boxes() == []
        agree(reminder(0))
        chosen = review(browser, kind="retry_failed", scope="matching")
        assert chosen.status_code == 409
        # The review from before: the email is left out, with its reason.
        assert left_out(apply(browser, reviewed)) == {"later_reminder": 1}
        page = page_of(browser, first)
        assert OFFER not in page and escape(str(LATER_REMINDER_TEXT)) in page
        with pytest.raises(LaterReminder):
            resolve(harness, administrator(), first, "retry_failed")
        assert not DeliveryResolution.objects.exists()
    # An unsure outcome ends its batch, so other Families' emails may still go.
    with campaign_clock(second_at + HOUR):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert [[str(key) for key in provider.keys].count(key) for key in keys] == [1, 1]


def test_still_after_a_later_one_failed_too(two_reminders):
    """The Family has neither, so both can be sent again."""
    *_, browser, second_at, go = two_reminders
    go(Status.PERMANENT, second_at)
    first, later = emails()
    assert {first.state, later.state} == {"permanent_failure"}
    with campaign_clock(second_at + HOUR):
        assert boxes() == [first.pk, later.pk]
        agree()
        assert OFFER in page_of(browser, first)


@pytest.mark.parametrize(
    "column", ["production_cycle", "mode"], ids=["another cycle", "another mode"]
)
def test_only_a_reminder_of_the_same_send_counts(two_reminders, column):
    """One that went out in Testing, or before Production began again, doesn't
    make this one late. The later reminder itself is never late."""
    *_, second_at, go = two_reminders
    go(Status.ACCEPTED, second_at)
    first, later = emails()
    second = ScheduleOccurrence.objects.get(outbox_id=later.pk)
    earlier = ScheduleOccurrence.objects.get(outbox_id=first.pk)
    # The rule that a restore's "Send these again" asks is the same one.
    rule = (ScheduleDefinition.objects.get(pk=earlier.definition_id), "production")
    assert later_reminder_reached(*rule, earlier.target, earlier.due_at)
    assert not later_reminder_reached(
        second.definition, "production", second.target, second.due_at
    )
    changed = {
        "production_cycle": "production_cycle=production_cycle+1",
        "mode": "mode='testing', routing='testing_override', production_cycle=0",
    }[column]
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE stewardship_schedule_occurrence SET {changed} WHERE id=%s",
            [second.pk],
        )
    with campaign_clock(second_at + HOUR):
        assert boxes() == [first.pk]
        assert not message_overtaken(first.pk)
        assert not overtaken_reminders(
            [reminder(0), reminder(1)],
            "production",
            earlier.target,
            earlier.production_cycle,
        )


def change_first(harness, how, at):
    """``change_reminder`` of the first reminder."""
    return change_reminder(harness, reminder(0), how, at)


def change_reminder(harness, first, how, at):
    """Change the reminder ``first`` at ``at``, after its time: its text, or its
    date to one passed too, to now as Send to the rest dates it, or to one ahead."""
    if how == "text":
        document = harness.service.store.active().document()
        previous = next(
            row
            for row in document["sections"]["content"]
            if row["id"] == first.current_revision.values["template_version"]
        )
        patch, _ = revision_patch(
            document,
            harness.campaign,
            previous,
            previous["values"] | {"subject": "A corrected subject"},
        )
    else:
        local = at.astimezone(ZoneInfo(harness.campaign.active_configuration.timezone))
        values = {
            "date": {"date": "2054-10-04"},
            "rest": {"date": f"{local:%Y-%m-%d}", "time": f"{local:%H:%M:00}"},
            "ahead": {"date": "2054-10-08"},
        }
        patch = [
            {
                "operation": "update",
                "section": "schedules",
                "id": str(first.pk),
                "values": values[how],
            }
        ]
    receipt = pending_change(harness, patch)
    assert install(harness, receipt.request_id).state == "applied"
    changed = ScheduleDefinition.objects.select_related("current_revision").get(
        pk=first.pk
    )
    assert changed.current_revision_id != first.current_revision_id
    assert (changed.current_revision.due_at > at) is (how == "ahead")
    made_at(changed, at)
    return changed


def figures(harness, definition, mode="production"):
    """The Family send panel's counts of a reminder's current send."""
    harness.campaign.refresh_from_db()
    cycle = harness.campaign.production_cycle if mode == "production" else 0
    return count_send(
        harness.campaign.pk,
        definition.pk,
        definition.current_revision_id,
        "reminder",
        mode,
        cycle,
        _now(),
    )


def owed(harness, definition):
    """The Families that a new version of a reminder is owed, and the times of
    the reminders that the emails' pages still promise Family 1."""
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=harness.campaign.pk
    )
    with web_login():
        return owed_afresh(
            campaign.pk,
            definition.pk,
            "reminder",
            "production",
            campaign.production_cycle,
        ), delivery_reach._owed_reminders(campaign, family_one())


@contextmanager
def later_one_hidden():
    """Family 1's later reminder as if it went out in Testing, so that nothing
    speaks against the earlier one: a race that no lock allows."""
    later = ScheduleOccurrence.objects.get(outbox_id=emails()[1].pk)

    def move(mode, routing, cycle):
        """Write the send that the later one belongs to."""
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_schedule_occurrence SET mode=%s,routing=%s,"
                "production_cycle=%s WHERE id=%s",
                [mode, routing, cycle, later.pk],
            )

    move("testing", "testing_override", 0)
    try:
        yield
    finally:
        move(later.mode, later.routing, later.production_cycle)


def test_each_of_three_reminders_is_measured_by_its_own_time(two_reminders):
    """The second reached Family 1, the first and the third failed: only the third
    is still owed, also once the first is sent to the rest after the third's time."""
    harness, path, provider, _, second_at, go = two_reminders
    third_at = add_second_reminder(harness, "2054-10-07")
    first, second, third = (reminder(index) for index in range(3))
    go(Status.ACCEPTED, second_at)
    go(Status.PERMANENT, third_at)
    now, sent = third_at + HOUR, len(provider.calls)
    provider.status, provider.on_call = Status.ACCEPTED, None
    with campaign_clock(now):
        agree(first)
        assert boxes() == [emails()[-1].pk]
        assert owed(harness, change_reminder(harness, first, "rest", now))[0] == 0
    now += HOUR
    with campaign_clock(now):
        third = change_reminder(harness, third, "rest", now)
        assert owed(harness, third)[0] == 1
        send_everything(harness, path)
        agree(first, second)
    assert len(provider.calls) == sent + 1
    row = ScheduleOccurrence.objects.get(outbox_id=emails()[-1].pk)
    assert row.revision_id == third.current_revision_id


@pytest.mark.parametrize("paused", [False, True], ids=["planning", "resume"])
def test_an_unused_row_waits_while_the_later_one_is_unsure(two_reminders, paused):
    """Neither the resume's plan nor planning skips it before the later one is
    settled; recorded as not sent, the earlier one goes."""
    harness, path, _provider, _, second_at, go = two_reminders
    old = ScheduleOccurrence.objects.get(outbox_id=emails()[0].pk)
    go(Status.UNKNOWN, second_at)
    now = second_at + HOUR
    with campaign_clock(now):
        changed = change_first(harness, "date", now)
        key = occurrence_key(
            changed.current_revision_id,
            old.mode,
            old.target,
            old.slot,
            production_cycle=old.production_cycle,
        )
        copy_rows(
            ScheduleOccurrence,
            old.pk,
            1,
            id="gen_random_uuid()",
            revision_id=f"'{changed.current_revision_id}'",
            due_at=f"'{changed.current_revision.due_at.isoformat()}'",
            occurrence_key=f"'{key}'",
            state="'pending'",
            reason="''",
            version="1",
            task_id="NULL",
            outbox_id="NULL",
            worker_id="NULL",
            fence="0",
            attempts="0",
        )
        if paused:
            control(harness.campaign, "pause")
            key = family_one().pk, changed.pk
            assert recovery_rows()[key] == ("delivery_unresolved", "blocked", True)
            return
        plan()
        row = ScheduleOccurrence.objects.get(revision_id=changed.current_revision_id)
        assert row.state == "pending"
        resolve(harness, administrator(), emails()[1], "confirm_unsent")
        send_everything(harness, path)
    assert emails()[-1].state == "delivered"
    row.refresh_from_db()
    assert row.state == "succeeded"


@pytest.mark.parametrize("how", ["text", "date", "rest", "removed"])
def test_a_change_sends_no_earlier_one_after_a_later_one(two_reminders, how):
    """Planning skips the first reminder for the Family that has the second
    (#4145), whichever change gives the first a new version, even if the second
    was removed since. No count or page promises it, and its send isn't open."""
    harness, path, provider, _, second_at, go = two_reminders
    go(Status.ACCEPTED, second_at)
    sent = len(provider.calls)
    now = second_at + HOUR
    with campaign_clock(now):
        if how == "removed":
            later = {"section": "schedules", "id": str(reminder(1).pk)}
            edit(harness, {"operation": "remove", **later})
        changed = change_first(harness, "date" if how == "removed" else how, now)
        assert owed(harness, changed) == (0, [])
        assert not figures(harness, changed).in_progress
        send_everything(harness, path)
        assert not figures(harness, changed).in_progress
    assert len(provider.calls) == sent
    assert [email.state for email in emails()] == ["permanent_failure", "delivered"]
    # Nothing is recorded, so the older one could still go (next test).
    assert not ScheduleOccurrence.objects.filter(
        revision_id=changed.current_revision_id
    ).exists()


@pytest.mark.parametrize("second", ["failed", "stopped", "not sent"])
def test_a_change_sends_it_when_no_later_one_reached_the_family(two_reminders, second):
    """The second reminder failed, was stopped before it went, or was not sure to
    have arrived until it was recorded as not sent: the first still goes."""
    harness, path, provider, _, second_at, go = two_reminders
    now = second_at + HOUR
    if second == "stopped":
        with campaign_clock(second_at):
            plan()
            stop(harness.campaign, definition=reminder(1))
    else:
        go(Status.UNKNOWN if second == "not sent" else Status.PERMANENT, second_at)
    with campaign_clock(now):
        changed = change_first(harness, "date", now)
        if second == "not sent":
            sent = len(provider.calls)
            assert owed(harness, changed)[0] == 0
            plan()
            prepare_each(harness)
            assert len(emails()) == 2
            resolve(harness, administrator(), emails()[1], "confirm_unsent")
        assert owed(harness, changed)[0] == 1
        send_everything(harness, path)
    last = emails()[-1]
    assert last.state == "delivered"
    key = ScheduleOccurrence.objects.get(outbox_id=last.pk)
    assert key.revision_id == changed.current_revision_id
    if second == "not sent":
        # The other Families' second reminder waited for the uncertain one.
        assert len(provider.calls) > sent


def test_one_moved_past_the_later_one_is_the_later_one(two_reminders):
    """By due time: moved to a time still ahead, the first reminder comes after
    the second, so the Family without it gets it then."""
    harness, path, provider, _, second_at, go = two_reminders
    go(Status.ACCEPTED, second_at)
    sent = len(provider.calls)
    now = second_at + HOUR
    with campaign_clock(now):
        changed = change_first(harness, "ahead", now)
        send_everything(harness, path)
    assert len(provider.calls) == sent
    with campaign_clock(changed.current_revision.due_at):
        assert figures(harness, changed).remaining == 1
        send_everything(harness, path)
        assert not figures(harness, changed).in_progress
    assert len(provider.calls) == sent + 1 and emails()[-1].state == "delivered"


@pytest.fixture
def late_rest(two_reminders):
    """Family 1's second reminder failed too; then the first one was sent to the
    rest, after the second one's time, and reached it. Yields what
    ``two_reminders`` does, but the time two hours later instead of the second
    reminder's, and both reminders instead of ``go``."""
    harness, path, provider, browser, second_at, go = two_reminders
    first, second = reminder(0), reminder(1)
    go(Status.PERMANENT, second_at)
    with campaign_clock(second_at + HOUR):
        change_reminder(harness, first, "rest", second_at + HOUR)
        provider.status, provider.on_call = Status.ACCEPTED, None
        send_everything(harness, path)
    assert [email.state for email in emails()] == [
        "permanent_failure",
        "permanent_failure",
        "delivered",
    ]
    return harness, path, provider, browser, second_at + 2 * HOUR, first, second


@pytest.mark.parametrize("how", ["rest", "text", "moved"])
def test_the_newer_one_still_goes_after_a_late_older_one(late_rest, how):
    """The first one keeps its own time however late it was sent, so the second is
    still owed: Sent mail offers it, the counts and planning send it, and the first
    never goes again. So also once the first was moved to a time ahead."""
    harness, path, provider, browser, now, first, second = late_rest
    moved = how == "moved"
    with campaign_clock(now):
        assert boxes() == [emails()[1].pk]
        assert OFFER in page_of(browser, emails()[1])
        agree()
        if moved:
            change_reminder(harness, first, "ahead", now)
            how = "rest"
        changed = change_reminder(harness, second, how, now)
        assert owed(harness, changed)[0] == 1
        assert figures(harness, changed).remaining == 1
        sent = len(provider.calls)
        send_everything(harness, path)
        assert len(provider.calls) == sent + 1
        assert not figures(harness, changed).in_progress
        if how == "rest":
            assert overtaken_reminders(
                [first, second],
                "production",
                f"family:{family_one().pk}",
                harness.campaign.production_cycle,
            ) == (set() if moved else {first.pk})
    last = emails()[-1]
    assert last.state == "delivered"
    row = ScheduleOccurrence.objects.get(outbox_id=last.pk)
    assert row.revision_id == changed.current_revision_id


def test_a_resume_sends_the_newer_one_after_a_late_older_one(late_rest):
    """The resume's plan compares the reminders' own times too."""
    harness, _path, _provider, _, now, _first, second = late_rest
    control(harness.campaign, "pause")
    with campaign_clock(now):
        change_reminder(harness, second, "rest", now)
        key = family_one().pk, second.pk
        assert recovery_rows()[key] == ("", "selected", False)


@pytest.mark.parametrize("paused", [False, True], ids=["planning", "resume"])
def test_a_waiting_newer_one_goes_before_the_older_sent_to_the_rest(
    two_reminders, paused
):
    """The second reminder's email is prepared but not sent (mail was held) when the
    first is sent to the rest: the Family gets the second, and the first merges
    into it, in planning and in the resume's plan."""
    harness, path, _provider, _, second_at, _go = two_reminders
    first, second = reminder(0), reminder(1)
    with campaign_clock(second_at):
        plan()
        prepare_all(harness)
    waiting = emails()[-1]
    assert waiting.state == "pending"
    if paused:
        control(harness.campaign, "pause")
    with campaign_clock(second_at + HOUR):
        first = change_reminder(harness, first, "rest", second_at + HOUR)
        if paused:
            plans, family = recovery_rows(), family_one().pk
            assert plans[family, second.pk][:2] == ("", "selected")
            assert plans[family, first.pk][:2] == ("", "coalesced")
            return
        send_everything(harness, path)
    waiting.refresh_from_db()
    assert waiting.state == "delivered" and emails()[-1].pk == waiting.pk
    row = ScheduleOccurrence.objects.get(revision_id=first.current_revision_id)
    assert row.state == "coalesced"


def test_send_to_the_rest_leaves_the_family_out(two_reminders):
    """Its line offers a stopped first reminder to the Family without it, until
    the second one reaches that Family."""
    harness, _path, _provider, browser, second_at, go = two_reminders
    with campaign_clock(second_at - HOUR):
        stop(harness.campaign, definition=reminder(0))
        page = browser.get(PAGE).content.decode()
        assert offer_state(page) == "ready" and "1 Family not reached." in page
    go(Status.ACCEPTED, second_at)
    with campaign_clock(second_at + HOUR):
        assert owed(harness, reminder(0)) == (0, [])
        assert offer_state(browser.get(PAGE).content.decode()) == "nobody"


def test_a_stopped_one_names_the_later_reminder_not_the_stop(two_reminders):
    """Send to the rest, which the stop's words name, leaves the Family out: so the
    failed email's page, the command and a review made before say that."""
    harness, _path, _provider, browser, second_at, go = two_reminders
    (first,) = emails()
    with campaign_clock(second_at - HOUR):
        reviewed = review(browser, first.pk, kind="retry_failed")
        stop(harness.campaign, definition=reminder(0))
    go(Status.ACCEPTED, second_at)
    with campaign_clock(second_at + HOUR):
        page = page_of(browser, first)
        assert escape(str(LATER_REMINDER_TEXT)) in page
        assert "This send was stopped" not in page
        assert left_out(apply(browser, reviewed)) == {"later_reminder": 1}
        with pytest.raises(LaterReminder):
            resolve(harness, administrator(), first, "retry_failed")


def test_the_preview_counts_the_others_and_says_who_is_left_out(two_reminders):
    """Neither reminder reached Family 1; another Family lacks the first but has
    the second. Send to the rest of the first emails Family 1 alone."""
    harness, _path, _provider, browser, second_at, go = two_reminders
    first = reminder(0)
    with campaign_clock(second_at - HOUR):
        stop(harness.campaign, definition=first)
    go(Status.PERMANENT, second_at)
    mine = f"family:{family_one().pk}"
    other = ScheduleFulfillment.objects.filter(definition=first).exclude(target=mine)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM stewardship_schedule_fulfillment WHERE id=%s",
            [other.first().pk],
        )
    with campaign_clock(second_at + HOUR):
        preview = post(browser, action="rest_preview").content.decode()
    assert "Families who get it: 1" in preview
    assert "So do Families that a later reminder has reached, or may have." in preview


def test_the_review_of_a_new_text_says_whom_a_sent_reminder_skips(
    two_reminders, monkeypatch
):
    """Also when every Family without it has a later one, so that no notice says
    that it goes out; and while Family 1 is still owed it, the notice says it."""
    harness, _path, _provider, browser, second_at, go = two_reminders
    template = reminder(0).current_revision.values["template_version"]

    def reviewed(at):
        """The review of another subject of both reminders' email at ``at``."""
        monkeypatch.setattr(admin_editing, "database_now", lambda: at)
        monkeypatch.setattr(content_views, "timezone", SimpleNamespace(now=lambda: at))
        with campaign_clock(at):
            return new_text(harness, browser, "Another subject", template)

    text = reviewed(second_at - HOUR)
    assert "Right now that is 1 Family." in text
    assert text.count(LATER_REMINDER_SKIPS) == 2
    go(Status.ACCEPTED, second_at)
    text = reviewed(second_at + HOUR)
    assert "Right now that is" not in text
    assert text.count(LATER_REMINDER_SKIPS) == 1


def test_a_prepared_email_is_cancelled_and_says_why(two_reminders):
    """Dispatch asks the rule again. The panel counts the email as Not needed,
    and its page says that a later reminder came first."""
    harness, path, provider, browser, second_at, go = two_reminders
    go(Status.ACCEPTED, second_at)
    sent = len(provider.calls)
    now = second_at + HOUR
    with campaign_clock(now):
        changed = change_first(harness, "date", now)
        with later_one_hidden():
            plan()
            prepare_each(harness)
            assert figures(harness, changed).remaining == 1
        email = emails()[-1]
        assert email.state == "pending"
        single(harness, path, email.task_id)
        counts = figures(harness, changed)
        assert (counts.not_needed, counts.in_progress) == (1, False)
        email = emails()[-1]
        assert (email.state, email.reason) == ("cancelled", "later_reminder")
        assert len(provider.calls) == sent
        said = "a later reminder had reached the Family, or may have."
        assert said in page_of(browser, email)
    row = ScheduleOccurrence.objects.get(outbox_id=email.pk)
    assert (row.state, row.reason) == ("skipped", "later_reminder")


def test_a_resume_and_planning_skip_an_unused_row(two_reminders):
    """Paused: the resume's plan makes nothing of the first reminder for the
    Family, and skips a row made before, as planning then does."""
    harness, _path, _provider, _, second_at, go = two_reminders
    go(Status.ACCEPTED, second_at)
    control(harness.campaign, "pause")
    now = second_at + HOUR
    with campaign_clock(now):
        changed = change_first(harness, "date", now)
        key = family_one().pk, changed.pk
        assert key not in recovery_rows()
        with later_one_hidden():
            assert recovery_rows()[key] == ("", "selected", False)
            plan()
        assert recovery_rows()[key] == ("later_reminder", "skipped", True)
        plan()
    row = ScheduleOccurrence.objects.get(revision_id=changed.current_revision_id)
    assert (row.state, row.reason) == ("skipped", "later_reminder")


def test_a_rehearsal_follows_the_same_rule(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """Testing mode shows what Production does."""
    harness, path = families
    signed_in()
    harness, provider = invite(harness, path, monkeypatch, production=False)
    first_at = add_reminder(harness)
    second_at = add_second_reminder(harness, "2054-10-05")
    send_due(harness, path, provider, Status.PERMANENT, first_at)
    send_due(harness, path, provider, Status.ACCEPTED, second_at)
    sent = len(provider.calls)
    now = second_at + HOUR
    with campaign_clock(now):
        changed = change_first(harness, "text", now)
        assert not figures(harness, changed, "testing").in_progress
        send_everything(harness, path)
    assert len(provider.calls) == sent


def copy_rows(model, source, numbers, **overrides):
    """Copy one row once per number from 1, ``overrides`` being SQL by column."""
    columns = [field.column for field in model._meta.concrete_fields]
    chosen = ",".join(overrides.get(name, f'r."{name}"') for name in columns)
    names = ",".join(f'"{name}"' for name in columns)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {model._meta.db_table} ({names}) SELECT {chosen} "
            f"FROM {model._meta.db_table} r, generate_series(1,%s) n WHERE r.id=%s",
            [numbers, source],
        )


def test_the_counts_and_the_resume_stay_cheap_for_many_families(two_reminders):
    """2,000 Families without the first reminder, half of them with the second:
    counting who is owed the first visits a few rows per Family, the resume's plan
    at most a few more than before the rule, and planning's own look few in all."""
    harness, _path, _provider, _, second_at, go = two_reminders
    go(Status.ACCEPTED, second_at)
    first, second = reminder(0), reminder(1)
    families_made, family = 2000, family_one()
    mine = dict(target="'family:'||md5('f'||n)::uuid")
    copy_rows(
        FamilyCampaign,
        family.pk,
        families_made,
        id="md5('f'||n)::uuid",
        family_duid="100000+n",
    )
    invited_by = ScheduleFulfillment.objects.get(
        definition__kind="initial", target=f"family:{family.pk}"
    )
    copy_rows(
        ScheduleFulfillment,
        invited_by.pk,
        families_made,
        id="md5('i'||n)::uuid",
        **mine,
    )
    covered = ScheduleFulfillment.objects.get(
        definition=second, target=f"family:{family.pk}"
    )
    copy_rows(
        ScheduleOccurrence,
        covered.occurrence_id,
        families_made // 2,
        id="md5('o'||n)::uuid",
        occurrence_key="md5('k'||n)",
        outbox_id="NULL",
        **mine,
    )
    copy_rows(
        ScheduleFulfillment,
        covered.pk,
        families_made // 2,
        id="md5('s'||n)::uuid",
        occurrence_id="md5('o'||n)::uuid",
        **mine,
    )
    now = second_at + HOUR
    with campaign_clock(now):
        changed = change_first(harness, "date", now)
        with connection.cursor() as cursor:
            for model in (FamilyCampaign, ScheduleFulfillment, ScheduleOccurrence):
                cursor.execute(f"ANALYZE {model._meta.db_table}")
        assert owed(harness, changed)[0] == families_made // 2
        cycle = harness.campaign.production_cycle
        values = {
            "campaign": harness.campaign.pk,
            "definition": changed.pk,
            "revision": changed.current_revision_id,
            "mode": "production",
            "cycle": cycle,
            "workgroup": [],
        }
        with connection.cursor() as cursor:
            counted = explain(cursor, owed_statement("production", "reminder"), values)
            control(harness.campaign, "pause")
            plan_of = "SELECT * FROM stewardship_delivery_family_recovery"
            resumed = explain(cursor, plan_of, {})
            with transaction.atomic():
                cursor.execute(view_before())
                before = explain(cursor, plan_of, {})
                transaction.set_rollback(True)
        with CaptureQueriesContext(connection) as asked:
            overtaken_reminders(
                [first, second], "production", f"family:{family.pk}", cycle
            )
        with connection.cursor() as cursor:
            planned = explain(cursor, asked[0]["sql"].replace("%", "%%"), {})
    assert rows_visited(counted["Plan"]) < 20 * families_made
    more = rows_visited(resumed["Plan"]) - rows_visited(before["Plan"])
    assert more < 20 * families_made
    assert rows_visited(planned["Plan"]) < 300


def view_before():
    """The statement that puts back 0211's view."""
    text = (FILES / "migrations/0211_resend_after_reminder.sql").read_text("utf-8")
    start = text.index("CREATE OR REPLACE VIEW public.")
    return text[start : text.index("FROM reasons;", start) + len("FROM reasons;")]


def test_the_migrations_check_refuses_the_old_view():
    """0294's closing check fails on 0211's view and passes on its own, and the
    file runs whole over either."""
    text = (FILES / "migrations/0294_later_reminder.sql").read_text(encoding="utf-8")
    old = view_before()
    acl = text[text.index("SELECT set_config(") : text.index("true);") + len("true);")]
    check = text[text.index("DO $check$") :]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(acl)
        cursor.execute(check)
        with (
            pytest.raises(DatabaseError, match="Migration 0294:.* was not replaced"),
            transaction.atomic(),
        ):
            cursor.execute(old)
            cursor.execute(check)
        cursor.execute(old)
        cursor.execute(text)
        cursor.execute(text)
        transaction.set_rollback(True)
