"""What the household's card answer may be, and when it carries over (#3376).

Pure. ``database/test_card_answers_postgresql.py`` has the Members' answers and
the round trip through the form and the database.
"""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.responses.answers import InvalidAnswers
from parishkit.stewardship.responses.card_answers import (
    earlier_card_answers,
    validate_card_answers,
)

from .census_factory import address

NONE = {"members": {}, "ministries": {}}
HOME = {"home_address": address(), "email_opt_out": False}
ANSWERS = {"family": HOME, "members": {}, "ministries": {}}


@pytest.mark.parametrize(
    "cards",
    [None, NONE, NONE | {"household": "ok"}, NONE | {"household": "edit"}],
)
def test_a_form_with_or_without_the_answer_is_accepted(cards):
    """One from before #3376 sends none. What is stored is what was sent."""
    assert validate_card_answers(cards, ANSWERS) == cards


@pytest.mark.parametrize("value", [None, "", "yes", True, 1, ["ok"], {"3": "ok"}])
def test_any_other_answer_is_refused(value):
    """Also one of another type."""
    with pytest.raises(InvalidAnswers):
        validate_card_answers(NONE | {"household": value}, ANSWERS)


def test_the_answer_needs_the_census_and_the_members_groups():
    """A form without the census has no such card, and no form sends it alone."""
    for cards, answers in (
        (NONE | {"household": "ok"}, ANSWERS | {"family": {}}),
        ({"household": "ok"}, ANSWERS),
    ):
        with pytest.raises(InvalidAnswers):
            validate_card_answers(cards, answers)


def later(cards, submitted=HOME, **drawn):
    """The household's answer at a visit that draws ``drawn`` over ``submitted``."""
    earlier = SimpleNamespace(answers={"family": submitted}, card_answers=cards)
    return earlier_card_answers(
        earlier,
        earlier,
        members=frozenset(),
        drawn={},
        household=submitted | drawn,
        ministries=None,
    ).get("household")


@pytest.mark.parametrize("cards", [None, NONE])
def test_an_old_response_has_no_answer(cards):
    """The question is then asked."""
    assert later(cards) is None


@pytest.mark.parametrize(
    ("drawn", "same"),
    [
        ({}, True),
        # ParishSoft writes it its own way and gives no country.
        ({"home_address": address(city="LOUISVILLE", country="")}, True),
        # It may add the ZIP+4; another ZIP code is another address.
        ({"home_address": address(postal_code="40223-1234")}, True),
        ({"home_address": address(postal_code="40202")}, False),
        ({"home_address": address(line1="9 Oak St")}, False),
        ({"home_address": None}, False),
        ({"email_opt_out": True}, False),
        # An answer nobody gave reads "Not provided", not "Send them".
        ({"email_opt_out": None}, False),
        # One that cannot be compared.
        ({"home_address": {}}, False),
    ],
)
def test_all_correct_stands_only_over_the_same_records(drawn, same):
    """Change details confirmed nothing, so it always carries over."""
    assert later(NONE | {"household": "ok"}, **drawn) == ("ok" if same else None)
    assert later(NONE | {"household": "edit"}, **drawn) == "edit"


def test_a_household_without_an_address_is_the_same():
    """Both hold none."""
    assert later(NONE | {"household": "ok"}, HOME | {"home_address": None}) == "ok"
