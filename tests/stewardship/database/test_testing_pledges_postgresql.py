"""Pledges, Limitations, Additional information, Financial stewardship and
Review one at a time while Testing answers count (#3151).

While the site is in Testing mode with an active rehearsal, each page lists
that rehearsal's answers under the shared Testing answers notice, to the
readers who may open it in Production, and offers no action or export; a
decision, a start of a review or a download sent anyway is refused and
records nothing. An earlier rehearsal's records, waiting for cleanup, are
never read. Production reads what it read before (the earlier tests of each
page, unedited, and the scoped selections' equality with their originals,
``test_testing_pledge_reads_postgresql.py``). A page drawn with Testing
answers refuses its in-place reads once go-live ends the rehearsal. Pages are
read over HTTP as the restricted web login.
"""

import re
from dataclasses import asdict, replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.financial import FinancialQuery, financial_page
from parishkit.stewardship.reports.hub_streams import read_hub_financial
from parishkit.stewardship.reports.information import InformationQuery, information_page
from parishkit.stewardship.reports.limitations import (
    LimitationsQuery,
    limitations_report,
)
from parishkit.stewardship.reports.pledge_models import PledgeReview
from parishkit.stewardship.reports.pledge_review_views import pledge_rows
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.review_run_models import ReviewRun
from parishkit.stewardship.responses.models import (
    AdditionalInformationItem,
    AdditionalInformationRevision,
    LimitationReview,
)

from ..policy_factory import address
from ..test_financial_answers import OPTIONS
from .auth_builders import signed_in
from .campaign_builders import change, complete_empty_catchup
from .credential_builders import rehearse
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    respond,
)
from .role_grants import web_login
from .task_logins import task_login
from .test_financial_source_postgresql import financial_source
from .test_information_followup_postgresql import search
from .test_ministry_reports_postgresql import actor
from .test_report_workspace_postgresql import read as get
from .test_testing_census_postgresql import ACTIONS, DRAWN, NO_EXPORT, in_place, web

pytestmark = pytest.mark.django_db(transaction=True)

NOTICE = b"data-testing-answers"
PLEDGES = "/admin/reports/financial/pledges/"
FINANCIAL = "/admin/reports/financial/"
LIMITATIONS = "/admin/reports/limitations/"
START = "/admin/reports/review/"
MODULES = ["census", "financial", "ministry"]


def answer(harness, amount, text="", **limits):
    """The corpus Family answers from a fresh sign-in: an annual pledge, its
    Additional information ``text`` and ``limits`` (``attend``, ``serve``,
    ``give``: False says it cannot)."""
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        offered = [o["id"] for o in form["financial"]["options"] if not o["free_text"]]
        give = limits.get("give", True)
        answers["financial"] = {
            "annual_pledge": amount if give else "0",
            "frequency": "monthly" if give else "",
            "shares": {offered[0]: ""} if give else {},
        } | ({} if give else {"cannot_give": True})
        answers["additional_information"] = text
        answers["cannot_attend"] = not limits.get("attend", True)
        if not limits.get("serve", True):
            # A Member who cannot participate leaves the Ministry they are in.
            unable = {"3": {"cannot_serve": True, "talents": {}}}
            answers["service"] = {"members": unable, "proposed_members": {}}
            answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        submission = respond(harness, form, answers)
    assert submission.mode == "test" and submission.rehearsal_epoch_id
    return submission


@pytest.fixture
def rehearsals(response_service, google):
    """Two rehearsals' answers at once: a cancelled go-live left the earlier
    one's, and the active one has its own. ``earlier`` and ``scope`` are
    their scopes."""
    harness = response_service
    financial_source(
        harness, modules=MODULES, options=map(asdict, OPTIONS), selected=(4, 9)
    )
    campaign_id = harness.campaign.pk
    answer(harness, "1,111.00", "Earlier words", attend=False)
    earlier = counted_now(campaign_id)
    invalidate_rehearsal(campaign_id=campaign_id, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=campaign_id, admit=lambda *args: True)
    rehearse(harness.campaign)
    scope = counted_now(campaign_id)
    assert scope.mode == "testing" != earlier.rehearsal_epoch_id
    assert scope.rehearsal_epoch_id != earlier.rehearsal_epoch_id
    return SimpleNamespace(
        harness=harness,
        campaign_id=campaign_id,
        earlier=earlier,
        scope=scope,
        admin=actor(harness, ("administrator",), ()),
    )


