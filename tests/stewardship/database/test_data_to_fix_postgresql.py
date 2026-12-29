"""Data to fix in ParishSoft (#1011): the page on real data.

Each section's count must be the count its detail page's own read gives,
for the sections the reader's role may open, in the decided order; Staff
see only the sections whose pages they may open, and a Ministry leader is
refused. ``pk-admin get`` reads the same page on the restricted web login.
The page's passive status fragment (#1859) answers the same counts without
an audit row or a renewed sign-in.
"""

import re
from dataclasses import replace
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import data_to_fix_views
from parishkit.stewardship.accounts.admin_dashboard import unreachable_families
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports import source_form
from parishkit.stewardship.source.snapshot_models import SourceCurrent

from ..policy_factory import address as rule_address
from .admin_cli_helpers.export import read_only_session
from .admin_cli_helpers.generic import from_browser, out
from .auth_builders import signed_in
from .campaign_builders import change
from .leader_builders import promote_leaders
from .response_builders import (
    activate_response_service,
    ministry_source,
    start,
    submit_live,
)
from .task_logins import task_login
from .test_campaign_end_counts_postgresql import to_enter
from .test_ministry_reports_postgresql import actor
from .test_recipient_suppressions_postgresql import refused, remember
from .test_report_workspace_postgresql import read as get
from .test_roster_entries_postgresql import resolved, tick

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = "/admin/parish/data-to-fix/"
STATUS = PAGE + "status/"
ORDER = (
    "form_cannot_open",
    "refused_addresses",
    "unreachable_families",
    "census_changes",
    "roster_changes",
)


@pytest.fixture
def scenario(response_service):
    """A live campaign with one refused address and two census changes.

    The response renames Member 3 (Automatic) and moves the Family (By
    hand), both To review, which every role counts (Administrator
    decision, 2026-10-18: To review and Conflict).
    """
    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    submit_live(harness)
    remember(refused(harness))
    source_form._cache.clear()
    return harness


def viewed():
    """Every ``data_to_fix_viewed`` context, oldest first."""
    return [
        AuditContext.objects.get(event=event).context
        for event in AuditEvent.objects.filter(
            event_type="data_to_fix_viewed"
        ).order_by("created_at", "id")
    ]


def sections(body):
    """The section keys the page drew, in order."""
    return tuple(re.findall(rb'data-section="([a-z_]+)"', body))


def sign_in_as(harness, google, roles):
    """Add a login rule for reader@example.org with ``roles`` and sign in."""
    store = harness.service.store
    if roles == ("ministry_leader",):
        # A Ministry leader leads through a ParishSoft role (#922).
        promote_leaders(harness, ministry_source(), {"reader@example.org": [9]})
    rule = rule_address("reader@example.org", roles=roles)
    change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    google[0]["email"] = "reader@example.org"
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def test_an_administrator_sees_every_section_counted(scenario, google):
    """Five sections in the decided order, each count matching its page's
    read, with links to the detail pages; the view is audited as a total."""
    unreachable = unreachable_families(scenario.campaign.pk)
    browser, login = signed_in()
    assert login.status_code == 302
    response, body = get(browser, PAGE)
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert sections(body) == tuple(key.encode() for key in ORDER)
    text = body.decode()
    assert "<title>Data to fix in ParishSoft" in text
    # When the data's refresh started, not when it ended (#4248).
    source = SourceCurrent.objects.select_related("snapshot").get().snapshot
    assert source.started_at.isoformat() in text
    assert source.promoted_at.isoformat() not in text
    assert "None: every campaign Family can open the form." in text
    assert "1 refused email address is not cleared yet, from 1 Family." in text
    # The rename and the move, both To review.
    assert "2 census changes that Families reported are still to be decided." in text
    assert 'href="/admin/system/source-form/"' in text
    assert 'href="/admin/mail/refusals/"' in text
    assert 'href="/admin/reports/families/?reach=neither"' in text
    assert 'href="/admin/reports/census/"' in text
    # The menu offers the page, last in Parish data.
    assert f'href="{PAGE}" aria-current="page"' in text
    assert viewed() == [{"outcome": "succeeded", "count": 3 + (unreachable or 0)}]
    # Anything but a plain GET of the page is refused.
    assert get(browser, PAGE + "?other=1")[0].status_code == 400


def test_staff_see_only_the_sections_they_can_open(scenario, google):
    """Staff see Families no mail can reach, census changes (To review
    and Conflict, as an Administrator does) and roster changes to enter,
    never a source-form or refused-address count."""
    browser = sign_in_as(scenario, google, ("staff",))
    response, body = get(browser, PAGE)
    assert response.status_code == 200
    assert sections(body) == (
        b"unreachable_families",
        b"census_changes",
        b"roster_changes",
    )
    text = body.decode()
    assert "2 census changes that Families reported are still to be decided." in text
    assert "refused" not in text.lower() and "source-form" not in text
    # The menu shows the Parish data group with this one entry.
    assert f'href="{PAGE}"' in text
    assert 'href="/admin/parish/settings/"' not in text
    assert len(viewed()) == 1


