"""The line under a Ministry request's note that says who reads it (#4060).

It is always there, so nothing moves; its field is described by it; and it is
printed with the page. No other review list has one.
"""

import pytest

from .followup_components import (
    ITEM,
    LEADER,
    LEADER_ITEM,
    LEADER_STAGES,
    REQUESTS,
    STAGES,
    TICKED,
)
from .review_worklist_components import PATH as OTHER_LIST
from .test_bulk_bar import assert_accessible
from .waits import hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
UNLESS = (
    "The Ministry's leaders can read this note, unless it only undoes Entered by "
    "hand or Confirmed."
)
LEADER_READ = (
    "Staff, Administrators and the Ministry's other leaders can read this note."
)
# Where everything in the open dialog is.
PLACES = """() => [...document.querySelectorAll(
  'dialog[open] :is(h2, label, input:not([type=hidden]), p, button)'
)].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.x, box.y, box.width, box.height];
})"""


def described(field, words):
    """``field``'s line shows under it, and a screen reader reads it with it."""
    from playwright.sync_api import expect

    expect(field).to_have_accessible_description(words)
    line = field.locator("xpath=following-sibling::p")
    visible(line)
    assert line.bounding_box()["y"] >= field.bounding_box()["y"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path,words", [(REQUESTS, UNLESS), (LEADER, LEADER_READ)])
def test_the_decision_dialog_says_who_reads_the_note(
    page, component_origin, axe_source, path, words, scheme
):
    """For Staff and a leader, light and dark, at a desktop and a phone width: the
    line shows, typing a note moves nothing, axe finds nothing, and it prints."""
    page.emulate_media(color_scheme=scheme)
    for width in (1366, 320):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(component_origin + path)
        page.locator("[data-row-action=accept]").first.click()
        dialog = page.locator("#requests-decide-dialog")
        note = dialog.get_by_label("Note (optional)")
        described(note, words)
        before = page.evaluate(PLACES)
        note.fill("Called and left a message.")
        assert page.evaluate(PLACES) == before
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert_accessible(page, axe_source)
    page.emulate_media(media="print")
    visible(dialog.get_by_text(words))


@pytest.mark.parametrize("path", [STAGES, LEADER_STAGES])
def test_a_dialog_without_a_note_has_no_line(page, component_origin, path):
    """Entered by hand takes no note, so it says nothing of one; the same dialog's
    undo of it needs one, and has its line. A leader is offered neither."""
    page.goto(component_origin + path)
    # Only an available button opens a dialog.
    enter = page.locator("[data-row-action=entered_by_hand][data-confirm-open]")
    if path == LEADER_STAGES:
        assert enter.count() == 0
        return
    dialog = page.locator("#requests-decide-dialog")
    enter.and_(page.locator("[aria-pressed=false]")).first.click()
    visible(dialog)
    hidden(dialog.locator("[id$=-note-readers]"))
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    enter.and_(page.locator("[aria-pressed=true]")).first.click()
    described(dialog.get_by_label("Note (required)"), UNLESS)


def test_another_review_lists_note_says_nothing(page, component_origin):
    """Leaders can't open the other lists."""
    page.goto(component_origin + OTHER_LIST)
    page.locator("[data-row-action=accept]").first.click()
    visible(page.locator("#worklist-decide-dialog").get_by_label("Note (optional)"))
    assert page.locator("[id$=-note-readers]").count() == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_request_page_says_who_reads_its_notes(
    page, component_origin, axe_source, scheme
):
    """One line under Notes describes both boxes, for Staff and a leader, on the
    screen and in print; the undo of Entered by hand says leaders can't."""
    from playwright.sync_api import expect

    page.emulate_media(color_scheme=scheme)
    for path, words in (
        (ITEM, "The Ministry's leaders can read Notes and What happened."),
        (
            LEADER_ITEM,
            "Staff, Administrators and the Ministry's other leaders can read Notes "
            "and What happened.",
        ),
    ):
        page.emulate_media(media="screen")
        page.goto(component_origin + path)
        described(page.locator("#followup-notes"), words)
        expect(page.locator("#contact-notes")).to_have_accessible_description(words)
        assert_accessible(page, axe_source)
        page.emulate_media(media="print")
        visible(page.get_by_text(words))
    page.emulate_media(media="screen")
    page.goto(component_origin + TICKED)
    page.get_by_role("button", name="Entered by hand").click()
    dialog = page.locator("#followup-roster-clear-dialog")
    described(
        dialog.get_by_label("Note (required)"),
        "The Ministry's leaders can't read this note.",
    )
    assert_accessible(page, axe_source)
