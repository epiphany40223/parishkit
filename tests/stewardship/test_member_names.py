"""Two Members with one name are told apart on the Family form (#4180)."""

import pytest

from parishkit.stewardship.responses.inputs import census_inputs
from parishkit.stewardship.responses.member_names import (
    birth_year,
    shown_name,
    suffix_words,
    told_apart,
)
from parishkit.stewardship.responses.ministry import MinistryInputs, MinistryOption

from .test_response_inputs import inputs as inputs  # noqa: F401


def shown(*people):
    """What the form calls each of ``(first, last, suffix, year)``."""
    people = dict(enumerate(people))
    apart = told_apart(people)
    return [shown_name(person, apart.get(key, ())) for key, person in people.items()]


SAM = ("Sam", "Example")


# Members of one household and what the form calls them. The page writes the
# same names from the same cases (browser/test_family_ministry.py).
CASES = [
    # Nobody shares a name: nothing is added, whatever is known.
    (
        [(*SAM, "Jr.", "1980"), ("Ann", "Example", "", "1950")],
        ["Sam Example", "Ann Example"],
    ),
    # One suffix is enough; the year is left out.
    (
        [(*SAM, "", "1950"), (*SAM, "Jr.", "1980")],
        ["Sam Example", "Sam Example Jr."],
    ),
    (
        [(*SAM, "", "1950"), (*SAM, "", "1980")],
        ["Sam Example (born 1950)", "Sam Example (born 1980)"],
    ),
    # The same suffix, however typed, tells nobody apart.
    (
        [(*SAM, "Jr.", "1950"), (*SAM, "JR", "1980")],
        ["Sam Example Jr. (born 1950)", "Sam Example JR (born 1980)"],
    ),
    # Neither helps: the name stays as it is.
    ([(*SAM, "", "1980"), (*SAM, "", "1980")], ["Sam Example"] * 2),
    ([(*SAM, "Jr.", ""), (*SAM, "Jr.", "")], ["Sam Example"] * 2),
    # Case, spaces and composition are no difference a reader sees.
    (
        [("Jose\u0301", "Example ", "", "1950"), ("JOS\u00c9", "example", "", "")],
        ["Jose\u0301 Example (born 1950)", "JOS\u00c9 example"],
    ),
    # Members without any name are not namesakes.
    ([("", "", "", "1950"), ("", "", "", "1980")], ["", ""]),
    # Of three, the suffix leaves two alike, so the year is added.
    (
        [(*SAM, "", "1950"), (*SAM, "", "1980"), (*SAM, "III", "2010")],
        [
            "Sam Example (born 1950)",
            "Sam Example (born 1980)",
            "Sam Example III (born 2010)",
        ],
    ),
    # Twins and their grandfather: two of the three stay alike.
    (
        [(*SAM, "", "1950"), (*SAM, "", "2010"), (*SAM, "", "2010")],
        ["Sam Example (born 1950)", *["Sam Example (born 2010)"] * 2],
    ),
]


@pytest.mark.parametrize(("people", "names"), CASES)
def test_only_namesakes_get_an_addition_and_only_one_that_helps(people, names):
    """The suffix first, then the birth year, and nothing that helps nobody."""
    assert shown(*people) == names


def test_unreadable_values_count_as_missing():
    """They can't keep a form without the census from opening."""
    assert [birth_year(value) for value in ("1980-02-03", "not a date", None, 7)] == [
        "1980",
        "",
        "",
        "",
    ]
    assert [suffix_words(value) for value in (" Jr.\n", "x" * 101, None, 7)] == [
        "Jr.",
        "",
        "",
        "",
    ]


def namesakes(inputs, **son):
    """A Family of three on a form without the census; two are "A Family"."""
    father = inputs["members"][0]
    inputs["members"] = [
        father | {"birthdate": "1950-02-03"},
        father | {"memberDUID": 11, "suffix": "Jr.", "birthdate": "1980-02-03"} | son,
        father | {"memberDUID": 12, "firstName": "Ann", "birthdate": "1951-04-05"},
    ]
    inputs["configuration"].update(modules=["ministry"], ministry_duids=[4])
    inputs["ministries"] = MinistryInputs(
        (MinistryOption(4, "Choir"),), ((10, (4,)), (11, ()), (12, ()))
    )
    return census_inputs(**inputs)


def test_a_form_without_the_census_takes_only_the_namesakes_years(inputs):  # noqa: F811
    """Nobody else's suffix or birth year is read, and never a whole date."""
    built = namesakes(inputs)
    assert built.alike == ((10, "", "1950"), (11, "Jr.", "1980"))
    assert {
        field.field for field in built.fields if field.entity == "member_context"
    } == {"relationship", "first_name", "last_name"}


def test_what_tells_namesakes_apart_never_makes_an_open_form_stale(inputs):  # noqa: F811
    """A form open across the upgrade holds a digest that knew nothing of it."""
    before = namesakes(inputs)
    after = namesakes(inputs, suffix="III", birthdate="not a date")
    assert after.alike == ((10, "", "1950"), (11, "III", ""))
    assert after.projection_digest == before.projection_digest
    inputs["configuration"]["modules"] = ["census"]
    del inputs["ministries"]
    assert census_inputs(**inputs | {"members": inputs["members"][:1]}).alike == ()
