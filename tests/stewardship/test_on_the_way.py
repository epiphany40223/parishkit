"""Whom the page for adding people says is on the way (#3738), without a database.

``still_awaited`` decides it from who was entered and whom the form lists. The
stored states behind it are in ``database/test_on_the_way_postgresql.py``.
"""

import pytest

from parishkit.stewardship.responses.on_the_way import WORDS, Entered, still_awaited

HOME = frozenset({"3", "5"})


def person(name, **values):
    """A New Member of a Family whose Members were 3 and 5 when it added them."""
    return Entered(name, **{"household": HOME} | values)


@pytest.mark.parametrize(
    "people,arrived,expected",
    [
        ([], {"8"}, []),
        # A known Member DUID: only that Member is the person.
        ([person("Ann", member="8")], set(), ["Ann"]),
        ([person("Ann", member="8")], {"9"}, ["Ann"]),
        ([person("Ann", member="8")], {"8"}, []),
        # No DUID: a Member who is new to the household is the person.
        ([person("Ann")], set(), ["Ann"]),
        ([person("Ann")], {"8"}, []),
        # Two, in the order added; one arrival doesn't say which.
        ([person("Ann"), person("Ben")], set(), ["Ann", "Ben"]),
        ([person("Ann"), person("Ben")], {"8"}, ["Ann", "Ben"]),
        ([person("Ann"), person("Ben")], {"8", "9"}, []),
        # A Member who is somebody else's is nobody's arrival.
        ([person("Ann", member="8"), person("Ben")], {"8"}, ["Ben"]),
        ([person("Ann", member="8"), person("Ben")], {"9"}, ["Ann"]),
        # The household had 8 already when it added Ben.
        ([person("Ben", household=HOME | {"8"})], {"8"}, ["Ben"]),
        # Ann was listed (8) when the Family added Dee, so Dee is counted apart.
        ([person("Ann"), person("Dee", household=HOME | {"8"})], {"8"}, ["Dee"]),
        ([person("Ann"), person("Dee", household=HOME | {"8"})], {"8", "9"}, []),
        # Two full refreshes have ended without the person.
        ([person("Ann", overdue=True)], set(), []),
        ([person("Ann", member="8", overdue=True), person("Ben")], set(), ["Ben"]),
    ],
)
def test_a_person_is_named_until_the_form_lists_them(people, arrived, expected):
    """Nobody is both named and listed, and nobody is named for ever."""
    assert still_awaited(people, HOME | arrived) == expected


def test_a_household_that_lost_a_member_still_names_the_person():
    """Fewer Members than before is not an arrival."""
    assert still_awaited([person("Ann")], frozenset({"3"})) == ["Ann"]


def test_the_words():
    """As the parishioner portal spec gives them; a name is never a pattern."""
    assert WORDS.format("{0} Example") == (
        "The parish has added {0} Example to its records. This form will list them "
        "soon; you don't need to add them again."
    )
