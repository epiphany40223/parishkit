"""Which entered census answers a Submit takes back, without a database (#3717)."""

from itertools import product
from types import SimpleNamespace

import pytest

from parishkit.stewardship.responses import taken_back
from parishkit.stewardship.responses.comparison import ValueKind
from parishkit.stewardship.responses.inputs import FieldInput
from parishkit.stewardship.responses.merge import KnownValue

# Every form of each gender, and values that are none.
MEANINGS = {
    "Male": ("M", "m", " M ", "Male"),
    "Female": ("F", "f", " F ", "Female"),
    "Unspecified": ("U", "u", " U ", "Unspecified"),
    "none": (None,),
    "blank": ("",),
    "unknown code": ("X",),
    "unknown word": ("Mujer",),
    "not a text": ('{"sex": "F"}',),
}
FORMS = [(value, meaning) for meaning, group in MEANINGS.items() for value in group]


class Reading:
    """A connection whose SQL reading finds ``entered`` for every field asked."""

    def __init__(self, entered):
        self.entered = entered
        self.queries = 0

    def cursor(self):
        """This object is its own cursor."""
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, _sql, params):
        """Keep the fields asked for."""
        self.queries += 1
        self.asked = list(zip(*params[:3], strict=True))

    def fetchall(self):
        """Each field asked, with its entered value."""
        return [(*key, self.entered) for key in self.asked]


def taken(monkeypatch, entered, answer, *, name="gender", members=(3,), prior="p"):
    """What a Submit that answers ``answer``, ParishSoft's value, takes back."""
    reading = Reading(entered)
    monkeypatch.setattr(taken_back, "connection", reading)
    kind = ValueKind.ENUM if name == "gender" else ValueKind.TEXT
    answers = [
        (FieldInput("member", key, name, kind, KnownValue(True, answer)), answer)
        for key in members
    ]
    submission = SimpleNamespace(pk="s", prior_submission_id=prior)
    return taken_back.entries_taken_back(submission, answers), reading.queries


@pytest.mark.parametrize(("entered", "answer"), list(product(FORMS, FORMS)))
def test_a_gender_is_taken_back_only_for_another_one(monkeypatch, entered, answer):
    """For every pair of forms: one gender is no change, two are, and no value
    fails the Submit."""
    found, _ = taken(monkeypatch, entered[0], answer[0])
    same = entered[1] == answer[1]
    assert found == (frozenset() if same else {("member", "3", "gender")})


def test_another_field_is_never_read_as_a_gender(monkeypatch):
    """A nickname F is not the nickname Female."""
    found, _ = taken(monkeypatch, "Female", "F", name="nickname")
    assert found == {("member", "3", "nickname")}


def test_one_query_for_every_member(monkeypatch):
    """However many Members there are, and none for a first response."""
    found, queries = taken(monkeypatch, "Male", "F", members=(3, 4, 5))
    assert {key for _, key, _ in found} == {"3", "4", "5"} and queries == 1
    assert taken(monkeypatch, "Male", "F", prior=None) == (frozenset(), 0)
