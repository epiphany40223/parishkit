"""Pure rules of the Additional information and Limitations decisions (#1685)."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.responses.information import staff_ignored
from parishkit.stewardship.responses.limitation_review import (
    Answer,
    answer_id,
    parse_answer,
)


def revision(decision):
    """A latest revision carrying only its review decision."""
    return SimpleNamespace(review_decision=decision)


@pytest.mark.parametrize(
    ("latest", "ignored"),
    [
        (None, False),
        (revision(None), True),
        (revision("ignored"), True),
        (revision("none"), False),
        (revision("accepted"), False),
    ],
)
def test_staff_ignored_reads_old_revisions_by_their_flags(latest, ignored):
    """No revision is To review; a pre-0126 one left not needed is Ignored."""
    assert staff_ignored(latest) is ignored


def test_answer_ids_round_trip_and_fit_the_worklist():
    """Each kind's item id parses back to its answer and stays short."""
    proposed = str(uuid4())
    for answer in (
        Answer(123456789012345678, "member", "987654321098765432"),
        Answer(42, "proposed_member", proposed),
        Answer(42, "family"),
    ):
        text = answer.id
        assert parse_answer(text) == answer and len(text) <= 64
    assert answer_id(42, "family") == "f42"
    assert answer_id(42, "member", "3") == "m42-3"


@pytest.mark.parametrize(
    "text",
    ["", "f0", "f42-3", "m42", "m42-03", "p42-3", "x42", "f42 ", "m42-3-4", None],
)
def test_malformed_answer_ids_are_refused(text):
    """Only the three id shapes the page draws are accepted."""
    with pytest.raises(ValueError):
        parse_answer(text)