def reads(found, scope, principal=None):
    """Each page's own read of ``scope``, as the restricted web login."""
    principal = principal or found.admin
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=found.campaign_id
    )
    return web(
        lambda: {
            "pledges": pledge_rows(found.campaign_id, principal, scope=scope)[0],
            "financial": financial_page(
                found.campaign_id,
                FinancialQuery(scope="historical"),
                principal,
                proof=None,
                parish_name="P",
                configuration=campaign.active_configuration.values,
                page_size=50,
                scope=scope,
            ),
            "hub": read_hub_financial(campaign, 1, parish_name="P", scope=scope),
            "limitations": limitations_report(
                found.campaign_id, LimitationsQuery(), principal, scope=scope
            ),
            "information": information_page(
                found.campaign_id,
                InformationQuery(disposition="all"),
                whole=True,
                scope=scope,
            )["rows"],
        }
    )


def test_each_read_takes_only_the_active_rehearsals_latest_answers(rehearsals):
    """The active rehearsal's answers, none of the earlier one's and none
    live: nothing before its first response, then each Family's latest, at
    To review, with Additional information's replaced text as History."""
    found = rehearsals
    # No response in the active rehearsal yet.
    empty = reads(found, found.scope)
    assert empty["pledges"] == [] == empty["financial"]["rows"]
    assert empty["financial"]["summary"]["families"] == 0
    assert empty["hub"].pledge is None and empty["information"] == []
    for kind in ("members", "families", "contributions"):
        assert empty["limitations"][kind] == []

    first = answer(found.harness, "2,000.00", "First words")
    latest = answer(found.harness, "2,222.00", "Second words", serve=False)
    now = reads(found, found.scope)
    (pledge,) = now["pledges"]
    assert pledge["id"] == str(latest.pk) and pledge["annual"].display == "$2,222.00"
    assert pledge["stage"] == "to_review" and pledge["item"].review is None
    assert pledge["family_id"] == latest.family_id
    (row,) = now["financial"]["rows"]
    assert row["annual"].display == "$2,222.00" and not row["edited"]
    # First response is the rehearsal's first, not the earlier rehearsal's.
    assert row["first_submitted_at"] == first.submitted_at
    assert row["submitted_at"] == latest.submitted_at
    assert now["financial"]["summary"]["annual_total"].display == "$2,222.00"
    shown = {item.label.split(" (")[0]: item for item in now["hub"].pledge.rows}
    assert shown["Annual pledge"].answer == "$2,222.00"
    (limited,) = now["limitations"]["members"]
    assert limited["member_duid"] == 3 and limited["decision"] is None
    assert limited["placement"].stage.value == "to_review"
    assert now["limitations"]["families"] == []
    current, replaced = now["information"]
    assert (current["text"], current["disposition"]) == (
        "Second words",
        "current_actionable",
    )
    assert (replaced["text"], replaced["disposition"]) == ("First words", "superseded")
    assert replaced["replacement_id"] == current["id"] == str(latest.pk)
    assert ", " in current["family_name"] and current["family_duid"] == 1

    # Text sent again unchanged stays the earlier response's request; text
    # cleared withdraws it; a Cannot contribute answer is a Limitations row.
    same = answer(found.harness, "2,222.00", "Second words")
    assert reads(found, found.scope)["information"][0]["id"] == str(latest.pk)
    cleared = answer(found.harness, "0", "", give=False)
    now = reads(found, found.scope)
    assert [row["disposition"] for row in now["information"]] == [
        "withdrawn",
        "superseded",
    ]
    (give,) = now["limitations"]["contributions"]
    assert give["pledge_item"] == str(cleared.pk) != str(same.pk)

    # The earlier rehearsal's own scope reads its own answers, and the live
    # scope none.
    earlier = reads(found, found.earlier)
    assert [row["annual"].display for row in earlier["pledges"]] == ["$1,111.00"]
    assert [row["text"] for row in earlier["information"]] == ["Earlier words"]
    assert len(earlier["limitations"]["families"]) == 1
    live = reads(found, ResponseScope(found.campaign_id))
    assert live["pledges"] == live["information"] == live["financial"]["rows"] == []
    assert live["limitations"]["summary"] == {"cannot_serve": 0, "cannot_attend": 0}


