"""Census changes lists Testing answers, read-only (#3151).

While the site is in Testing mode with an active rehearsal, the answers that
count are that rehearsal's (``response_dashboard.counted_now``). Census
changes lists the rehearsal's changes to Staff and Administrators under the
shared Testing answers notice, with no row action, bulk action, Add, export
or Update ParishSoft; its endpoints refuse a Testing change sent anyway.
Production reads what it read before (the earlier tests of the page,
unedited). A page drawn with Testing answers refuses its in-place reads once
go-live ends the rehearsal. Pages are read over HTTP as the restricted web
login. Ministry requests, and two rehearsals' records at once, are in
``test_testing_ministry_postgresql.py``.
"""

import re
from uuid import uuid4

import pytest
from django.db import transaction
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.census_changes import CensusQuery, census_changes
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.responses.models import (
    CensusAddition,
    ProposalResolution,
    ProposalReview,
    ProposedChange,
)

from .auth_builders import signed_in
from .campaign_builders import complete_empty_catchup
from .response_builders import activate_response_service, start, submit_live
from .task_logins import task_login
from .test_information_followup_postgresql import search
from .test_ministry_reports_postgresql import actor

pytestmark = pytest.mark.django_db(transaction=True)

CENSUS = "/admin/reports/census/"
# The answers a page was drawn with, from its head (``drawn_answers``).
DRAWN = re.compile(rb'<meta name="parishkit-answers" content="([^"]+)">')
# What a worklist draws for any action: a row icon, the bulk bar, Add.
ACTIONS = (b"data-row-action=", b"data-bulk-action", b'name="decide" value="add"')
NO_EXPORT = b"t be exported yet."


def in_place(token, **headers):
    """An in-place read's headers, as ui-v1.js sends them, by WSGI name."""
    return {
        "HTTP_X_REQUESTED_WITH": "fetch",
        "HTTP_X_PARISHKIT_ANSWERS": token.decode(),
        **headers,
    }


def decide_form(item, action, **fields):
    """A row icon's decision on ``item`` (a change or a request)."""
    return {
        "stage": "all",
        "decide": action,
        "item": str(item.pk),
        "version": str(item.version),
        "request_key": str(uuid4()),
        "note": "",
    } | fields


def bulk_form(item, action):
    """The bulk bar's decision on ``item`` alone."""
    return {
        "stage": "all",
        "bulk": action,
        "bulk_key": str(uuid4()),
        "bulk_note": "",
        "item": [f"{item.pk}:{item.version}"],
    }


def web(read):
    """Run ``read`` as the restricted web login, in one transaction."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        return read()


def census(harness, principal, scope):
    """Census changes' rows of ``scope``, every stage and History."""
    query = CensusQuery.parse({"status": "all", "history": "yes"})
    return web(
        lambda: census_changes(harness.campaign.pk, query, principal, scope=scope)
    )["rows"]


def test_census_changes_lists_the_rehearsals_changes_read_only(
    response_service, google
):
    """In Testing, the page lists the rehearsal's changes under the notice,
    with no action, export or Update ParishSoft; a decision and a download
    sent anyway are refused; the live scope reads none of them; and after
    go-live a page drawn with them refuses its in-place reads."""
    harness = response_service
    start(harness)
    submission = submit_live(harness)
    campaign_id = harness.campaign.pk
    scope = counted_now(campaign_id)
    assert scope == ResponseScope(campaign_id, "testing", submission.rehearsal_epoch_id)
    admin, login_ = signed_in()
    assert login_.status_code == 302
    principal = actor(harness, ("administrator",), ())

    # One scope per read: the rehearsal's changes, and none of them live.
    assert {row["label"] for row in census(harness, principal, scope)} == {
        "First name",
        "Home address",
    }
    assert census(harness, principal, ResponseScope(campaign_id)) == []

    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(admin, CENSUS, {"stage": "all"})
    assert response.status_code == 200
    assert b"data-testing-answers" in body and b"Requested" in body
    assert not [marker for marker in ACTIONS if marker in body]
    # The export and Update ParishSoft are unavailable, each saying why.
    assert NO_EXPORT in body and b'aria-describedby="census-export-testing"' in body
    assert b'id="publication-testing-reason"' in body
    testing = DRAWN.search(body).group(1)

    # Every decision sent anyway is denied, as on an unknown change, and
    # records nothing: the service reads live changes only. Add is refused
    # too: it needs a Family's live response.
    change = ProposedChange.objects.get(submission=submission, field="first_name")
    posts = [
        decide_form(change, "accept"),
        decide_form(change, "edit", value="Other"),
        decide_form(change, "ignore"),
        decide_form(change, "entered_by_hand"),
        decide_form(change, "back_to_review", note="Again"),
        bulk_form(change, "accept"),
        bulk_form(change, "ignore"),
    ]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        statuses = [search(admin, CENSUS, form)[0].status_code for form in posts]
        added = {
            "stage": "all",
            "decide": "add",
            "request_key": str(uuid4()),
            "note": "",
            "value_field": "nickname",
            "value_family": "1",
            "value_member": "3",
            "value_nickname": "Bo",
            "value_in_place_of": "",
        }
        response, body = search(admin, CENSUS, added)
    assert statuses == [403] * 7
    assert response.status_code == 400 and b"only for a Family that responded" in body
    assert not ProposalReview.objects.exists()
    assert not ProposalResolution.objects.exists()
    assert not CensusAddition.objects.exists()
    change.refresh_from_db()
    assert (change.decision, change.execution) == ("unreviewed", "pending")
    # So does a download.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(
            admin,
            reverse("admin:census_changes_export"),
            {"format": "csv", "browser_timezone": "UTC"},
        )
    assert response.status_code == 409 and NO_EXPORT in body

    # Go-live deletes the rehearsal's records: the page drawn with them
    # refuses its in-place reads, and a new load draws Production.
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    assert counted_now(campaign_id) == ResponseScope(campaign_id)
    viewed = AuditEvent.objects.filter(event_type="census_changes_viewed")
    before = viewed.count()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(admin, CENSUS, {"stage": "all"}, **in_place(testing))
        assert response.status_code == 410 and b"Reload the page" in body
        # Refused before anything is read or audited.
        assert viewed.count() == before
        response, body = search(admin, CENSUS, {"stage": "all"})
    assert response.status_code == 200 and b"data-testing-answers" not in body
    assert DRAWN.search(body).group(1) != testing
    assert b"publication-testing-reason" not in body and NO_EXPORT not in body
