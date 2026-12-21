"""The "cannot participate" box shows the Family's last answer (#3491).

A response has no answer for a Member whom ParishSoft did not list then, or whom
the Family reported as moved or deceased. The next form that has the Member shows
what the Family last answered for them, over the real form, Staff's services and
the restricted web login. ``test_member_service`` has which answer counts.
"""

from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.responses.models import AddedMemberLink, ProposedChange

from .census_decisions import decide
from .response_builders import answers_for, revisit
from .role_grants import web_login
from .test_added_member_links_postgresql import added, created, entered
from .test_member_request_authority_postgresql import restart_rehearsal
from .test_ministry_reports_postgresql import setup
from .test_ministry_submit_postgresql import BOTH, Home
from .test_ministry_submit_postgresql import added as added_member
from .test_stale_submit_postgresql import Device

pytestmark = pytest.mark.django_db(transaction=True)

# Member 4 is in Food pantry.
FOUR, PANTRY = "4", 9
ROSTERS = {FOUR: (PANTRY,)}


def box(form, who=FOUR):
    """Whether the form shows the box checked for a Member."""
    return form["service"]["members"][who]["cannot_serve"]


def page(form, checked=None):
    """The answers for ``form`` left as drawn, or with Member 4's box set to
    ``checked``, with the leaves that a checked box needs. That family-v1.js sends
    them for a box drawn checked is in ``browser/test_family_service.py``."""
    answers = answers_for(form)
    answers["service"] = {
        group: {
            key: dict(form["service"][group][key])
            for key in answers["ministries"][group]
        }
        for group in ("members", "proposed_members")
    }
    if checked is not None:
        answers["service"]["members"][FOUR]["cannot_serve"] = checked
    for key, entry in answers["service"]["members"].items():
        if entry["cannot_serve"]:
            current = form["ministries"]["members"][key]["current"]
            answers["ministries"]["members"][key] = {"join": [], "leave": current}
    return answers


def submit(home, checked=None):
    """The Family opens the form and submits it (``page``); the response."""
    form = home.open()
    return home.send(form, lambda answers: answers.update(page(form, checked)))


@pytest.fixture
def family(response_service):
    """Start the case: a Family that answered Yes for Member 4, which asks to leave
    Food pantry."""

    def begin(live=True, members=(FOUR,)):
        """The Family's ``Home``."""
        home = Home(response_service, live=live, members=members)
        home.refresh(ROSTERS)
        submit(home, True)
        assert home.states(FOUR) == [(PANTRY, "new")]
        return home

    return begin


def leave_out(home):
    """ParishSoft stops listing Member 4, and the Family submits meanwhile."""
    home.refresh(missing=(FOUR,))
    assert FOUR not in submit(home).answers["service"]["members"]


@BOTH
def test_a_member_left_out_of_one_response(family, live):
    """Back on the form, the box is checked. Left alone, it stores Yes with its leave,
    for which the request that stands is enough."""
    home = family(live)
    leave_out(home)
    home.refresh(ROSTERS)
    form = home.open()
    assert box(form) and not box(form, "3")
    assert form["ministries"]["members"][FOUR]["leave"] == [PANTRY]
    assert page(form) == page(form, True)
    response = submit(home)
    assert box(response.answers)
    assert response.answers["ministries"]["members"][FOUR]["leave"] == [PANTRY]
    assert home.states(FOUR) == [(PANTRY, "new")]


@pytest.mark.parametrize("decision", ["ignore", "edit"])
def test_a_leave_staff_decided_stays_decided(family, decision):
    """The box left checked asks nothing again, also after a response that left the
    Member out. Unchecked and then checked, it does. Staff edit the leave into Choir,
    which the Member is not in, so it is not on the form."""
    home = family()
    edit = {"value": "4"} if decision == "edit" else {}
    home.decide_request(home.request(FOUR, PANTRY), decision, **edit)
    decided = home.states(FOUR)
    leave_out(home)
    home.refresh(ROSTERS)
    form = home.open()
    assert box(form) and form["ministries"]["members"][FOUR]["leave"] == []
    submit(home)
    assert home.states(FOUR) == decided
    submit(home, False)
    submit(home, True)
    assert (PANTRY, "new") in home.states(FOUR)


