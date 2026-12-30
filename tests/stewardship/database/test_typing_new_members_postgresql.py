"""New Members on Ministry requests' List for typing (#4306), on the web login.

Whoever types from the paper must not add a person whom somebody has added already.
Each case brings a New Member's change to one state, as Staff or a refresh does, and
reads the line that the download then prints.
"""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports import ministry_followup_exports
from parishkit.stewardship.responses.models import AddedMemberLink

from .auth_builders import signed_in
from .census_decisions import decide as census_decide
from .task_logins import task_login
from .test_information_followup_postgresql import search
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_review_postgresql import decide
from .test_new_member_requests_postgresql import (
    OTHER,
    PANTRY,
    PERSON,
    added,
    asked,
    person,
    refresh,
)
from .test_policy_postgresql import user
from .test_published_refresh_postgresql import mark
from .test_roster_entries_postgresql import EXPORT, ROUTE

pytestmark = pytest.mark.django_db(transaction=True)

# By case: the words under the name, and the DUID.
CASES = {
    "not decided": ("not accepted in Census changes yet", ""),
    "accepted": ("not marked entered yet", ""),
    "entered with a DUID": ("entered in ParishSoft", str(PERSON)),
    "entered without one": ("entered, DUID unknown", ""),
    "linked by a refresh": ("entered in ParishSoft", str(PERSON)),
    # As the refresh check goes by it: what Staff typed last wins over a link.
    "linked, then corrected": ("entered in ParishSoft", str(OTHER)),
    "the mark undone": ("not marked entered yet", ""),
}


def bring(harness, staff, change, case):
    """Bring the New Member's ``change`` to ``case``'s state."""
    if case == "accepted":
        census_decide(harness, staff, [change], "accept")
    elif case in ("entered with a DUID", "the mark undone"):
        change = mark(harness, staff, change, str(PERSON))
    elif case != "not decided":
        change = mark(harness, staff, change, "")
    if case.startswith("linked"):
        refresh(harness, people={PERSON: {}})
        assert AddedMemberLink.objects.get().member_key == str(PERSON)
    if case == "linked, then corrected":
        mark(harness, staff, person(change.entity_key), str(OTHER))
    if case == "the mark undone":
        census_decide(harness, staff, [change], "back_to_review", note="Not this one")


@pytest.mark.parametrize("case", CASES)
def test_the_line_says_how_far_the_person_is(
    response_service, google, monkeypatch, case
):
    """The person's own read runs once, for the list alone: the page and the other
    files run no statement more than before."""
    harness = setup(response_service)
    user("admin@example.org")
    browser, login = signed_in()
    assert login.status_code == 302
    staff = actor(harness, {"staff"}, ())
    change = added(harness, PANTRY)
    bring(harness, staff.identity, change, case)
    decide(harness, staff, "accept", asked(change))
    made, draw = [], ministry_followup_exports.typing_pdf

    def drawing(cells, zone, **options):
        """Note what the PDF is drawn from, then draw it."""
        made.append(cells)
        return draw(cells, zone, **options)

    monkeypatch.setattr(ministry_followup_exports, "typing_pdf", drawing)

    def reads(address, form):
        """How often answering ``form`` reads the New Members' states."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            assert search(browser, address, form)[0].status_code == 200
        assert len(queries) > 5
        return sum("AS taken_back" in query["sql"] for query in queries)

    view = {"stage": "to_enter_by_hand"}
    assert reads(ROUTE, view) == 0
    assert reads(EXPORT, view | {"format": "csv", "timezone": "UTC"}) == 0
    assert reads(EXPORT, view | {"format": "typing", "timezone": "UTC"}) == 1
    ((line,),) = made
    words, duid = CASES[case]
    assert line[1].endswith(f"\nNew Member: {words}") and line[2] == duid
