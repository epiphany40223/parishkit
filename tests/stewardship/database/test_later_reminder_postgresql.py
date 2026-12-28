"""A failed reminder isn't sent again once a later one reached the Family (#4143).

A Production campaign has two reminders. The mail service refuses Family 1's
first one, and the second goes out at its time. Whether the first can still be
sent again then depends on what became of the second: not once it was delivered
or may have arrived, but still when it failed too. Sent mail's boxes, a review
made before, the email's page and the command itself all say the same, under the
web login's exact grants.
"""

from datetime import timedelta

import pytest
from django.db import connection
from django.urls import reverse
from django.utils.html import escape

from parishkit.stewardship.campaigns.restore_review import later_reminder_reached
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import delivery_bulk, delivery_views
from parishkit.stewardship.jobs.delivery_reads import LATER_REMINDER_TEXT
from parishkit.stewardship.jobs.delivery_resolution import LaterReminder
from parishkit.stewardship.jobs.delivery_resolution_models import DeliveryResolution

from .auth_builders import auth_service, google, signed_in, unguarded  # noqa: F401
from .campaign_builders import campaign_clock
from .task_logins import web_login
from .test_bulk_try_again_postgresql import apply, left_out, review
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    families,
    plan,
    prepare_all,
    send_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import invited  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_reminder_again_postgresql import emails
from .test_send_rest_after_reminder_postgresql import add_second_reminder
from .test_stuck_mail_postgresql import administrator, resolve

pytestmark = pytest.mark.django_db(transaction=True)
HOUR = timedelta(hours=1)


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
        """The mail service takes every other Family's email."""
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

    go(Status.PERMANENT, first_at)
    (first,) = emails()
    assert first.state == "permanent_failure"
    return harness, path, provider, browser, second_at, go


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
