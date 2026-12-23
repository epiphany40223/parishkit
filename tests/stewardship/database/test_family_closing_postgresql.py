"""What an open form is told as its campaign closes (#3732).

Presence, the keepalive, the form load and Submit each refuse a session at the
campaign's end with the reason ``campaign_closed``; every other refusal keeps
its general answer, and nobody without a session of the campaign gets the
reason. While the session can last into the campaign's last hour, the page
and each presence answer carry the end (the parishioner-portal spec, "Form
state and navigation").
Requests run as the restricted web login, whose reads the reason needs.
"""

import re
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from django.db.models import F
from django.test import Client

from parishkit.stewardship.accounts import family_authentication
from parishkit.stewardship.accounts.configuration_installation import install_request
from parishkit.stewardship.accounts.sessions import (
    CLOSED_KEPT,
    cleanup_family_sessions,
    database_now,
)
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilySession,
)
from parishkit.stewardship.responses import availability, submission
from parishkit.stewardship.responses.models import Submission

from .auth_builders import unguarded
from .campaign_builders import (
    admit_test_work,
    campaign_clock,
    close_campaign,
    end_request,
)
from .response_builders import answers_for, load_form, post
from .test_open_form_opener_postgresql import staff_opened, undesignate
from .test_open_form_postgresql import as_web
from .test_response_content_postgresql import select_content

pytestmark = pytest.mark.django_db(transaction=True)

HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)
PATHS = ["/family/presence", "/family/keepalive", "/family/form", "/family/submit"]


def ask(client, path, form=None):
    """One request of the open form to ``path``, as the web login."""
    if path == "/family/presence":
        return as_web(
            client.post,
            path,
            {"section": "welcome"},
            HTTP_X_CSRFTOKEN=client.cookies["pk_family_csrf"].value,
        )
    if path == "/family/keepalive":
        return as_web(
            client.post,
            path,
            b"",
            content_type="application/json",
            HTTP_X_CSRFTOKEN=client.cookies["pk_family_csrf"].value,
        )
    body = {}
    if path == "/family/submit":
        body = {"baseline": form["baseline"], "answers": answers_for(form)}
    return as_web(post, client, path, body)


def ends_at(harness):
    """The end now in force."""
    harness.campaign.refresh_from_db()
    return harness.campaign.active_configuration.ends_at


def move_end(harness, end_date):
    """Move the live campaign's end through its real reviewed change."""
    store = harness.service.store
    request, _ = end_request(store, harness.campaign, uuid4(), "edit_end", end_date)
    result = install_request(
        store,
        request_id=request.request_id,
        correlation_id=uuid4(),
        admit_campaign=admit_test_work,
    )
    assert result.state == "applied"


def says_closed(response):
    """The refusal gives the campaign's reason, and nothing about a Family."""
    assert response.status_code == 403, response.content
    assert "no-store" in response["Cache-Control"]
    body = response.json()
    assert set(body) == {"error", "content"}
    assert body["error"] == "campaign_closed"
    assert b"valid@example.org" not in response.content
    return body


def says_general(response):
    """The refusal is the general one, as before."""
    assert response.status_code == 403, response.content
    assert b"campaign_closed" not in response.content


@pytest.mark.parametrize("path", PATHS)
def test_each_request_after_the_end_says_that_the_campaign_closed(
    live_response_service, path
):
    """At the end instant and again later, with the after-close page's words."""
    harness = live_response_service
    select_content(harness, "post_end", "<p>Call the parish office.</p>")
    form = load_form(harness)
    end = ends_at(harness)
    with campaign_clock(end - SECOND):
        assert ask(harness.client, "/family/presence").status_code == 200
    with campaign_clock(end):
        body = says_closed(ask(harness.client, path, form))
        assert says_closed(ask(harness.client, path, form)) == body
        assert "Call the parish office." in body["content"]
        assert body["content"] in as_web(harness.client.get, "/").content.decode()
    assert not Submission.objects.exists()


@pytest.mark.parametrize("path", PATHS)
def test_a_session_the_close_itself_ended_says_so_too(live_response_service, path):
    """The boundary work revokes every session, often before the next beat."""
    harness = live_response_service
    form = load_form(harness)
    close_campaign(harness.campaign, uuid4())
    assert not FamilySession.objects.filter(revoked_at__isnull=True).exists()
    with campaign_clock(ends_at(harness) + SECOND):
        says_closed(ask(harness.client, path, form))


@pytest.mark.parametrize("path", PATHS)
def test_an_end_moved_earlier_says_the_same(live_response_service, path):
    """Closed early: the same reason, though the first end is days away."""
    harness = live_response_service
    form = load_form(harness)
    before = ends_at(harness)
    move_end(harness, "2054-10-15")
    end = ends_at(harness)
    assert end < before
    with campaign_clock(end):
        says_closed(ask(harness.client, path, form))


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("loss", ["revoked", "ineligible"])
def test_every_other_refusal_keeps_the_general_answer(
    live_response_service, path, loss
):
    """A session ended, or a Family no longer eligible, while the campaign runs."""
    harness = live_response_service
    form = load_form(harness)
    with unguarded():
        if loss == "revoked":
            row = FamilySession.objects.get(revoked_at__isnull=True)
            FamilySession.objects.filter(pk=row.pk).update(
                revoked_at=row.last_activity_at, version=row.version + 1
            )
        else:
            FamilyCampaign.objects.update(portal_eligible=False)
    says_general(ask(harness.client, path, form))


