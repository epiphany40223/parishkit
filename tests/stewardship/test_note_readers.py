"""Who reads a note is said where it is written (#4060).

A Ministry's leaders read the notes on its requests, so each place that takes one
says so. The other review lists' notes stay in the office, and say nothing. The
browser tests (browser/test_note_readers.py) check the drawn pages.
"""

import re
from pathlib import Path
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit import stewardship
from parishkit.stewardship.pipeline import Decision, Placement, Stage

from .test_review_worklist import made
from .test_roster import (
    LEADER,
    STAFF,
    request_row,
    requests_worklist,
    roster_row,
    tick_html,
)

COMPONENTS = "stewardship/components/"
READ = "The Ministry's leaders can read this note."
READ_UNLESS = (
    "The Ministry's leaders can read this note, unless it only undoes Entered by "
    "hand or Confirmed."
)
LEADER_READ = (
    "Staff, Administrators and the Ministry's other leaders can read this note."
)


def dialogs(worklist):
    """The HTML of a worklist's dialogs, by kind, as a page draws them."""
    drawn = {
        "edit": render_to_string(
            COMPONENTS + "review-worklist-row-forms.html",
            {"w": worklist, "rows": worklist.rows},
        )
    }
    for kind in ("decide", "bulk", "add"):
        drawn[kind] = render_to_string(
            COMPONENTS + "review-worklist-dialog.html",
            {"w": worklist, "kind": kind, "dialog_id": kind, "form_id": f"{kind}-form"},
        )
    return drawn


def readers(html):
    """The line under each note of ``html``, which its field is described by."""
    lines = re.findall(r'<p class="help" id="([^"]+-note-readers)">([^<]*)</p>', html)
    for name, _text in lines:
        assert f'aria-describedby="{name}"' in html
    return [text.replace("&#x27;", "'") for _name, text in lines]


@pytest.mark.parametrize("principal", [STAFF, LEADER])
def test_every_note_on_a_ministry_request_says_who_reads_it(principal):
    """Edit, the decision and bulk dialogs and Add, for Staff and for a leader. The
    dialogs that also undo Entered by hand and Confirmed say that such a note is
    left out; a leader, who sees neither, is not told of it."""
    row = request_row(state="new", outcome=None)
    drawn = dialogs(requests_worklist([row], principal=principal, stage="to_review"))
    said = {kind: readers(html) for kind, html in drawn.items()}
    if principal is LEADER:
        assert said == dict.fromkeys(said, [LEADER_READ])
    else:
        assert said == {
            "edit": [READ],
            "add": [READ],
            "decide": [READ_UNLESS],
            "bulk": [READ_UNLESS],
        }


def test_no_other_review_list_says_a_leader_reads_its_notes():
    """Leaders can't open them: no line, and only Ministry requests sets one."""
    drawn = "".join(dialogs(made()).values())
    assert "-note" in drawn and "note-readers" not in drawn
    root = Path(stewardship.__file__).parent
    setting = [
        path.name
        for path in root.rglob("*.py")
        if re.search(r"note_readers=", path.read_text(encoding="utf-8"))
    ]
    assert setting == ["ministry_worklist.py"]


def test_the_request_pages_undo_says_leaders_do_not_read_its_note():
    """It keeps the decision, so a leader sees neither the step nor its note."""
    from parishkit.stewardship.reports.ministry_followup_views import undo_words

    row = roster_row(
        id=UUID(int=1),
        roster_eligible=True,
        source_resolved=False,
        roster_entered=True,
        roster_sequence=1,
    )
    words = undo_words("Pat", Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED))
    html = tick_html(row, can_tick=True, mutable=True, roster_undo=words)
    assert readers(html) == ["The Ministry's leaders can't read this note."]