def test_the_testing_search_matches_as_the_stored_requests_search(rehearsals):
    """Additional information's Testing search matches the Family's name and
    DUID and the text, ignoring case, and nothing else."""
    found = rehearsals
    sent = answer(found.harness, "10.00", "Please CALL us")

    def matched(text):
        """The requests one search finds."""
        query = InformationQuery(disposition="all", search=text)
        return web(
            lambda: information_page(
                found.campaign_id, query, whole=True, scope=found.scope
            )
        )["rows"]

    (row,) = matched("")
    name = row["family_name"]
    for text in ("call US", name.upper(), name.split(", ")[0], "1"):
        assert [item["id"] for item in matched(text)] == [str(sent.pk)], text
    assert matched("Earlier") == [] == matched("no such words")


def decide(item, version="0", action="accept", **fields):
    """A row icon's decision on the item ``item`` names."""
    return {
        "stage": "all",
        "decide": action,
        "item": str(item),
        "version": version,
        "request_key": str(uuid4()),
        "note": "",
    } | fields


def bulk(item, version="0", action="ignore"):
    """The bulk bar's decision on ``item`` alone."""
    return {
        "stage": "all",
        "bulk": action,
        "bulk_key": str(uuid4()),
        "bulk_note": "",
        "item": [f"{item}:{version}"],
    }


def nothing_recorded():
    """No review, request, run or export exists."""
    return not any(
        model.objects.exists()
        for model in (
            PledgeReview,
            LimitationReview,
            AdditionalInformationItem,
            AdditionalInformationRevision,
            ReviewRun,
            ExportRequest,
        )
    )


def exports():
    """Each page's export address with a well-formed form."""
    stored = InformationQuery().form_values()
    information = {
        key: value
        for key, value in stored.items()
        if key not in ("start", "end", "zone")
    }
    key = {"format": "csv", "request_key": str(uuid4()), "browser_timezone": "UTC"}
    return (
        ("pledges_to_enter_export", {"format": "csv", "browser_timezone": "UTC"}),
        ("limitations_export", {"format": "csv", "browser_timezone": "UTC"}),
        ("information_export", information | key),
        ("financial_export", FinancialQuery().form_values() | key),
    )


