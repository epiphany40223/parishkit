"""A New Member whom Staff entered is on the way until a refresh lists them (#3738).

The form names the person from the mark on, since it shows neither their page nor
the Member, and it stops when a refresh lists them or two full refreshes did not
(parishioner portal spec, "Proposed Members"). Every step is a real one
(``household_reports``); the arithmetic is in ``test_on_the_way.py``.
"""

import pytest

from parishkit.stewardship.responses.on_the_way import WORDS

from .census_decisions import mark
from .household_reports import (
    ADDED,
    NEW,
    Household,
    add_person,
    remove_person,
)

pytestmark = pytest.mark.django_db(transaction=True)

SAID = WORDS.format("Added Example")  # As the Family typed it (``add_person``).
WRONG = 8  # A mistyped ParishSoft Member DUID: nobody's.


def seen(home):
    """Where a returning Family finds the people it added: their pages' first
    names, the lines of who is on the way, and whether the form lists the Member."""
    form = home.open()
    pages = [
        field["value"]
        for person in form["proposed_members"]
        for field in person["fields"]
        if field["name"] == "first_name"
    ]
    listed = str(ADDED) in {person["id"] for person in form["members"]}
    return pages, form["on_the_way"], listed


PAGE, AWAITED = (["Added"], [], False), ([], [SAID], False)
MEMBER, NOWHERE = ([], [], True), ([], [], False)


@pytest.mark.parametrize("member", [ADDED, None], ids=["DUID", "no DUID"])
@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_a_person_is_in_one_place_in_every_state(response_service, live, member):
    """Their page, then the notice, then the Member, whose name and birth date
    ParishSoft has otherwise. A Submit meanwhile changes nothing, and somebody the
    parish ended later is not on the way again."""
    home = Household(response_service).begin(live=live)
    assert seen(home) == NOWHERE
    home.answer(add_person)
    assert seen(home) == PAGE
    home.decide(NEW, "accept")
    assert seen(home) == PAGE
    home.enter(NEW, member=member)
    assert seen(home) == AWAITED
    response = home.answer()
    assert response.answers["proposed_members"] == {}
    assert len(home.changes(NEW)) == 1
    assert seen(home) == AWAITED
    home.refresh(listed=True)
    assert seen(home) == MEMBER
    home.refresh(listed=False)
    assert seen(home) == NOWHERE


@pytest.mark.parametrize("member", [WRONG, None], ids=["wrong DUID", "no DUID"])
def test_an_entry_that_no_refresh_brings_ends_after_two(response_service, member):
    """As many full refreshes as Not seen in ParishSoft takes. A corrected DUID is a
    new mark, so the person is on the way again."""
    home = Household(response_service).begin()
    home.answer(add_person)
    home.enter(NEW, member=member)
    home.refresh()
    assert seen(home) == AWAITED
    home.refresh()
    assert seen(home) == NOWHERE
    home.enter(NEW, member=ADDED)
    assert seen(home) == AWAITED
    home.refresh(listed=True)
    assert seen(home) == MEMBER


def test_only_an_entry_in_force_is_on_the_way(response_service):
    """Not an ignored person, one whose mark Staff undid, or one the Family took
    off on a form drawn before the mark."""
    home = Household(response_service).begin()
    home.answer(add_person)
    home.decide(NEW, "ignore")
    assert seen(home) == NOWHERE
    home.decide(NEW, "back_to_review")
    home.enter(NEW, member=ADDED)
    assert seen(home) == AWAITED
    home.decide(NEW, "back_to_review", note="Not typed yet")
    assert seen(home) == PAGE
    # Drawn last: ``seen`` signs in again, and a form ends with its session.
    form = home.open()
    home.enter(NEW, member=ADDED)
    home.send(form, remove_person)
    assert seen(home) == NOWHERE


def test_two_people_are_named_in_the_order_added(response_service):
    """One new Member doesn't say which of the two has come, so both stay."""

    def add_two(form, answers):
        """Ann, then Ben, by their local ids."""
        add_person(form, answers)
        add_person(form, answers)
        people = answers["proposed_members"]
        for key, name in zip(sorted(people), ("Ann", "Ben"), strict=True):
            people[key]["first_name"] = name

    home = Household(response_service).begin()
    home.answer(add_two)
    mark(home.harness, home.staff, home.changes(NEW))
    both = [WORDS.format(name) for name in ("Ann Example", "Ben Example")]
    assert seen(home) == ([], both, False)
    home.refresh(listed=True)
    assert seen(home) == ([], both, True)
    home.refresh()
    assert seen(home) == MEMBER
