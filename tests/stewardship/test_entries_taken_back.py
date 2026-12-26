"""Which answers a Submit asks the database about, without a database (#3717).

Which of them take an entry back is the database's to say
(``test_gender_as_word_postgresql``, ``test_census_taken_back_postgresql``).
"""

from types import SimpleNamespace

from parishkit.stewardship.responses import taken_back
from parishkit.stewardship.responses.comparison import ValueKind
from parishkit.stewardship.responses.inputs import FieldInput
from parishkit.stewardship.responses.merge import KnownValue


class Reading:
    """A connection whose SQL reading finds an entry for every field asked."""

    def __init__(self):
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
        """Each field asked."""
        return self.asked


def taken(monkeypatch, source, answer, *, members=(3,), prior="p"):
    """What a Submit whose gender ``answer`` stands beside ``source`` takes back,
    and how many queries that took."""
    reading = Reading()
    monkeypatch.setattr(taken_back, "connection", reading)
    known = KnownValue(True, source)
    answers = [
        (FieldInput("member", key, "gender", ValueKind.GENDER, known), answer)
        for key in members
    ]
    submission = SimpleNamespace(pk="s", prior_submission_id=prior)
    return taken_back.entries_taken_back(submission, answers), reading.queries


def test_only_parishsofts_own_gender_is_asked_about(monkeypatch):
    """In either form of it; another gender is an ordinary change."""
    for answer in ("F", "Female"):
        assert taken(monkeypatch, "F", answer) == ({("member", "3", "gender")}, 1)
    assert taken(monkeypatch, "F", "Male") == (frozenset(), 0)


def test_one_query_for_every_member(monkeypatch):
    """However many Members there are, and none for a first response."""
    found, queries = taken(monkeypatch, "F", "F", members=(3, 4, 5))
    assert {key for _, key, _ in found} == {"3", "4", "5"} and queries == 1
    assert taken(monkeypatch, "F", "F", prior=None) == (frozenset(), 0)