def test_the_pages_list_testing_answers_read_only(rehearsals, google):
    """An Administrator's pages in Testing: the notice, the rehearsal's rows,
    no action, an unavailable export; every decision and download sent anyway
    refused and nothing recorded; then go-live, after which a page drawn
    before it refuses its in-place reads and a new load draws Production."""
    found = rehearsals
    sent = answer(
        found.harness, "2,222.00", "Please call us", attend=False, serve=False
    )
    queue = reverse("admin:information_queue")
    item = reverse("admin:information_item", args=[sent.pk])
    admin, signed = signed_in()
    assert signed.status_code == 302
    lists = {
        PLEDGES: b"$2,222.00",
        LIMITATIONS: b"Cannot attend Mass or prayer services",
        queue: b"Please call us",
    }
    drawn = {}
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route, words in lists.items():
            response, body = search(admin, route, {"stage": "all"})
            assert response.status_code == 200 and NOTICE in body, route
            assert words in body and b"1,111.00" not in body, route
            assert b"Earlier words" not in body, route
            assert not [marker for marker in ACTIONS if marker in body], route
            assert NO_EXPORT in body, route
            region = body[body.index(b"data-table-region") :]
            assert region.index(NOTICE) < region.index(b"<table"), route
            buttons = re.findall(rb'<button[^>]*name="format"[^>]*>', body)
            assert len(buttons) == 3, route
            assert all(b" disabled" in button for button in buttons), route
            drawn[route] = DRAWN.search(body).group(1)
        # Financial stewardship: the figures, the table and the export.
        response, body = search(admin, FINANCIAL, {"scope": "historical"})
        assert response.status_code == 200 and NOTICE in body and NO_EXPORT in body
        assert b"Current Testing pledges by Family" in body
        assert b"2,222" in body and b"1,111" not in body
        assert b"3,333" not in body
        buttons = re.findall(rb'<button[^>]*name="format"[^>]*>', body)
        assert len(buttons) == 3 and all(b" disabled" in found for found in buttons)
        drawn[FINANCIAL] = DRAWN.search(body).group(1)
        # One Information request's page: its text, its Family's contact
        # details, no pointer to a decision.
        response, body = get(admin, item)
        assert response.status_code == 200 and NOTICE in body
        assert b"Please call us" in body and b"Contact details" in body
        assert b"Decide this request" not in body
        drawn[item] = DRAWN.search(body).group(1)
        assert len(set(drawn.values())) == 1

        # Decisions sent anyway, on each kind of item, one row and in bulk.
        edit = {"value_amount": "5", "value_frequency": "monthly"}
        posts = [
            (PLEDGES, decide(sent.pk)),
            (PLEDGES, decide(sent.pk, action="edit", **edit)),
            (PLEDGES, decide(sent.pk, action="ignore")),
            (PLEDGES, decide(sent.pk, action="entered_by_hand")),
            (PLEDGES, decide(sent.pk, action="back_to_review", note="Again")),
            (PLEDGES, bulk(sent.pk)),
            *(
                (LIMITATIONS, form)
                for answered in ("f1", "m1-3")
                for form in (
                    decide(answered),
                    decide(answered, action="ignore"),
                    decide(answered, action="handled"),
                    decide(answered, action="back_to_review", note="Again"),
                    bulk(answered),
                )
            ),
            *(
                (queue, form)
                for version in ("0", "1")
                for form in (
                    decide(sent.pk, version),
                    decide(sent.pk, version, "ignore"),
                    decide(sent.pk, version, "handled"),
                    decide(sent.pk, version, "back_to_review", note="Again"),
                    bulk(sent.pk, version),
                )
            ),
        ]
        for route, form in posts:
            response, _body = search(admin, route, form)
            assert response.status_code == 403, (route, form)
        for name, form in exports():
            response, body = search(admin, reverse(f"admin:{name}"), form)
            assert response.status_code == 409 and NO_EXPORT in body, name
    assert nothing_recorded()

    # Go-live deletes the rehearsals: each page drawn with them refuses its
    # in-place reads before anything is read or audited, a decision among
    # them, and a new load draws Production.
    harness = activate_response_service(found.harness)
    complete_empty_catchup(harness.campaign, uuid4())
    assert counted_now(found.campaign_id) == ResponseScope(found.campaign_id)
    before = AuditEvent.objects.count()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route, token in drawn.items():
            read = (
                get(admin, route, **in_place(token))
                if route == item
                else search(admin, route, {}, **in_place(token))
            )
            assert read[0].status_code == 410 and b"Reload the page" in read[1], route
        for route, form in (
            (PLEDGES, decide(sent.pk)),
            (LIMITATIONS, decide("f1")),
            (queue, decide(sent.pk, "1")),
        ):
            response, _body = search(admin, route, form, **in_place(drawn[route]))
            assert response.status_code == 410, route
        assert AuditEvent.objects.count() == before
        for route in (*lists, FINANCIAL):
            response, body = get(admin, route)
            assert response.status_code == 200 and NOTICE not in body, route
            assert NO_EXPORT not in body and b"2,222" not in body, route
            assert DRAWN.search(body).group(1) != drawn[route]
        # The Testing request's page is gone with its answer.
        assert get(admin, item)[0].status_code == 403
    assert nothing_recorded()


def browser_for(google, email, subject):
    """A signed-in browser for ``email``."""
    google[0].update(email=email, sub=subject)
    browser, signed = signed_in()
    assert signed.status_code == 302
    return browser


