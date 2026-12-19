"""What the household's card answer may be, and when it carries over (#3376).

Pure. ``database/test_card_answers_postgresql.py`` has the Members' answers and
the round trip through the form and the database.
"""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.responses.answers import InvalidAnswers
from parishkit.stewardship.responses.card_answers import (
    earlier_card_answers,
    ministry_people,
    validate_card_answers,
    with_unseen,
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
        # Staff's country, which the form now shows (#3270), is not the Family's.
        ({"home_address": address(country="CA")}, False),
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


TORONTO = address(city="Toronto", region="Ontario", postal_code="M5V 2T6", country="CA")


@pytest.mark.parametrize(
    ("drawn", "same"),
    [
        # ``drawn`` is what the form shows: ParishSoft gives no country, but
        # the form shows the one the Family gave while the address matches.
        (TORONTO, True),
        # Before the Family has given one, the form asks for it.
        (TORONTO | {"country": ""}, False),
        (TORONTO | {"postal_code": "M5V 3L9"}, False),
    ],
)
def test_all_correct_stands_for_a_family_abroad(drawn, same):
    """The Family's own country keeps its All correct (#3270)."""
    submitted = {"home_address": TORONTO, "email_opt_out": False}
    cards = NONE | {"household": "ok"}
    assert later(cards, submitted, home_address=drawn) == ("ok" if same else None)


def test_a_household_without_an_address_is_the_same():
    """Both hold none."""
    assert later(NONE | {"household": "ok"}, HOME | {"home_address": None}) == "ok"


# --- Members the Family never saw (#3483) --------------------------------------


MOVED = {"moved_household": True, "confirmed": True}
DIED = {"deceased_status": True, "death_date": "", "confirmed": True}
# A response that has ParishSoft's values of both Members its page did not show.
STORED = {"members": {"3": {}, "4": {}, "12": {}}}


def answered(*members, cards=None, asked=(), added=(), reports=None):
    """An earlier response that names ``members``, with the Ministry answers of the
    ``asked`` ones and of the New Members ``added``, and has only the ``reports`` of
    the Members it says moved or died."""
    people = {"members": asked, "proposed_members": added}
    return SimpleNamespace(
        answers={
            "members": dict.fromkeys(members, {}) | (reports or {}),
            "ministries": {group: dict.fromkeys(of, {}) for group, of in people.items()}
            if asked or added
            else {},
        },
        card_answers=cards,
    )


@pytest.mark.parametrize(
    ("prior", "unseen"),
    [
        (None, ["4", "12"]),
        (answered("3"), ["4", "12"]),
        # Another device's page showed Member 4: the values stored are its answer.
        (answered("3", "4"), ["12"]),
        # That response had Member 4 without showing them either.
        (answered("3", "4", cards={"unseen": ["4"]}), ["4", "12"]),
        (answered("4", "12", cards=NONE), None),
        # It only reported Member 4 moved, or deceased, and Staff ignored that.
        (answered("3", "12", reports={"4": MOVED}), ["4"]),
        (answered("3", "12", reports={"4": DIED}), ["4"]),
    ],
)
def test_the_members_nobody_was_shown_are_named(prior, unseen):
    """Beside the card answers, which stay; with nobody to name, no key."""
    cards = {"members": {"3": "ok"}, "ministries": {}}
    expected = cards | ({"unseen": unseen} if unseen else {})
    unasked = frozenset({"12", "4"})
    assert with_unseen(cards, STORED, unasked, set(), prior) == expected
    assert cards == {"members": {"3": "ok"}, "ministries": {}}


@pytest.mark.parametrize("prior", [answered("3", reports={"4": MOVED}), answered("3")])
def test_a_report_that_stands_is_the_familys_own(prior):
    """It is what is stored for a Member the page did not show, whether the earlier
    response has it or an older one does: not ParishSoft's values."""
    stored = {"members": {"3": {}, "4": MOVED}}
    assert with_unseen(NONE, stored, frozenset({"4"}), set(), prior) == NONE


def test_a_form_that_sent_no_card_answers_can_name_them_too():
    """Null stays null unless there is somebody to name."""
    four = frozenset({"4"})
    assert with_unseen(None, STORED, frozenset(), set(), None) is None
    assert with_unseen(None, STORED, four, set(), None) == {"unseen": ["4"]}
    assert with_unseen(None, STORED, frozenset(), four, None) == {"not_asked": ["4"]}


ZED = "01890000-0000-7000-8000-000000000001"


@pytest.mark.parametrize(
    ("prior", "named"),
    [
        (None, ["4", "12", ZED]),
        # It left them out, or had them only as moved or deceased.
        (answered("3", "4", "12", asked=["3"]), ["4", "12", ZED]),
        # It answers for them, perhaps from another device: that answer is stored.
        (answered("3", "4", "12", asked=["3", "4"], added=[ZED]), ["12"]),
        (answered("4", "12", asked=["4", "12"], added=[ZED]), None),
        # Nobody was asked for that one's either: several such responses in a row.
        (
            answered("4", "12", asked=["4", "12"], cards={"not_asked": ["4"]}),
            ["4", ZED],
        ),
        # Its form had no Ministry part.
        (answered("4", "12"), ["4", "12", ZED]),
    ],
)
def test_those_nobody_was_asked_about_are_named(prior, named):
    """#3490: a Ministry answer that nobody gave, also for a Member whom the page
    had as moved or deceased, and for a New Member."""
    expected = NONE | ({"not_asked": named} if named else {})
    people = {ZED, "12", "4"}
    assert with_unseen(NONE, STORED, frozenset(), people, prior) == expected


def test_whose_ministries_an_answer_answers():
    """Members and New Members; nobody on a form without Ministries."""
    assert ministry_people(answered(asked=["3"], added=[ZED]).answers) == {"3", ZED}
    assert ministry_people(answered("3").answers) == set()


@pytest.mark.parametrize("key", ["unseen", "not_asked"])
def test_a_browser_cannot_name_them(key):
    """Only the server knows what it showed."""
    for value in ([], ["3"]):
        with pytest.raises(InvalidAnswers):
            validate_card_answers(NONE | {key: value}, ANSWERS)


@pytest.mark.parametrize("cards", [{}, NONE | {"household": "ok"}])
def test_the_next_form_takes_no_notice_of_them(cards):
    """It starts with the same answers as without the key."""
    named = {"unseen": ["4"], "not_asked": ["4"]}
    assert later(cards | named) == later(cards)
