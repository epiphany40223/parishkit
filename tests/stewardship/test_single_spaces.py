"""One space for each run that a Family types (#3717), and a straight apostrophe for
a curly one (#4391), without a database."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from parishkit.stewardship.responses import reviewed
from parishkit.stewardship.responses.census import clean_text
from parishkit.stewardship.responses.comparison import ValueKind
from parishkit.stewardship.responses.effective import EffectiveField
from parishkit.stewardship.responses.inputs import FieldInput
from parishkit.stewardship.responses.member_census import MEMBER_FIELDS
from parishkit.stewardship.responses.merge import (
    EffectiveValue,
    KnownValue,
    MergeState,
)

from .census_factory import address, member

NO_BREAK = "\N{NO-BREAK SPACE}"
RUNS = ("  ", "   ", NO_BREAK, f" {NO_BREAK}", "\N{EM SPACE}", "\N{IDEOGRAPHIC SPACE}")
CURLY = "\N{RIGHT SINGLE QUOTATION MARK}"


def validated(**held):
    """A Submit's check, where ParishSoft has ``held`` for Member 3, or as the home
    address, and nothing it can give for a nickname."""
    fields = [FieldInput("member", 3, "nickname", ValueKind.TEXT, KnownValue(False))]
    for name, value in held.items():
        home = name == "home_address"
        fields.append(
            FieldInput(
                "family" if home else "member",
                3,
                name,
                ValueKind.ADDRESS if home else ValueKind.TEXT,
                KnownValue(True, value),
            )
        )
    return SimpleNamespace(
        baseline=SimpleNamespace(shown_items=[]), current=SimpleNamespace(fields=fields)
    )


VALIDATED = validated()


def answers(home=None, people=None, new=None):
    """Validated census answers, with text that no rule here touches."""
    return {
        "family": {"home_address": home, "email_opt_out": None},
        "members": people or {},
        "proposed_members": new or {},
        "additional_information": "Two  spaces\n\n  and lines",
    }


@pytest.fixture
def drawn(monkeypatch):
    """What the form drew: fields by (entity, identity, name), and New Members."""
    fields, new = {}, {}

    def census_fields(inputs, entries):
        return [
            EffectiveField(
                *key,
                EffectiveValue(
                    KnownValue(True, value), MergeState.CURRENT, False, False
                ),
            )
            for key, value in fields.items()
        ]

    monkeypatch.setattr(reviewed, "census_fields", census_fields)
    monkeypatch.setattr(
        reviewed,
        "proposed_draw",
        lambda entries: [
            (key, SimpleNamespace(submitted_value=value)) for key, value in new.items()
        ],
    )
    return SimpleNamespace(fields=fields, new=new)


@pytest.mark.parametrize("run", RUNS, ids=ascii)
def test_what_the_family_types_has_single_spaces(drawn, run):
    """In a Member, a New Member and the home address, and nowhere else. The
    result is one that the Submit's own cleaning leaves alone."""
    typed = f"Mary{run}Ann"
    sent = answers(
        address(line1=f"2{run}Elm St", city=f"New{run}Haven"),
        {"3": member(first_name=typed), "4": {"moved_household": True}},
        {"new": member(last_name=typed)},
    )
    before = deepcopy(sent)
    result = reviewed.typed_single_spaced(sent, VALIDATED)
    assert sent == before
    assert result == answers(
        address(line1="2 Elm St", city="New Haven"),
        {"3": member(first_name="Mary Ann"), "4": {"moved_household": True}},
        {"new": member(last_name="Mary Ann")},
    )
    assert clean_text("Mary Ann", 100) == "Mary Ann"


def test_only_plain_text_is_tidied(drawn):
    """A phone, an email address, a date and a choice have their own rules."""
    assert {
        "prefix",
        "first_name",
        "middle_name",
        "last_name",
        "suffix",
        "nickname",
        "maiden_name",
        "language",
    } == reviewed.TEXT_FIELDS
    other = {
        field.name: "a  b"
        for field in MEMBER_FIELDS
        if field.name not in reviewed.TEXT_FIELDS
    }
    sent = answers(people={"3": member(**other)})
    assert reviewed.typed_single_spaced(sent, VALIDATED) == sent