def test_testing_answers_have_the_same_readers_as_live_ones(rehearsals, google):
    """Staff without the Family pledges designation get no Pledges page, no
    Family row on Financial stewardship and no Cannot contribute row on
    Limitations, as in Production; a Ministry leader gets none of the pages."""
    found = rehearsals
    sent = answer(found.harness, "0", "Please call us", attend=False, give=False)
    store = found.harness.service.store
    for email, roles in (
        ("staff@example.org", ("staff",)),
        ("leader@example.org", ("ministry_leader",)),
    ):
        rule = {"operation": "add", "section": "login_rules"} | address(
            email, roles=roles
        )
        assert change(store, store.active(), uuid4(), [rule]).state == "applied"
    queue = reverse("admin:information_queue")
    item = reverse("admin:information_item", args=[sent.pk])
    staff = browser_for(google, "staff@example.org", "synthetic-staff")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(staff, PLEDGES)
        assert response.status_code == 403
        assert b"designated to see individual Family pledges" in body
        response, body = get(staff, FINANCIAL)
        assert response.status_code == 200 and NOTICE in body
        assert b"Individual Family pledges are shown only to people" in body
        assert b"Current Testing pledges by Family" not in body
        response, body = search(staff, LIMITATIONS, {"stage": "all"})
        assert response.status_code == 200 and NOTICE in body
        listed = body[body.index(b"<tbody>") : body.index(b"</tbody>")]
        assert b"Cannot attend Mass or prayer services" in listed
        assert b"Cannot contribute financially" not in listed
        for route in (queue, item):
            response, body = get(staff, route)
            assert response.status_code == 200 and b"Please call us" in body
    designated = actor(found.harness, ("administrator",), ())
    assert reads(found, found.scope, designated)["limitations"]["contributions"]
    leader = browser_for(google, "leader@example.org", "synthetic-leader")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route in (PLEDGES, FINANCIAL, LIMITATIONS, queue, item):
            response, body = get(leader, route)
            assert response.status_code == 403 and b"Please call us" not in body


def test_no_review_is_started_on_testing_answers(rehearsals, google):
    """Review one at a time in Testing: the start page says why none can be
    started, with no form; a start posted anyway is a 409 that stores no run;
    a run page shows no Testing answer and no action on one. After go-live the
    form is back."""
    found = rehearsals
    sent = answer(found.harness, "2,222.00", "Please call us", attend=False)
    admin, signed = signed_in()
    assert signed.status_code == 302
    family = FamilyCampaign.objects.get(campaign_id=found.campaign_id, family_duid=1)
    reader = PortalUser.objects.get(email="admin@example.org").pk
    # A run naming each stream's Testing item, which no start could store.
    runs = [
        ReviewRun.objects.create(
            user_id=reader,
            campaign_id=found.campaign_id,
            stream=stream,
            filters={"mode": "basic", "stage": "waiting", "search_used": False},
            sort="name",
            subjects=[
                {"kind": "family", "key": "", "family": str(family.pk), "items": [item]}
            ],
        )
        for stream, item in (
            ("pledges", str(sent.pk)),
            ("limitations", "f1"),
            ("information", str(sent.pk)),
        )
    ]
    words = b"Testing answers can&#x27;t be reviewed one at a time yet"
    start = {"mode": "basic", "sort": "name", "start": "1"}
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(admin, START)
        assert response.status_code == 200
        assert words in body or words.replace(b"&#x27;", b"'") in body
        assert b'id="review-wizard-start"' not in body
        for stream in ("census", "ministry", "pledges", "limitations", "information"):
            response, body = search(admin, START, start | {"stream": stream})
            assert response.status_code == 409, stream
            assert b'id="review-start-testing"' in body
        # A run's pages read live items only: nothing is listed to act on.
        for run in runs:
            response, body = get(admin, f"{START}1/?run={run.pk}")
            assert response.status_code == 200 and b"No longer listed" in body
            assert b"data-row-action=" not in body, run.stream
            assert b"2,222" not in body and b"Please call us" not in body
    assert ReviewRun.objects.count() == len(runs)
    harness = activate_response_service(found.harness)
    complete_empty_catchup(harness.campaign, uuid4())
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(admin, START)
    assert response.status_code == 200 and b'id="review-wizard-start"' in body
    assert b"review-start-testing" not in body