@pytest.mark.parametrize("path", PATHS)
def test_nobody_without_a_session_of_the_campaign_gets_the_reason(
    live_response_service, path
):
    """After the end: no session cookie, one that names none, a wrong token."""
    harness = live_response_service
    form = load_form(harness)
    client = harness.client
    with campaign_clock(ends_at(harness)):
        saved = client.cookies["pk_family"].value
        client.cookies["pk_family"] = "a" * 32
        says_general(ask(client, path, form))
        del client.cookies["pk_family"]
        says_general(ask(client, path, form))
        stranger = Client(enforce_csrf_checks=True)
        says_general(as_web(stranger.post, path, {}))
        client.cookies["pk_family"] = saved
        wrong = as_web(
            client.post,
            path,
            {},
            content_type="application/json",
            HTTP_X_CSRFTOKEN="a" * 32,
        )
        says_general(wrong)


def reaching(monkeypatch, harness, within):
    """Put the campaign's end ``within`` of the last hour that the session's
    limit may reach (negative: beyond it). The limit runs on the real clock,
    long before a test campaign's end, so the notice's time is stretched."""
    limit = FamilySession.objects.get(revoked_at__isnull=True).expires_at
    monkeypatch.setattr(
        family_authentication, "CLOSING_NOTICE", ends_at(harness) - limit + within
    )


def shown(harness):
    """The end that the page itself carries, or None without the notice."""
    page = as_web(harness.client.get, "/family/").content.decode()
    slot = re.search(r"<div class=\"family-closing\"[^>]*>", page)[0]
    found = re.search(r'data-closes-at="([^"]+)"', slot)
    assert ("data-closing" in slot.split('tonight"')[1]) is bool(found)
    assert slot.endswith(" hidden>") is not bool(found)
    return found and datetime.fromisoformat(found[1])


@pytest.mark.parametrize("within", [timedelta(0), -SECOND])
def test_the_page_and_every_beat_agree_on_the_notice(
    live_response_service, monkeypatch, within
):
    """A session whose limit reaches the last hour has the end from the page
    itself on; one that ends a second sooner never has it."""
    harness = live_response_service
    reaching(monkeypatch, harness, within)
    end = ends_at(harness)
    told = within == timedelta(0)
    assert shown(harness) == (end if told else None)
    for before in (6 * HOUR, HOUR, SECOND):
        with campaign_clock(end - before):
            response = ask(harness.client, "/family/presence")
        assert response.status_code == 200, response.content
        expected = {"closes_at": end.isoformat()} if told else {}
        assert response.json() == {"recorded": True} | expected


def test_an_extended_end_takes_the_notice_away(live_response_service, monkeypatch):
    """The next beat after the change carries no end, and refuses nothing at
    the first end."""
    harness = live_response_service
    reaching(monkeypatch, harness, timedelta(0))
    first = ends_at(harness)
    with campaign_clock(first - HOUR):
        assert "closes_at" in ask(harness.client, "/family/presence").json()
    move_end(harness, "2054-11-10")
    assert ends_at(harness) > first
    for instant in (first - HOUR, first):
        with campaign_clock(instant):
            assert ask(harness.client, "/family/presence").json() == {"recorded": True}


@pytest.mark.parametrize("path", PATHS)
def test_the_cleanup_leaves_the_reason_time_to_be_asked_for(
    live_response_service, path
):
    """The hourly cleanup is due as the campaign closes: it keeps the sessions
    that the close ended for a quarter of an hour, then deletes them."""
    harness = live_response_service
    form = load_form(harness)
    close_campaign(harness.campaign, uuid4())
    assert cleanup_family_sessions() == 0
    with campaign_clock(ends_at(harness) + SECOND):
        says_closed(ask(harness.client, path, form))
        with unguarded():
            FamilySession.objects.update(
                revoked_at=database_now() - CLOSED_KEPT, version=F("version") + 1
            )
        assert cleanup_family_sessions() == 1
        assert not FamilySession.objects.exists()
        says_general(ask(harness.client, path, form))


def test_a_submit_that_crosses_the_end_is_refused_not_failed(
    live_response_service, monkeypatch
):
    """Admitted just before the end and stored just after it: nothing is saved,
    the page hears why, and no Administrator is told of a failure."""
    harness = live_response_service
    form = load_form(harness)
    end = ends_at(harness)
    monkeypatch.setattr(submission, "_now", lambda: end)
    monkeypatch.setattr(availability, "_now", lambda: end)
    says_closed(ask(harness.client, "/family/submit", form))
    assert not Submission.objects.exists()
    assert not OperationalLog.objects.filter(event="family_submit_failed").exists()


def test_an_open_form_session_the_end_does_not_close_hears_nothing_of_it(
    live_response_service, google
):
    """#2294: Staff's Production session works past the end, so it has no
    notice; losing Open form later is no closed campaign."""
    harness = live_response_service
    store, browser, _ = staff_opened(harness, google)
    end = ends_at(harness)
    for instant in (end - SECOND, end):
        with campaign_clock(instant):
            assert ask(browser, "/family/presence").json() == {"recorded": True}
    undesignate(store)
    with campaign_clock(end):
        response = ask(browser, "/family/form")
        assert response.status_code == 403
        assert response.json() == {"error": "session_ended"}
        says_general(ask(browser, "/family/presence"))
