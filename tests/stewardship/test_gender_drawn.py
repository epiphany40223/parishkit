"""How the Family form marks a gender, without a database (#3717).

A change holds the word ("Female") and ParishSoft a code ("F").
"""

from itertools import product
from types import SimpleNamespace

import pytest

from parishkit.stewardship.pipeline import Shown
from parishkit.stewardship.responses.comparison import ValueKind
from parishkit.stewardship.responses.inputs import FieldInput
from parishkit.stewardship.responses.member_census import (
    GENDERS,
    MEMBER_FIELDS,
    browser_value,
    validate_member_value,
)
from parishkit.stewardship.responses.merge import KnownValue
from parishkit.stewardship.responses.reviewed import census_draw

(GENDER,) = (field for field in MEMBER_FIELDS if field.name == "gender")
OLD = KnownValue(True, "M")
# ParishSoft's readings: every form of a gender, and values that are none.
FORMS = {
    "Male": ("M", "m", " M ", "Male"),
    "Female": ("F", "f", " F ", "Female"),
    "Unspecified": ("U", "u", "Unspecified"),
    None: (None, "", "X", "Mujer"),
}
READINGS = [(value, word) for word, group in FORMS.items() for value in group]


def draw(shown, value, source, *, baseline=OLD, name="gender", kind=ValueKind.GENDER):
    """The field drawn from a change of ``value``, entered by hand."""
    row = SimpleNamespace(
        entity_kind="member",
        field=name,
        baseline_available=baseline.available,
        baseline_value=baseline.value,
        submitted_value=value,
        decision="approved",
        execution="resolved_external",
        value=value,
    )
    review = SimpleNamespace(admin_value=value)
    field = FieldInput("member", 3, name, kind, source)
    return census_draw(field, {"shown": shown}, row, review)


@pytest.mark.parametrize("shown", [Shown.FAMILY, Shown.REVIEWER])
@pytest.mark.parametrize(
    ("reading", "word"), READINGS, ids=[repr(value) for value, _ in READINGS]
)
def test_only_the_answers_own_gender_is_unmarked(shown, reading, word):
    """In any form of it. The page shows the answer whatever ParishSoft holds, so
    an untouched Submit sends the same with a mark and without."""
    drawn = draw(shown, "Female", KnownValue(True, reading))
    assert browser_value(GENDER, drawn.value) == "Female"
    assert drawn.changed == (word != "Female")
    # The old value still there is a change that waits, and another is a conflict.
    if shown == Shown.FAMILY and word != "Male":
        assert drawn.conflict == (word != "Female")
    if reading == "M":
        assert not drawn.conflict


@pytest.mark.parametrize(("answer", "code"), list(product(GENDERS, "MFU")))
def test_an_untouched_submit_stores_the_code_only_where_it_is_the_answer(answer, code):
    """What the drawn word is stored as: ParishSoft's code for the same gender (no
    change), else the word."""
    source = KnownValue(True, code)
    drawn = draw(Shown.FAMILY, answer, source, baseline=KnownValue(False))
    sent = browser_value(GENDER, drawn.value)
    stored = validate_member_value(GENDER, sent, source, today=None)
    assert sent == answer
    assert stored == (code if answer[0] == code else answer)
    assert drawn.conflict == (answer[0] != code)


@pytest.mark.parametrize("answer", ["Female", "X", "", None])
def test_an_unreadable_gender_is_drawn_as_the_answer(answer):
    """With no ParishSoft value to compare, the answer stands."""
    drawn = draw(Shown.FAMILY, answer, KnownValue(False))
    assert drawn.value.value == answer and drawn.changed and not drawn.conflict


def test_an_answer_stored_as_a_code_is_drawn_as_before():
    """The Family set the gender back to ParishSoft's own M, stored as the code."""
    for reading, changed in (("M", False), ("F", True)):
        drawn = draw(Shown.FAMILY, "M", KnownValue(True, reading))
        assert browser_value(GENDER, drawn.value) == "Male"
        assert drawn.changed == changed and not drawn.conflict


@pytest.mark.parametrize(
    ("reading", "word"), READINGS, ids=[repr(value) for value, _ in READINGS]
)
def test_a_gender_the_parish_added_is_marked_until_parishsoft_holds_it(reading, word):
    """Left as drawn it makes no change, whichever form ParishSoft gives."""
    drawn = draw(Shown.PARISH, "Female", KnownValue(True, reading))
    assert browser_value(GENDER, drawn.value) == "Female"
    assert drawn.changed == (word != "Female") and not drawn.conflict


def test_another_field_is_never_read_as_a_gender():
    """A nickname F is not the nickname Female."""
    source = KnownValue(True, "F")
    old = KnownValue(True, "Fran")
    drawn = draw(
        Shown.FAMILY,
        "Female",
        source,
        baseline=old,
        name="nickname",
        kind=ValueKind.TEXT,
    )
    assert drawn.conflict