def test_a_report_that_staff_ignored(family):
    """The Family reports Member 4 as moved, which withdraws the leave. Once Staff
    ignore the report the box is checked again, and the Submit asks once."""
    home = family()

    def moved(answers):
        """The report takes the Member's Ministries off the page."""
        answers["members"][FOUR] = {"moved_household": True, "confirmed": True}
        del answers["ministries"]["members"][FOUR]

    home.submit(moved)
    assert home.states(FOUR) == [(PANTRY, "cancelled")]
    report = ProposedChange.objects.get(field="moved_household")
    decide(home.harness, home.admin, [report], "ignore")
    assert box(home.open())
    submit(home)
    assert sorted(home.states(FOUR)) == [(PANTRY, "cancelled"), (PANTRY, "new")]


def test_a_later_no_counts(family):
    """The Family answered No before ParishSoft left the Member out."""
    home = family()
    submit(home, False)
    leave_out(home)
    home.refresh(ROSTERS)
    assert not box(home.open())


def test_an_earlier_rehearsal_does_not_count(family):
    """A new rehearsal starts without the last one's answers."""
    home = family(live=False)
    restart_rehearsal(home.harness)
    leave_out(home)
    home.refresh(ROSTERS)
    assert not box(home.open())


def test_an_out_of_date_page_without_the_member(family):
    """Its Submit stores No and names the Member (#3490), with no request that nobody
    made. The next form passes that No over and shows the Yes."""
    home = family()
    leave_out(home)
    device = Device.open(home.harness)
    home.refresh(ROSTERS)
    response, _ = device.submit()
    assert not box(response.answers)
    assert response.card_answers == {"unseen": [FOUR], "not_asked": [FOUR]}
    assert home.states(FOUR) == [(PANTRY, "new")]
    assert box(home.open())
    response = submit(home)
    assert box(response.answers) and response.card_answers is None
    assert home.states(FOUR) == [(PANTRY, "new")]


def test_an_out_of_date_page_that_showed_the_yes(family):
    """A refresh changes another Member while the page is open: what it sends for
    Member 4 is the Family's own answer."""
    home = family()
    leave_out(home)
    home.refresh(ROSTERS)
    device = Device.open(home.harness)
    device.answers = page(device.form)
    home.refresh(ROSTERS)
    response, reply = device.submit()
    assert box(response.answers) and response.card_answers is None
    assert home.states(FOUR) == [(PANTRY, "new")]
    assert reply["recap"]["notes"] == []


def test_a_member_the_family_added(response_service):
    """The Family answers Yes for a New Member. Once a refresh links them to Member 8,
    the box is checked for Member 8."""
    harness = setup(response_service)
    key = added(harness, cannot_serve=True)
    entered(harness, key)
    created(harness, 8)
    assert AddedMemberLink.objects.get().member_key == "8"
    with web_login():
        form = revisit(harness)
    assert form["proposed_members"] == []
    assert box(form, "8") and not box(form, "3")


def test_a_new_member_staff_ignored_for_a_while(response_service):
    """The Family answers Yes for a New Member, whom Staff ignore during its next
    response. Once Staff undo that, the form shows the person, and the box checked."""
    home = Home(response_service)
    key = str(uuid4())

    def unable(answers):
        """Add the person, who joins nothing."""
        added_member(key)(answers)
        answers["service"] = {
            "members": {},
            "proposed_members": {key: {"cannot_serve": True}},
        }

    home.submit(unable)
    home.decide_person(key, "ignore")
    assert key not in submit(home).answers["service"]["proposed_members"]
    home.decide_person(key, "back_to_review")
    form = home.open()
    assert form["service"]["proposed_members"] == {key: {"cannot_serve": True}}
    assert submit(home).answers["service"]["proposed_members"][key]["cannot_serve"]


def test_the_earlier_responses_are_read_once(family):
    """However many Members the latest response leaves out, and not at all when it
    leaves out none."""
    home = family(members=(FOUR, "5", "6"))

    def reads():
        """The form's reads of earlier answers and of the links."""
        with web_login(), CaptureQueriesContext(connection) as queries:
            revisit(home.harness)
        texts = [query["sql"] for query in queries]
        return [
            sum(name in text for text in texts)
            for name in ("'not_asked'", "stewardship_added_member_link")
        ]

    assert reads() == [0, 0]
    home.refresh(missing=(FOUR, "5", "6"))
    submit(home)
    home.refresh(ROSTERS)
    assert reads() == [1, 1]
