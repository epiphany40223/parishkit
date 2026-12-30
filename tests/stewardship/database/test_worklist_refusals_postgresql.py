"""A refused bulk decision records nothing, and its notice says so (#4299).

Each list whose rows Staff type into ParishSoft (Census changes, Ministry
requests, Pledges): two accepted rows are drawn, a colleague changes one of
them, and Entered by hand is chosen for both. Whichever of the two changed,
neither is marked, no review or audit row is written, and the notice says that
none was recorded instead of naming the changed row alone.
"""

from dataclasses import asdict
from uuid import uuid4

import pytest

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Action
from parishkit.stewardship.reports.census_worklist import CensusDecisions, notice_name
from parishkit.stewardship.reports.pledge_models import PledgeReview
from parishkit.stewardship.reports.pledge_review import (
    PledgeDecisions,
    read_items,
    version_of,
)
from parishkit.stewardship.responses.models import (
    ProposalResolution,
    ProposalReview,
    Submission,
)
from parishkit.stewardship.web.review_worklist import WorklistDecision, record
from parishkit.stewardship.workflows.models import (
    MinistryRosterEntry,
    MinistryWorkflowRevision,
)
from parishkit.stewardship.workflows.review import MinistryDecisions

from ..test_financial_answers import CHECK, OPTIONS
from .census_decisions import decide as decide_census
from .census_decisions import fresh
from .response_builders import activate_response_service, load_form
from .role_grants import web_login
from .task_logins import task_login
from .test_census_pipeline_review_postgresql import prepared
from .test_financial_report_postgresql import family_session, head, pledge
from .test_financial_source_postgresql import financial_source
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_review_postgresql import decide as decide_ministry
from .test_ministry_review_postgresql import requests
from .test_pledge_review_postgresql import Actor, admin
from .test_pledge_review_postgresql import decide as decide_pledge

pytestmark = [
    pytest.mark.django_db(transaction=True),
    # The changed row is locked first in one case and last in the other.
    pytest.mark.parametrize("changed", [0, 1], ids=["first", "last"]),
]


def refused(service, principal, versions, *tables):
    """Mark every row of ``versions`` entered by hand; the notice.

    ``versions`` are the rows as the page drew them. Nothing may be added to
    ``tables`` or to the audit log.
    """
    tables = (*tables, AuditEvent)
    before = [table.objects.count() for table in tables]
    decision = WorklistDecision(
        Action.ENTERED_BY_HAND, versions, "", uuid4(), bulk=True
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        notice = record(service, principal, decision)
    assert [table.objects.count() for table in tables] == before
    assert notice.refused == "stale_version"
    return notice


def expected(name):
    """The notice of two rows of which someone else changed ``name``."""
    return (
        f"None of the 2 was recorded. {name} was changed by someone else. Choose "
        "the button again for the others."
    )


def test_census_changes(response_service, changed):
    """Two changes entered by hand, one sent back to review meanwhile."""
    harness, colleague, staff, rows = prepared(response_service)
    chosen = sorted((rows["prefix"], rows["home_address"]), key=lambda row: row.pk)
    decide_census(harness, staff, chosen, "accept")
    chosen = [fresh(row) for row in chosen]
    drawn = {str(row.pk): row.version for row in chosen}
    decide_census(harness, colleague, [chosen[changed]], "back_to_review")
    notice = refused(
        CensusDecisions(harness.service.store, harness.campaign.pk),
        actor(harness, {"staff"}, ()),
        drawn,
        ProposalReview,
        ProposalResolution,
    )
    assert notice == expected(notice_name(chosen[changed]))
    assert fresh(chosen[1 - changed]).execution == "pending"


def test_ministry_requests(response_service, changed):
    """A join and a leave, one sent back to review meanwhile."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    chosen = sorted(requests(), key=lambda row: row.pk)
    for request in chosen:
        decide_ministry(harness, staff, "accept", request)
    drawn = {str(row.pk): row.version for row in chosen}
    decide_ministry(harness, staff, "back_to_review", chosen[changed])
    notice = refused(
        MinistryDecisions(
            harness.service.store,
            harness.campaign.pk,
            namer=lambda request_id: f"request {request_id}",
        ),
        staff,
        drawn,
        MinistryWorkflowRevision,
        MinistryRosterEntry,
    )
    assert notice == expected(f"request {chosen[changed].pk}")
    assert not MinistryRosterEntry.objects.exists()


def test_pledges(response_service, changed):
    """Two Families' pledges, one sent back to review meanwhile."""
    harness = response_service
    financial_source(
        harness, options=map(asdict, OPTIONS), extra_members={21: head(21, 2)}
    )
    harness = activate_response_service(harness)
    with web_login():
        pledge(harness, load_form(harness), shares={CHECK: ""})
        second = family_session(harness, 2)
        pledge(second, load_form(second), shares={CHECK: ""})
    chosen = list(Submission.objects.order_by("pk"))
    assert len(chosen) == 2
    staff = admin()
    decide_pledge(harness, staff, "accept", chosen)
    items = read_items(harness.campaign.pk)
    # The service goes through the rows in the order the page sent them.
    drawn = {str(row.pk): version_of(items[row.pk]) for row in chosen}
    decide_pledge(harness, staff, "back_to_review", [chosen[changed]])
    notice = refused(
        PledgeDecisions(
            harness.service.store,
            harness.campaign.pk,
            namer=lambda item_id: f"pledge {item_id}",
        ),
        Actor(staff),
        drawn,
        PledgeReview,
    )
    assert notice == expected(f"pledge {chosen[changed].pk}")
    assert not PledgeReview.objects.filter(entered=True).exists()