def test_a_ministry_leader_is_refused(scenario, google):
    """A Ministry leader may open no section's page, so not this one."""
    browser = sign_in_as(scenario, google, ("ministry_leader",))
    response, body = get(browser, PAGE)
    assert response.status_code in {403, 404}
    assert b"census change" not in body
    # The shared denial, not Sent mail's error page (#1036 review).
    assert b"Delivery action unavailable" not in body
    assert viewed() == []


def test_a_failed_section_says_why_and_the_rest_still_count(
    scenario, google, monkeypatch
):
    """One section's read failing leaves its block, saying it could not
    count, while the others count; the page still loads."""

    def broken(campaign_id):
        """The source-form scan fails."""
        raise RuntimeError("synthetic")

    monkeypatch.setattr(source_form, "blocked_families", broken)
    browser, login = signed_in()
    assert login.status_code == 302
    response, body = get(browser, PAGE)
    assert response.status_code == 200
    assert sections(body) == tuple(key.encode() for key in ORDER)
    assert str(data_to_fix_views.FAILED).encode() in body
    assert b"1 refused email address is not cleared yet" in body


def fixes_text(run, secret):
    """``pk-admin get parishsoft_fixes --text --out -``: (exit, page text).

    The page shows Families' data, so it is read only with ``--out``; its
    counts are sentences, which the rendered text carries as people read
    them.
    """
    code, payload, err = run.raw(
        "get", "parishsoft_fixes", "--text", "--out", "-", secret=secret
    )
    return code, payload.decode("utf-8"), err


def test_get_reads_the_page_counts(scenario, google, monkeypatch, tmp_path):
    """``pk-admin get parishsoft_fixes`` reads each visible section's count
    as the page words it, links each section's page and records the page's
    event; a read-only session reads nothing (#2780 retired ``report
    data-to-fix``)."""
    unreachable = unreachable_families(scenario.campaign.pk)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    code, text, err = fixes_text(run, secret)
    assert code == 0, err
    assert "None: every campaign Family can open the form." in text
    assert "1 refused email address is not cleared yet, from 1 Family." in text
    assert "2 census changes that Families reported are still to be decided." in text
    # No Ministry request is resolved yet, so none is to enter by hand.
    assert "None: every accepted Ministry request has been entered" in text
    # Counts only: never an address.
    assert "valid@example.org" not in text
    assert viewed()[-1]["count"] == 3 + (unreachable or 0)
    code, page, summary = out(run, "get", "parishsoft_fixes", secret=secret)
    assert code == 0, summary
    linked = {link["page"] for link in page["links"]}
    assert {"source_form", "delivery_refusals", "census_changes"} <= linked
    reader = read_only_session(run.service)
    code, text, err = fixes_text(run, reader)
    assert code == 1 and text == "" and '"denied"' in err


def test_staff_read_their_sections_only(scenario, google, monkeypatch, tmp_path):
    """A Staff reader's page lists only the sections the page shows Staff.

    Pairing needs an Administrator, so the page's own admission is given
    the session's principal holding only Staff.
    """
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    real = data_to_fix_views.authenticated_admin

    def as_staff(*arguments, **options):
        """The real admission, its principal holding only Staff."""
        principal = real(*arguments, **options)
        return replace(principal, roles=frozenset({"staff"}))

    monkeypatch.setattr(data_to_fix_views, "authenticated_admin", as_staff)
    code, text, err = fixes_text(run, secret)
    assert code == 0, err
    assert "Census changes to enter" in text and "Roster changes to enter" in text
    assert "Families no mail can reach" in text
    assert "Families the form cannot open" not in text
    assert "Refused email addresses" not in text


def test_without_a_campaign_each_section_says_why(auth_service, google):
    """No current campaign: every block stays, refused addresses still count,
    and the directory and census links are greyed out as their menu entries
    are. No ParishSoft data has been downloaded either, so the source-form
    list is greyed out with that reason, as System health's link is (#1242)."""
    browser, login = signed_in()
    assert login.status_code == 302
    response, body = get(browser, PAGE)
    assert response.status_code == 200
    assert sections(body) == tuple(key.encode() for key in ORDER)
    text = body.decode()
    assert "No current campaign." in text
    assert "No refused addresses: campaign email reaches every address" in text
    assert text.count("No current campaign") >= 3
    assert 'href="/admin/system/source-form/"' not in text
    assert 'id="data-to-fix-open-form_cannot_open-tip"' in text
    assert "ParishSoft data has not been downloaded yet." in text
    assert 'id="data-to-fix-open-unreachable_families-tip"' in text
    assert 'id="data-to-fix-open-census_changes-tip"' in text
    # The menu greys Census changes out too, so no link to it anywhere.
    assert 'href="/admin/reports/census/"' not in text
    assert viewed() == [{"outcome": "succeeded", "count": 0}]


