"""Naming many leaders and seeing a slip, under the real web role (#4054).

A draft's direct save says which Ministries it removed and added, by name, from
the version it was made on; New user's confirmation says when a new Ministry
leader's address leads none of the campaign's Ministries, by the one leaders
definition; and Leaders to add says when no campaign asks about Ministries.
"""

from html import unescape
from uuid import uuid4

import pytest
from django.db import connection

from parishkit.stewardship.accounts import configuration_request_reads
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import Campaign

from .auth_builders import signed_in
from .leader_builders import leader, with_leaders
from .response_builders import response_source
from .test_campaign_views_postgresql import apply, fields, post
from .test_campaign_views_postgresql import url as settings_url
from .test_leader_import_postgresql import leaders_source
from .test_source_families_postgresql import (
    publish,
    source_singletons,  # noqa: F401
)
from .user_builders import convert, review, web

pytestmark = pytest.mark.django_db(transaction=True)

NEW = "/admin/users/new/"
NOTE = 'id="user-review-leads-none"'
LISTED = "ministry_leaders_listed"


def signed(store, leaders):
    """A draft campaign with Choir (4) and Ministry 9, and these leaders."""
    convert(store)
    leaders_source(store, leaders)
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def saved(store, browser, **changes):
    """Save Campaign settings directly, apply it and read its status, twice: a
    repeat of the same save is answered with the same change."""
    campaign = Campaign.objects.get()
    data = fields(store, campaign, **changes) | {
        "action": "save",
        "request_key": str(uuid4()),
    }
    with web():
        response = post(browser, settings_url(campaign), data)
    apply(store, response)
    with web():
        again = post(browser, settings_url(campaign), data)
        assert again["Location"] == response["Location"]
        status = browser.get(response["Location"])
    assert status.status_code == 200
    return unescape(status.content.decode())


def test_a_direct_save_names_the_ministries_it_removed_and_added(auth_service, google):
    """By name, also one that ParishSoft no longer lists, and nothing when the
    list stays as it was."""
    store = auth_service.store
    browser = signed(store, [leader("ann@example.org", 9)])
    text = saved(store, browser, name="Only the name")
    assert "Applied: your change is saved" in text
    assert "data-change-ministries" not in text
    text = saved(store, browser, ministry_duids=["4", "5"])
    assert (
        "<p data-change-ministries>Ministries removed: Ministry 9. "
        "Ministries added: Ushers.</p>"
    ) in text
    # Ushers (5) leaves ParishSoft, then the campaign.
    publish(with_leaders(response_source(), [leader("ann@example.org", 9)]))
    text = saved(store, browser, ministry_duids=["4"])
    assert "Ministries removed: Ushers. Ministries added: none." in text


def test_a_change_whose_names_cannot_be_read_is_still_applied(
    auth_service, google, monkeypatch
):
    """The query fails in the page's own transaction, and Change status still
    answers that the change was applied, without the names."""
    store = auth_service.store
    browser = signed(store, [leader("ann@example.org", 9)])
    ran = []

    def failing(*_arguments):
        """A statement PostgreSQL refuses, which spoils an unguarded transaction."""
        ran.append(1)
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(configuration_request_reads, "last_names", failing)
    text = saved(store, browser, ministry_duids=["4", "5"])
    assert ran
    assert 'data-live-state="applied"' in text
    assert "Applied: your change is saved" in text
    assert "data-change-ministries" not in text


def asked(store, browser, email, role="ministry_leader"):
    """Whether New user's confirmation says the address leads nothing."""
    response = review(
        store, browser, NEW, {"email": email, "name": "New, Nan", "role": role}
    )
    assert response.status_code == 200, response.content
    text = response.content.decode()
    # It never stops the change.
    assert "data-review-preview" in text
    assert ("user-review-leads-none" in text.split(">", 1)[0]) is (NOTE in text)
    return NOTE in text


def test_a_new_leader_who_leads_nothing_is_said_so(auth_service, google):
    """By the one leaders definition: each address of a leader counts, and a
    shared one when either Member leads."""
    store = auth_service.store
    browser = signed(
        store,
        [
            leader("ann@example.org; ann2@example.org", 9),
            leader("home@example.org", 9),
            leader("home@example.org", 9, role="Member"),
            leader("bo@example.org", 9, role="Member"),
            leader("cy@example.org", 9, ended=True),
            # Ushers is not in the campaign.
            leader("di@example.org", 5),
        ],
    )
    for email in ("ann@example.org", " Ann2@Example.org ", "home@example.org"):
        assert not asked(store, browser, email), email
    for email in (
        "bo@example.org",
        "cy@example.org",
        "di@example.org",
        "x@example.org",
    ):
        assert asked(store, browser, email), email
    # Staff see every Ministry, so nobody asks; nothing is read for them.
    reads = AuditEvent.objects.filter(event_type=LISTED).count()
    assert reads == 7
    assert not asked(store, browser, "x@example.org", role="staff")
    assert AuditEvent.objects.filter(event_type=LISTED).count() == reads


def test_nothing_is_said_while_nobody_can_lead(auth_service, google):
    """No campaign and no ParishSoft data: the confirmation is silent and reads
    no leader, and Leaders to add says why it is empty."""
    store = auth_service.store
    convert(store)
    browser, login = signed_in()
    assert login.status_code == 302
    assert not asked(store, browser, "x@example.org")
    assert not AuditEvent.objects.filter(event_type=LISTED).exists()
    with web():
        body = browser.get("/admin/users/?tab=leaders").content.decode()
    assert "no current campaign asks about Ministries" in body
    assert "is already a user" not in body
