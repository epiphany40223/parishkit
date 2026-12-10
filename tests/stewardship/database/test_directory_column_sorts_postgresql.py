"""The directory's envelope number, deliverable and Responded sorts (#2996).

Migration 0227 adds them to the installed selection
(``stewardship_directory_report_v2``) and to the audit schema. The fixture
below is seven Families, read as the restricted web login:

====  ======  ========  =================  =========
DUID  Name    Envelope  Deliverable        Responded
====  ======  ========  =================  =========
1     Example 30        provider_refused   Yes
7     Able    0         no_address         No
8     Baker   5         invalid_address    No
9     Carter  30        no_head            No
10    Dunn    (none)    deliverable        No
11    Adams   (none)    no_address         No
12    Evans   100       deliverable        No
====  ======  ========  =================  =========

So each order has ties (Example and Carter's envelope 30, Able and Adams'
reason, every No), blanks (Dunn's null and Adams' missing envelope number),
an envelope 0 and numbers whose text order differs from their numeric one.
The tests of Families that left and of a Testing view use the funnel
campaign instead, whose responses are dated now so its lists count them,
and the paging test 52 Families of its own.
"""

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import transaction
from django.urls import reverse

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.directories import DirectoryQuery, staff_entered
from parishkit.stewardship.reports.directory_exports import create_directory_export
from parishkit.stewardship.reports.export_models import DirectoryExportSnapshot

from .auth_builders import signed_in
from .campaign_builders import campaign_clock
from .response_builders import activate_response_service, response_source
from .test_background_grants_postgresql import task_login
from .test_directories_postgresql import page
from .test_financial_exports_postgresql import staff_entered as mark_staff_entered
from .test_information_followup_postgresql import search
from .test_policy_postgresql import user
from .test_recipient_suppressions_postgresql import refused, remember
from .test_report_workspace_postgresql import read
from .test_response_dashboard_postgresql import site_mode
from .test_response_metrics_postgresql import (  # noqa: F401
    funnel,
    funnel_source,
    live_login,
    open_form,
)
from .test_response_metrics_postgresql import respond as respond_counted
from .test_source_families_postgresql import prepare, promote
from .test_weekly_observation_postgresql import respond

pytestmark = pytest.mark.django_db(transaction=True)

# Each sort token's DUID order over the fixture: ties keep the name order
# (ascending, whichever way the column sorts), and a blank envelope number
# is last either way.
ORDERS = {
    "envelope": [7, 8, 9, 1, 12, 11, 10],
    "envelope_desc": [12, 9, 1, 8, 7, 11, 10],
    "deliverable": [9, 7, 11, 8, 1, 10, 12],
    "deliverable_desc": [10, 12, 1, 8, 7, 11, 9],
    "responded": [7, 11, 8, 9, 10, 12, 1],
    "responded_desc": [1, 7, 11, 8, 9, 10, 12],
}


def sortable_source():
    """The seven Families above as ParishSoft data (Family 1's from the corpus)."""
    data = response_source()
    data.families[1] = data.families[1] | {"envelopeNumber": 30}
    for duid, name, envelope, email, head in (
        (7, "Able", 0, "", True),
        (8, "Baker", 5, "not-an-address", True),
        (9, "Carter", 30, "carter@example.org", False),
        (10, "Dunn", None, "dunn@example.org", True),
        (11, "Adams", "missing", "", True),
        (12, "Evans", 100, "evans@example.org", True),
    ):
        family = data.families[1] | {
            "familyDUID": duid,
            "familyID": duid + 100,
            "lastName": name,
            "envelopeNumber": envelope,
        }
        if envelope == "missing":
            del family["envelopeNumber"]
        data.families[duid] = family
        data.members[100 * duid] = data.members[3] | {
            "memberDUID": 100 * duid,
            "familyDUID": duid,
            "lastName": name,
            "emailAddress": email,
            "memberType": "Head" if head else "Other",
        }
    return data


@pytest.fixture
def sortable(live_response_service):
    """The seven Families above, Family 1's address refused and its response."""
    harness = live_response_service
    snapshot, claim = prepare(sortable_source())
    promote(snapshot, claim, harness.campaign, harness.rings)
    remember(refused(harness))
    respond(harness, "A response")
    return harness


def duids(report):
    """The listed Family DUIDs, in the page's order."""
    return [row["family_duid"] for row in report["rows"]]