def test_the_status_fragment_counts_passively(scenario, google, monkeypatch):
    """The page polls its status fragment; the fragment draws the same
    region with the same counts and records no audit row and no activity.
    A count that changes after the page opened shows in the next answer."""
    browser, login = signed_in()
    assert login.status_code == 302
    response, body = get(browser, PAGE)
    assert response.status_code == 200
    page = body.decode()
    assert f'data-live-url="{STATUS}"' in page
    assert 'data-live-interval="60000"' in page
    assert "Reload" not in page
    before = PortalSession.objects.get().last_activity_at
    fragment = browser.get(STATUS)
    assert fragment.status_code == 200 and fragment["Cache-Control"] == "no-store"
    text = fragment.content.decode()
    # The region alone, with the page's sections and counts.
    assert "<title>" not in text and text.lstrip().startswith("<div")
    assert sections(fragment.content) == tuple(key.encode() for key in ORDER)
    assert "1 refused email address is not cleared yet, from 1 Family." in text
    assert "2 census changes that Families reported are still to be decided." in text
    # The refused address is cleared (its read now finds none): the next
    # poll reads the sections again and says so.
    monkeypatch.setitem(
        data_to_fix_views.READS,
        "refused_addresses",
        lambda principal, campaign_id: {"count": 0, "families": 0},
    )
    again = browser.get(STATUS).content.decode()
    assert "No refused addresses: campaign email reaches every address" in again
    assert len(viewed()) == 1
    assert PortalSession.objects.get().last_activity_at == before
    # The fragment accepts no query key, as the page does.
    assert browser.get(STATUS + "?other=1").status_code == 400


def test_the_status_fragment_refuses_a_ministry_leader(scenario, google):
    """Polled by a reader who may not open the page, it answers the shared
    denial and draws no count."""
    browser = sign_in_as(scenario, google, ("ministry_leader",))
    response = browser.get(STATUS)
    assert response.status_code == 403
    assert b"census change" not in response.content
    assert viewed() == []


def test_the_roster_count_is_ministry_requests_to_enter_by_hand(response_service):
    """Roster changes to enter (#2113) equals the rows Ministry requests
    lists at To enter by hand on the same data, for Staff and an
    Administrator: one resolved join, none once it is ticked Entered by
    hand, one again once the tick is undone. Its link opens that Stage."""
    harness, admin, join, _ = resolved(response_service)
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=harness.campaign.pk
    )
    readers = (actor(harness, ("staff",), ()), actor(harness, ("administrator",), ()))

    def counts():
        """Each reader's (section count, Stage rows), on the web login."""
        found = []
        for principal in readers:
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                rows = data_to_fix_views.read_sections(
                    principal, SystemConfiguration.objects.get(), campaign
                )
            (row,) = [row for row in rows if row["key"] == "roster_changes"]
            assert row["url"] == "/admin/reports/ministries/?stage=to_enter_by_hand"
            found.append((row["count"], to_enter(campaign, principal)))
        return found

    assert counts() == [(1, 1), (1, 1)]
    tick(harness, admin, join, True)
    assert counts() == [(0, 0), (0, 0)]
    tick(harness, admin, join, False)
    assert counts() == [(1, 1), (1, 1)]


def follow_up_runs(queries):
    """How many times the captured statements ran each follow-up selection.

    The menu's statement (``admin_context.OPEN_COUNTS``) always carries both
    laterals; each runs only when its ``WHERE`` flag, bound as a literal in
    the captured SQL, is true. Returns (To review runs, To enter by hand
    runs).
    """
    sql = [query["sql"] for query in queries]
    return tuple(
        sum(len(re.findall(rf"WHERE true\s*\) {alias} ON true", text)) for text in sql)
        for alias in ("f", "t")
    )


def test_a_page_load_runs_each_follow_up_selection_once(response_service, google):
    """The roster section reads only the To enter by hand selection, and the
    chrome reuses its number, so a full page load runs the To review
    selection once (the menu's Ministry requests count) and the roster
    selection once (#2113 review finding 1). The status fragment, which
    draws no chrome, runs the roster selection alone."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    resolved(response_service)
    browser, login = signed_in()
    assert login.status_code == 302
    with CaptureQueriesContext(connection) as page:
        response, body = get(browser, PAGE)
    assert response.status_code == 200
    assert "1 accepted Ministry request is still to be entered" in body.decode()
    assert follow_up_runs(page.captured_queries) == (1, 1)
    with CaptureQueriesContext(connection) as fragment:
        assert browser.get(STATUS).status_code == 200
    assert follow_up_runs(fragment.captured_queries) == (0, 1)
