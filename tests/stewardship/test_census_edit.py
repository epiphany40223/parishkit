"""An Administrator's edited census value, without a database (#528, ADM-09.04).

The service and the SQL guard are tested in
``database/test_census_edit_postgresql.py``; these tests cover the value
rules, the row's Edit value control and the page's form parsing.
"""

from datetime import date

import pytest

from parishkit.stewardship.responses.census_review import (
    InvalidEdit,
    edit_limit,
    edited_value,
)

from .census_factory import address

TODAY = date(2054, 10, 6)


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("first_name", "  Pat ", "Pat"),
        ("birth_date", "2000-02-29", "2000-02-29"),
        ("email", "B@Example.org; a@example.org", "a@example.org, b@example.org"),
        (
            "mobile_phone",
            "(317) 555-0199",
            {"normalized": "+13175550199", "display": "(317) 555-0199"},
        ),
    ],
)
def test_an_edit_is_read_as_the_family_form_reads_its_answer(field, raw, expected):
    """Stored in the shape of the Family's own answer for that field."""
    assert edited_value(field, raw, today=TODAY) == expected


@pytest.mark.parametrize(
    ("field", "raw", "message"),
    [
        ("first_name", "", "Enter the value to use"),
        ("email", "not-an-address", "separated by commas or semicolons"),
        ("middle_name", "  ", "Enter the value to use"),
        ("first_name", "x" * 31, "at most 30 characters"),
        ("email", f"{'a' * 70}@example.org; {'b' * 70}@example.org", "at most 150"),
        ("birth_date", "2054-10-07", "no later than today"),
        ("birth_date", "0085-01-02", "four digits of the year"),
        ("birth_date", "1899-12-31", "four digits of the year"),
        ("home_phone", "12", "complete phone number"),
    ],
)
def test_a_value_publication_would_refuse_is_refused(field, raw, message):
    """Each refusal says why, in static words that never echo the value."""
    with pytest.raises(InvalidEdit, match=message) as refused:
        edited_value(field, raw, today=TODAY)
    assert raw.strip() == "" or raw not in str(refused.value)


@pytest.mark.parametrize(
    ("field", "handling"), [("birth_date", "api"), ("death_date", "manual")]
)
def test_only_a_changed_date_must_be_from_1900_on(field, handling):
    """#4010: the date the dialog started with stands; another early one, typed
    with two digits of the year, does not, in an Edit or a new Add."""

    def edit(raw, drawn):
        """The date as the dialog's Save reads it."""
        return edited_value(field, raw, today=TODAY, handling=handling, drawn=drawn)

    assert edit("1900-01-01", None) == "1900-01-01"
    assert edit("0085-01-02", "0085-01-02") == "0085-01-02"
    for drawn in (None, "1985-01-02", "0085-01-02"):
        with pytest.raises(InvalidEdit, match="four digits of the year"):
            edit("0086-01-02", drawn)


@pytest.mark.parametrize(
    "field",
    ["prefix", "suffix", "gender", "marital_status", "home_address", "death_date"],
)
def test_a_by_hand_field_takes_no_edit(field):
    """Only Automatic Member fields may be edited; a death date is By hand
    since the live API test (#1596), and gender since the gender test
    (#1603)."""
    with pytest.raises(ValueError) as refused:
        edited_value(field, "Value", today=TODAY)
    assert not isinstance(refused.value, InvalidEdit)


def test_the_limit_is_parishsofts_where_it_is_shorter():
    """The PUT schema's limit, unless the census field's own is shorter."""
    assert edit_limit("first_name") == 30
    assert edit_limit("email") == 150
    assert edit_limit("home_phone") == 25
    assert edit_limit("gender") is None and edit_limit("birth_date") is None
    assert edit_limit("prefix") is None


def test_an_edited_address_past_the_guards_size_is_refused():
    """Each part within its own limit, the whole edit past the review
    guard's 1,024 bytes (two bytes a character), is refused before SQL;
    the same script within the limit is kept (#1719)."""
    from parishkit.stewardship.responses.census_review import (
        LONG_ADDRESS,
        edited_address,
    )

    parts = {"line1": "1" + "é" * 199, "city": "é" * 100, "country": "GB"}
    assert edited_address(address(**parts))["city"] == "é" * 100
    longer = address(**parts, line2="é" * 200, region="é" * 100)
    with pytest.raises(InvalidEdit, match=LONG_ADDRESS):
        edited_address(longer)


HAND = {"today": TODAY, "handling": "manual"}
HOME = HAND | {"entity": "family"}
NO_BREAK = "\N{NO-BREAK SPACE}"


@pytest.mark.parametrize("run", ["  ", NO_BREAK, f" {NO_BREAK} "], ids=ascii)
def test_what_staff_type_has_single_spaces(run):
    """In plain text and a home address, over a value or in a blank dialog (#3717)."""
    typed = f"Mary{run}Ann"
    for drawn in (None, "Mary", "Mary Ann", "Mary   Ann"):
        assert edited_value("first_name", typed, today=TODAY, drawn=drawn) == "Mary Ann"
        assert edited_value("suffix", typed, drawn=drawn, **HAND) == "Mary Ann"
    home = address(line1=f"2{run}Elm St", city=f"New{run}Town")
    tidy = address(line1="2 Elm St", city="New Town")
    assert edited_value("home_address", home, **HOME) == tidy
    # One value: an edited part tidies the others with it.
    drawn = home | {"city": "Old Town"}
    assert edited_value("home_address", home, drawn=drawn, **HOME) == tidy


def test_what_the_edit_dialog_drew_stays():
    """Two spaces that staff did not type are not a change of theirs."""
    typed = {"today": TODAY, "drawn": "Mary  Ann"}
    assert edited_value("first_name", " Mary  Ann ", **typed) == "Mary  Ann"
    assert edited_value("first_name", "mary  Ann", **typed) == "mary Ann"
    home = address(line1="2  Elm St")
    assert edited_value("home_address", home, drawn=home, **HOME) == home


def test_a_curly_apostrophe_that_staff_type():
    """Straight (#4391), unless the dialog drew it, or ParishSoft has one there."""
    typed, plain = "O\N{RIGHT SINGLE QUOTATION MARK}Brien", "O'Brien"

    def name(**known):
        """The last name as Save reads it."""
        return edited_value("last_name", typed, today=TODAY, **known)

    for known in ({}, {"drawn": "Brien"}, {"drawn": plain}, {"held": (plain, None)}):
        assert name(**known) == plain
    assert name(drawn=typed) == typed
    assert name(drawn=plain, held=(None, typed)) == typed
    home = address(line1=f"2 {typed} St", city=typed)
    held = (None, address(line1=f"1 {typed} St", city="Elm"))
    assert edited_value("home_address", home, held=held, **HOME) == home | {
        "city": plain
    }


def test_other_values_keep_their_own_rules():
    """A phone's display and a mailing address, which no form asks for."""
    phone = edited_value("work_phone", "(317)  555-0199", today=TODAY)
    assert phone["display"] == "(317)  555-0199"
    mailing = address(line1="2  Elm St")
    assert edited_value("mailing_address", mailing, **HOME) == mailing


def test_the_length_is_the_tidied_values():
    """ParishSoft takes 30 characters of a first name."""
    assert len(edited_value("first_name", f"{'x' * 15}  {'y' * 14}", today=TODAY)) == 30
