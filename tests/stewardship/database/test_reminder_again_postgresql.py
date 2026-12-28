"""A reminder whose Family was missing, or had no address, when it went (#4056).

A Production campaign sends its invitation to every Family. A ParishSoft
refresh then lacks Family 1, or an Administrator sets its only address aside,
while a reminder is due, so its email is cancelled. Every step runs under the
real restricted logins with a fake provider.
"""

from datetime import timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import family_mail_delivery_tasks
from parishkit.stewardship.jobs.delivery_metadata import FIELDS
from parishkit.stewardship.jobs.delivery_reach import cancelled_next
from parishkit.stewardship.jobs.outbox_models import OutboxMessage

from . import response_builders
from .auth_builders import auth_service, google, signed_in  # noqa: F401
from .campaign_builders import campaign_clock, complete_empty_catchup
from .response_builders import activate_response_service
from .task_logins import task_login
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    Provider,
    due,
    families,
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_prepare_ahead_postgresql import (  # noqa: F401
    invited,
    reminders,
)
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import retry_now
from .test_policy_postgresql import user
from .test_recipient_suppressions_postgresql import refresh

pytestmark = pytest.mark.django_db(transaction=True)

MINUTE = timedelta(minutes=1)


def family_one():
    """Family 1 of the current campaign, read afresh."""
    return FamilyCampaign.objects.get(family_duid=1)


def missing(harness, *duids):
    """A refresh whose answer lacks these Families, Family 1 by default."""
    data = response_builders.response_source()
    for duid in duids or (1,):
        del data.families[duid]
        for member in [
            key for key, row in data.members.items() if row["familyDUID"] == duid
        ]:
            del data.members[member]
            data.member_contactinfos.pop(member, None)
    # The corpus's rosters and lists name Members who are gone now.
    data.ministry_type_memberships.clear()
    refresh(harness, data)


def back(harness):
    """The next refresh has every Family again."""
    refresh(harness, response_builders.response_source())
    assert family_one().email_deliverable


def send(harness, path, at):
    """One scheduler sweep, preparation and send at ``at``. An email that the
    bulk send leaves, since it may no longer go, is then tried on its own, as
    the next hint does: that path cancels it."""
    with campaign_clock(at):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        left = list(OutboxMessage.objects.filter(state__in=("pending", "retry_wait")))
        retry_now(left)
        for message in left:
            single(harness, path, message.task_id)


def emails(purpose="reminder"):
    """Family 1's emails of this kind, oldest first."""
    return list(
        OutboxMessage.objects.filter(purpose=purpose, family=family_one()).order_by(
            "created_at"
        )
    )


def read(message, principal):
    """The page's answer, under the web login's exact grants."""
    with task_login(ServiceRole.WEB, exact=True):
        row = OutboxMessage.objects.values(*FIELDS).get(pk=message.pk)
        return cancelled_next(row, principal.pk)


@pytest.fixture
def skipped(invited):  # noqa: F811
    """The reminder went to every Family but Family 1, whose prepared email was
    cancelled because it was missing: harness, key path, provider, the
    reminder's due time and that email."""
    harness, path, provider, due_at = invited
    with campaign_clock(due_at):
        plan()
        prepare_all(harness)
    missing(harness)
    send(harness, path, due_at)
    (email,) = emails()
    assert email.state == "cancelled" and email.attempt == 0
    row = reminders().get(outbox_id=email.pk)
    assert (row.state, row.reason) == ("skipped", "family_ineligible")
    return harness, path, provider, due_at, email


def test_the_page_says_why_and_what_comes_next(skipped, google):  # noqa: F811
    """While the Family is missing, the page never says that nothing is left
    to do, and says what to check."""
    harness, _path, _provider, due_at, email = skipped
    principal = user("admin@example.org")
    with campaign_clock(due_at + MINUTE):
        answer = read(email, principal)
        assert answer["reason"] == "family_ineligible"
        assert not answer["active"] and not answer["needs_code"]
        browser, _ = signed_in()
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            page = browser.get(f"/admin/mail/sent/{email.pk}/")
    assert page.status_code == 200
    text = page.content.decode()
    assert 'id="cancelled-why"' in text and "nothing is left to do" not in text
    assert "check its record and email address in ParishSoft" in text


def test_a_cancelled_invitation_names_the_new_one(families, monkeypatch):  # noqa: F811
    """The invitation is made again by itself once the Family is back, as
    before; the page says so before, and links the new email after."""
    harness, path = families
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    provider = Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    principal = user("admin@example.org")
    at = due()
    with campaign_clock(at):
        plan()
        prepare_all(harness)
    missing(harness)
    send(harness, path, at)
    (first,) = emails("initial")
    with campaign_clock(at + MINUTE):
        assert read(first, principal)["state"] == "invitation"
    back(harness)
    send(harness, path, at + MINUTE)
    first, second = emails("initial")
    assert (first.state, second.state) == ("cancelled", "delivered")
    with campaign_clock(at + MINUTE):
        answer = read(first, principal)
    assert (answer["state"], answer["message"]) == ("again", second.pk)