def test_each_new_sort_orders_both_ways_with_blanks_last_and_ties_by_name(sortable):
    """Each token's order, the fixture's states and the funnel left unread."""
    by_duid = {row["family_duid"]: row for row in page(sortable)["rows"]}
    assert {duid: row["reason"] for duid, row in by_duid.items()} == {
        1: "provider_refused",
        7: "no_address",
        8: "invalid_address",
        9: "no_head",
        10: "deliverable",
        11: "no_address",
        12: "deliverable",
    }
    assert [duid for duid, row in by_duid.items() if row["responded"]] == [1]
    assert {duid: row["envelope"] for duid, row in by_duid.items()} == {
        1: "30",
        7: "0",
        8: "5",
        9: "30",
        10: None,
        11: None,
        12: "100",
    }
    for sort, expected in ORDERS.items():
        report = page(sortable, sort=sort)
        assert duids(report) == expected, sort
        # These orders read the selection's own columns, never the funnel.
        assert report["metadata"]["counted_at"] is None, sort
    # The orders combine with filters: No-reason Families only, by envelope.
    assert duids(page(sortable, sort="envelope_desc", reason="no_address")) == [7, 11]


def test_the_page_link_headings_audit_and_export_keep_the_sort(sortable, google):
    """A link preset opens the page in that order and the export follows it.

    The heading shows the order (``aria-sort``) and offers the other
    direction; the address bar keeps the sort (``data-page-address``); the
    export form and every heading and navigator form carry it; the audit
    entry records it; and the captured export lists the page's order.
    """
    route = reverse("admin:family_directory")
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, route + "?sort=envelope_desc")
        assert response.status_code == 200
        text = body.decode()
        assert f'href="{route}?sort=envelope_desc" data-page-address' in text
        heading = re.search(r'<th scope="col"[^>]*data-sort-column="envelope">', text)
        assert heading and 'aria-sort="descending"' in heading[0]
        # The envelope heading now offers ascending; the others their first.
        for column, target in (
            ("envelope", "envelope"),
            ("deliverable", "deliverable"),
            ("responded", "responded"),
        ):
            cell = text.split(f'data-sort-column="{column}">')[1].split("</th>")[0]
            assert f'name="sort" value="{target}"' in cell, column
        export = text.split('id="table-export"')[1].split("</form>")[0]
        assert '<input type="hidden" name="sort" value="envelope_desc">' in export
        # The rows follow the order: each Family's DUID cell in turn.
        cells = re.findall(
            r'<td class="numeric">(\d+)</td>\s*<td class="numeric">', text
        )
        assert [int(cell) for cell in cells] == ORDERS["envelope_desc"]
        # A heading's POST (with the private filters) keeps working, and a
        # sort the selection does not know is refused.
        response, body = search(browser, route, {"sort": "responded_desc"})
        assert response.status_code == 200
        assert b'aria-sort="descending" data-sort-column="responded"' in body
        assert search(browser, route, {"sort": "envelope_up"})[0].status_code == 400
    contexts = AuditContext.objects.filter(
        event__event_type="family_directory_viewed"
    ).values_list("context", flat=True)
    assert {"envelope_desc", "responded_desc"} <= {
        context["directory_sort"] for context in contexts
    }
    # The export captures every match in the page's order.
    actor = user("admin@example.org").pk
    for sort in ("deliverable_desc", "envelope"):
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            request = create_directory_export(
                sortable.service.store,
                actor,
                campaign_id=sortable.campaign.pk,
                query=DirectoryQuery(sort=sort),
                postal=False,
                mac=sortable.rings.mac,
                format="csv",
                browser_timezone="UTC",
                request_key=uuid4(),
            )
            captured = DirectoryExportSnapshot.objects.get(
                pk=request.directory_snapshot_id
            )
        assert captured.parameters["filters"]["sort"] == sort
        assert duids(captured.document) == ORDERS[sort], sort


def test_families_that_left_sort_between_no_and_yes(funnel):  # noqa: F811
    """No longer in this campaign and Not in ParishSoft sort as one state,
    after every No reason and before Yes, ties by name (#2996).

    The funnel campaign's five Families respond (live, dated now, so the
    Submitted list counts them). A later refresh takes Family 11's head
    email away (No head email address), registers Family 12 elsewhere (No
    longer in this campaign) and drops Family 13 from the data altogether
    (Not in ParishSoft). The Submitted list keeps both that left, as the
    dashboard counts them; Family 1 (Example) and Family 14 stay Yes.
    """
    harness = activate_response_service(funnel[0])
    respond_counted(harness)
    for duid in (11, 12, 13, 14):
        family = live_login(harness, duid)
        open_form(family)
        respond_counted(family)
    data = funnel_source()
    data.members[111] = data.members[111] | {"emailAddress": ""}
    data.families[12] = data.families[12] | {"registeredOrganizationID": 999}
    del data.families[13]
    del data.members[113]
    snapshot, claim = prepare(data)
    # After the activation's eligibility dates, as a later refresh is.
    with campaign_clock(database_now() + timedelta(days=1)):
        promote(snapshot, claim, harness.campaign, harness.rings)
    report = page(harness, response="submitted", sort="deliverable")
    labels = {row["family_duid"]: str(row["reason_label"]) for row in report["rows"]}
    assert labels == {
        11: "No head email address",
        12: "No longer in this campaign",
        13: "Not in ParishSoft",
        1: "Deliverable email available",
        14: "Deliverable email available",
    }
    # Family 12's name sorts before Family 13's, which the data no longer has.
    assert duids(report) == [11, 12, 13, 1, 14]
    report = page(harness, response="submitted", sort="deliverable_desc")
    assert duids(report) == [1, 14, 12, 13, 11]


