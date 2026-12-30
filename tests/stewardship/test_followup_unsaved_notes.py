"""A stale follow-up save's page shows the notes it sent (#4359).

Admin portal spec, "Ministry follow-up": to copy them, since the form that held
them is gone. The saves themselves are in
database/test_ministry_followup_postgresql.py.
"""

import logging
import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.test import RequestFactory

from parishkit.automation.extract import extract
from parishkit.stewardship.admin_automation import StewardshipAdapter
from parishkit.stewardship.reports import ministry_followup_views as views
from parishkit.stewardship.workflows.followup import MAX_CONTACT_NOTES, MAX_NOTES

CAMPAIGN, REQUEST = UUID(int=1), UUID(int=2)


def refusal(status=409, **sent):
    """The refusal page of a save that sent ``sent``."""
    request = RequestFactory().post("/", sent)
    return views._error(request, CAMPAIGN, request_id=REQUEST, status=status)


def boxes(response):
    """The page's read-only boxes, as (id, escaped text)."""
    return re.findall(
        r'<textarea id="([\w-]+)"[^>]* readonly>\n([^<]*)</textarea>',
        response.content.decode(),
    )


def test_a_conflict_shows_the_notes_escaped_and_in_no_form(caplog):
    """Both boxes, with nothing that could send them, never cached or logged."""
    caplog.set_level(logging.DEBUG)
    response = refusal(notes="Two\r\n<b>lines", contact_notes="</textarea>Rang")
    assert boxes(response) == [
        ("unsaved-notes", "Two\n&lt;b&gt;lines"),
        ("unsaved-contact-notes", "&lt;/textarea&gt;Rang"),
    ]
    main = response.content.decode().split('class="followup-page"')[1]
    assert "<form" not in main and " name=" not in main
    assert main.index("</textarea>") < main.index("Reload this request")
    assert response["Cache-Control"] == "no-store"
    assert "Rang" not in caplog.text and "lines" not in caplog.text


def test_a_note_is_cut_to_what_its_box_takes():
    """A refused form's lengths were never checked."""
    found = boxes(refusal(notes="n" * 9000, contact_notes="c" * 9000))
    assert [len(text) for _id, text in found] == [MAX_NOTES, MAX_CONTACT_NOTES]


def test_an_empty_note_and_other_refusals_leave_the_page_as_it_was():
    """No panel without text, and none on a malformed form or an outage; an empty
    box is left out beside one that holds something."""
    bare = refusal().content
    assert b"The notes you typed" not in bare
    assert refusal(notes=" \r\n", contact_notes="").content == bare
    assert boxes(refusal(contact_notes="Rang")) == [("unsaved-contact-notes", "Rang")]
    for status in (400, 503):
        assert b"Rang" not in refusal(status, notes="Rang").content


@pytest.mark.parametrize("notes", ["", "error: Rang"])
def test_the_command_line_reads_the_same_outcome(notes):
    """``pk-admin post``: the refusal's own words and code, whatever was typed."""
    adapter, response = StewardshipAdapter(), refusal(notes=notes)
    found = extract(
        response.content.decode(),
        markup=adapter.markup,
        resolve_link=lambda href: {"url": href},
    )
    answered = SimpleNamespace(status=409, redirected=False, first=response)
    outcome = adapter.read_outcome("post", answered, found)
    assert outcome == {
        "result": "refused",
        "reason": "stale_version",
        "message": "This request changed. Nothing was saved. Reload and review its "
        "latest status before trying again.",
    }
