"""Pure rules of reports taken back after they were entered (#3292)."""

from types import SimpleNamespace

import pytest

from parishkit.stewardship.responses.comparison import ValueKind
from parishkit.stewardship.responses.inputs import FieldInput
from parishkit.stewardship.responses.merge import KnownValue
from parishkit.stewardship.responses.presentation import _terminal_presentation
from parishkit.stewardship.responses.reviewed import ABSENT, census_draw, left_as_shown
from parishkit.stewardship.responses.taken_back import takes_report_back

DAY = "2026-08-01"


def change(field, value=None, kind="member", **values):
    """A change of ``field`` that says ``value``, unreviewed and unedited."""
    return SimpleNamespace(
        **{
            "entity_kind": kind,
            "field": field,
            "submitted_value": value,
            "admin_value_set": False,
            "admin_value": None,
            "decision": "unreviewed",
            "execution": "pending",
        }
        | values
    )


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (change("moved_household", False), True),
        (change("moved_household", True), False),
        (change("deceased_status", False), True),
        (change("death_date"), True),
        (change("death_date", DAY), False),
        # A reviewer typed a date over the removal: an ordinary change again.
        (change("death_date", admin_value_set=True, admin_value=DAY), False),
        (change("death_date", DAY, admin_value_set=True), True),
        (change("new_member", None, "proposed_member"), True),
        (change("new_member", {"first_name": "Anne"}, "proposed_member"), False),
        # Other fields are answered, so a blank or a No is an answer.
        (change("birth_date"), False),
        (change("email_opt_out", False, "family"), False),
    ],
)
def test_which_changes_take_a_report_back(row, expected):
    """Only a report's own No, or nothing."""
    assert takes_report_back(row) is expected


def death_date(value):
    """The form's death date field with ParishSoft's ``value``."""
    return FieldInput(
        "member", 5, "death_date", ValueKind.DATE, KnownValue(True, value)
    )


ENTRY = {"shown": "baseline", "entity": "member", "key": "5", "field": "death_date"}


def test_a_removed_date_is_drawn_blank_until_staff_ignore_it():
    """Also once ParishSoft has the entered date: the Family took it back."""
    field = death_date(DAY)
    assert census_draw(field, ENTRY, change("death_date"), None).value.value is None
    ignored = change("death_date", decision="ignored")
    assert census_draw(field, ENTRY, ignored, None).value.value == DAY
    other = change("death_date", "2026-08-03", decision="ignored")
    assert census_draw(field, ENTRY, other, None).value.value == DAY


def test_a_date_given_again_is_a_new_answer():
    """The form drew it blank, so ParishSoft's own date is not left as shown."""
    source = KnownValue(True, DAY)
    removed = change("death_date")
    assert left_as_shown(ENTRY, removed, None, source, ABSENT)
    assert not left_as_shown(ENTRY, removed, None, source, DAY)
    ignored = change("death_date", "2026-08-03", decision="ignored")
    assert left_as_shown(ENTRY, ignored, None, source, DAY)
    kept = change("death_date", decision="ignored")
    assert left_as_shown(ENTRY, kept, None, source, DAY)


@pytest.mark.parametrize(
    ("answered", "shown"),
    [
        ({"deceased_status": True, "death_date": None}, "deceased_status"),
        ({"moved_household": True}, "moved_household"),
        (None, "moved_household"),
    ],
)
def test_the_form_shows_the_report_the_family_gave_last(answered, shown):
    """An entered move and a later death are both in force until a refresh."""
    yes = SimpleNamespace(value=KnownValue(True, True))
    none = SimpleNamespace(value=KnownValue(True, None))
    indexed = {
        (5, "moved_household"): yes,
        (5, "deceased_status"): yes,
        (5, "death_date"): none,
    }
    found = _terminal_presentation(5, indexed, {}, frozenset(), answered)
    assert found[shown] is True and len(found) == (3 if "death_date" in found else 2)