def test_a_response_staff_entered_sorts_as_responded(sortable):
    """A response Staff entered through Open form is a Yes like any other."""
    submission = respond(live_login(sortable, 12), "Entered by Staff")
    mark_staff_entered(submission.pk, user("admin@example.org").pk)
    # The page's Staff-entered tag reads it (directories.staff_entered).
    rows = page(sortable)["rows"]
    family_id = next(str(row["family_id"]) for row in rows if row["family_duid"] == 12)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        assert staff_entered(sortable.campaign.pk, [family_id]) == {family_id}
    # No by name (Able, Adams, Baker, Carter, Dunn), then Yes (Evans, Example).
    assert duids(page(sortable, sort="responded")) == [7, 11, 8, 9, 10, 12, 1]
    assert duids(page(sortable, sort="responded_desc")) == [12, 1, 7, 11, 8, 9, 10]


def test_a_testing_view_sorts_a_responded_link_by_family(funnel, google):  # noqa: F811
    """A Testing page has no Responded column, so a Responded sort, linked or
    posted, falls back to Family: the page marks Family ascending and the
    audit entry records name (``DirectoryQuery.in_mode``, #2996)."""
    site_mode("testing")
    route = reverse("admin:family_directory")
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for response, body in (
            read(browser, route + "?sort=responded_desc"),
            search(browser, route, {"sort": "responded"}),
        ):
            assert response.status_code == 200
            text = body.decode()
            assert "data-testing-responses" in text
            assert 'data-sort-column="responded"' not in text
            heading = re.search(r'<th scope="col"[^>]*data-sort-column="family">', text)
            assert heading and 'aria-sort="ascending"' in heading[0]
            export = text.split('id="table-export"')[1].split("</form>")[0]
            assert "responded" not in export
    contexts = list(
        AuditContext.objects.filter(
            event__event_type="family_directory_viewed",
            context__outcome="succeeded",
        ).values_list("context", flat=True)
    )
    assert len(contexts) == 2
    assert {context["directory_sort"] for context in contexts} == {"name"}
    assert {context["report_mode"] for context in contexts} == {"testing"}


def test_a_new_sort_pages_fifty_rows_with_no_repeat_or_gap(response_service):
    """Page 2 continues page 1 exactly under a new sort, through a tie.

    52 Families: Family 1 (Example, envelope 3) and 51 named Family whose
    envelope numbers repeat 0 to 4, every ninth one blank. Descending, the
    five blanks come last and the 50-row boundary falls among them; under
    Responded every Family ties (none responded), so the name and the DUID
    alone order both pages.
    """
    harness = response_service
    data = response_source()
    data.families[1] = data.families[1] | {"envelopeNumber": 3}
    envelopes = {1: 3}
    for duid in range(10, 61):
        family = data.families[1] | {
            "familyDUID": duid,
            "familyID": duid + 100,
            "lastName": "Family",
            "envelopeNumber": duid % 5,
        }
        if duid % 9 == 0:
            del family["envelopeNumber"]
        data.families[duid] = family
        envelopes[duid] = family.get("envelopeNumber")
        data.members[1000 + duid] = data.members[3] | {
            "memberDUID": 1000 + duid,
            "familyDUID": duid,
            "memberType": "Other",
            "emailAddress": "",
        }
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    # Blank last, then the number descending, then the name, then the DUID.
    by_envelope = sorted(
        envelopes,
        key=lambda duid: (
            envelopes[duid] is None,
            -(envelopes[duid] or 0),
            duid != 1,  # Example before Family
            duid,
        ),
    )
    for sort, expected in (
        ("envelope_desc", by_envelope),
        ("responded_desc", [1, *range(10, 61)]),
    ):
        first, second = page(harness, sort=sort), page(harness, sort=sort, page="2")
        assert first["total"] == second["total"] == 52, sort
        assert len(first["rows"]) == 50 and len(second["rows"]) == 2, sort
        assert duids(first) + duids(second) == expected, sort
    assert by_envelope[-5:] == [18, 27, 36, 45, 54]