@pytest.mark.parametrize("run", RUNS, ids=ascii)
def test_what_the_form_drew_stays_beside_a_typed_field(drawn, run):
    """Whoever put the spaces there. Only the typed field is tidied."""
    held, home = f"Mary{run}Ann", address(line1=f"2{run}Elm St")
    new = member(first_name=held)
    drawn.fields.update(
        {
            ("family", 1, "home_address"): home,
            ("member", 3, "first_name"): f" {held} ",
            ("member", 3, "nickname"): "Old",
            ("member", 4, "first_name"): held,
        }
    )
    drawn.new["new"] = new
    sent = answers(
        home,
        {"3": member(first_name=held, nickname="M  A"), "4": {"moved_household": True}},
        {"new": new},
    )
    result = reviewed.typed_single_spaced(sent, VALIDATED)
    assert result == sent | {
        "members": sent["members"] | {"3": member(first_name=held, nickname="M A")}
    }


def test_an_edited_address_or_new_member_is_tidied_whole(drawn):
    """Each is one answer, and the edit makes a change of it anyway."""
    drawn.fields["family", 1, "home_address"] = address(line1="2  Elm St")
    drawn.new["new"] = member(first_name="Mary  Ann")
    result = reviewed.typed_single_spaced(
        answers(
            address(line1="2  Elm St", city="Springfield"),
            new={"new": member(first_name="Mary  Ann", nickname="May")},
        ),
        VALIDATED,
    )
    assert result["family"]["home_address"] == address(
        line1="2 Elm St", city="Springfield"
    )
    assert result["proposed_members"]["new"] == member(
        first_name="Mary Ann", nickname="May"
    )


@pytest.mark.parametrize("sign", [CURLY, "\N{LEFT SINGLE QUOTATION MARK}"], ids=ascii)
def test_a_curly_apostrophe_becomes_straight(drawn, sign):
    """In the same fields, also over the straight one that ParishSoft has. An email
    address and a message keep theirs."""
    typed = f"O{sign}Brien"
    sent = answers(
        address(line1=f"2 St. Mary{sign}s Lane", city=typed),
        {"3": member(last_name=typed, nickname=typed, email=f"{typed}@example.org")},
        {"new": member(last_name=typed)},
    ) | {"additional_information": f"It{sign}s new"}
    result = reviewed.typed_single_spaced(sent, validated(last_name="O'Brien"))
    assert result == answers(
        address(line1="2 St. Mary's Lane", city="O'Brien"),
        {
            "3": member(
                last_name="O'Brien", nickname="O'Brien", email=f"{typed}@example.org"
            )
        },
        {"new": member(last_name="O'Brien")},
    ) | {"additional_information": f"It{sign}s new"}


def test_an_earlier_curly_apostrophe_left_as_drawn_stays(drawn):
    """Drawn from an answer given before, where ParishSoft has something else."""
    held, home = f"O{CURLY}Brien", address(line1=f"2 St. Mary{CURLY}s Lane")
    drawn.fields.update(
        {("member", 3, "last_name"): held, ("family", 3, "home_address"): home}
    )
    drawn.new["new"] = member(last_name=held)
    sent = answers(home, {"3": member(last_name=held)}, {"new": drawn.new["new"]})
    assert reviewed.typed_single_spaced(sent, validated(last_name="Brien")) == sent


def test_where_parishsoft_has_a_curly_apostrophe_the_typed_one_stays(monkeypatch):
    """For that field, and that part of the address, alone: Staff who add to what
    is there see no difference. Nothing is asked of the database for it."""
    monkeypatch.delattr(reviewed, "census_fields")
    street, held = f"2 St. Mary{CURLY}s Lane", f"O{CURLY}Brien"
    check = validated(home_address=address(line1=street), last_name=held)
    for name in (held, "O'Brien", f"{held}-Smith"):
        sent = answers(address(line1=street, city="Elm"), {"3": member(last_name=name)})
        assert reviewed.typed_single_spaced(sent, check) is sent


def test_another_field_or_part_beside_parishsofts_curly_apostrophe(drawn):
    """It becomes straight."""
    street, held = f"2 St. Mary{CURLY}s Lane", f"O{CURLY}Brien"
    check = validated(home_address=address(line1=street), last_name=held)
    sent = answers(
        address(line1=street, city=f"O{CURLY}Fallon"),
        {"3": member(last_name=held, first_name=f"D{CURLY}Arcy")},
    )
    assert reviewed.typed_single_spaced(sent, check) == answers(
        address(line1=street, city="O'Fallon"),
        {"3": member(last_name=held, first_name="D'Arcy")},
    )


def test_nothing_to_tidy_reads_nothing(monkeypatch):
    """The usual Submit makes no query, with blank and missing values too."""
    monkeypatch.delattr(reviewed, "census_fields")
    sent = answers(None, {"3": member(first_name=None), "4": {"confirmed": True}})
    assert reviewed.typed_single_spaced(sent, VALIDATED) is sent
