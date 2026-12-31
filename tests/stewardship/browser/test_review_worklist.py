"""The shared review worklist decides in place (#1681).

The component is served on ``review_worklist_components``' fixture pages;
each POST is answered with the fixture page after the decision, as a
stream's view will answer with its page redrawn. A mark outside every
region shows the page never reloaded. The toggles are
labelled decisions (#2767, #2768); the Family hub, which draws the same
ones, has its own tests (test_hub_actions.py). In
Chromium and WebKit (WebKit's click does not focus, so focus is checked
only after the script moves it).
"""

import pytest

from .review_worklist_components import (
    ACCEPTED,
    ACCEPTED_NOTICE,
    BULK_NOTICE,
    BULK_STALE_NOTICE,
    BULK_STALED,
    BULKED,
    CONFIRMED,
    CONFIRMED_NOTICE,
    CONFIRMED_UNDONE,
    FIFTY,
    FILTERED,
    FILTERED_ADDRESS,
    HUB,
    LEADER,
    PATH,
    REOPENED,
    REOPENED_NOTICE,
    STALE_NOTICE,
    STALED,
    UNDONE,
    UNDONE_NOTICE,
    WRONG_ENTRY,
)
from .test_bulk_bar import assert_accessible
from .test_table_sorting import MARK, MARKED, fulfil_post_with
from .waits import available, closes, focused, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

ROWS = "#table tbody tr"


def name(index):
    """How the fixture names row ``index``."""
    return f"Mobile phone for Member {index:02d}"


def row(page, index):
    """Row ``index`` of the table."""
    return page.locator(f"#worklist-row-{index}")


# The row action each test names an icon by. A pressed icon's name says
# what choosing it does (#2131), so the tests find icons by their action.
ACTIONS = {
    "Accept": "accept",
    "Edit": "edit",
    "Ignore": "ignore",
    "Mark": "entered_by_hand",
}


def icon(page, index, label):
    """Row ``index``'s ``label`` icon (Accept, Edit, Ignore or Mark)."""
    return row(page, index).locator(f'button[data-row-action="{ACTIONS[label]}"]')


def boxes(locator):
    """The bounding box of each button under ``locator``, to the pixel, from
    its table's corner, so scrolling the table into view does not count."""
    return locator.locator("button").evaluate_all(
        """nodes => nodes.map(node => {
            const box = node.getBoundingClientRect();
            const table = node.closest("table").getBoundingClientRect();
            return [box.left - table.left, box.top - table.top, box.width,
                    box.height].map(Math.round);
        })"""
    )


def top(locator):
    """A locator's top edge on the page, to the pixel."""
    return locator.evaluate(
        "node => Math.round(node.getBoundingClientRect().top + scrollY)"
    )


def posts_to(page, origin, answer, path=PATH):
    """Answer every POST to the page at ``path`` with the fixture ``answer``;
    the bodies."""
    sent = []

    def choose(request):
        """Keep the body and answer with the page after the decision."""
        sent.append(request.post_data)
        return answer

    fulfil_post_with(page, "**" + path, origin, choose)
    return sent


# A labelled decision's word (#2767), by the action the tests name it by.
WORDS = {"Accept": "Accept", "Edit": "Edit", "Ignore": "Ignore", "Mark": "Entered"}


@pytest.mark.parametrize("width", [320, 1280])
def test_icons_show_the_decision_in_force(page, component_origin, axe_source, width):
    """Each row draws the same icons at every stage, the decision or mark in
    force pressed and filled, the latest one its undo (#2131), and the rest
    unavailable with their reason; each is labelled, its word the same at
    every state and held in its name (#2767).
    The filters are always open, Stage first, and the page has no WCAG
    violation at a phone or a desktop width."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    for index, label in ((0, "Accept"), (2, "Accept"), (4, "Ignore"), (6, "Mark")):
        word = icon(page, index, label).locator(".decision-word").inner_text()
        assert word == WORDS[label]
        assert (
            word.lower() in icon(page, index, label).get_attribute("aria-label").lower()
        )
    assert page.locator(".review-actions .icon-button").count() == 0
    # The region's request out (a redraw or the live check) changes no
    # decision's colours: unavailable stays greyed, pressed stays filled.
    looks = """() => [...document.querySelectorAll('.decision-button')].map(
        (node) => getComputedStyle(node).backgroundColor)"""
    before = page.evaluate(looks)
    region = "document.querySelector('[data-table-region]')"
    page.evaluate(f"{region}.setAttribute('aria-busy', 'true')")
    assert page.evaluate(looks) == before
    page.evaluate(f"{region}.removeAttribute('aria-busy')")
    filters = page.locator("#table-filters")
    assert filters.locator("xpath=ancestor::details").count() == 0
    assert filters.locator("label").first.inner_text() == "Stage"
    assert "To review (2)" in filters.get_by_label("Stage").inner_text()
    # To review: the decisions, none pressed; Edit is no toggle.
    accept = icon(page, 0, "Accept")
    assert accept.get_attribute("aria-pressed") == "false"
    assert icon(page, 0, "Edit").get_attribute("aria-pressed") is None
    assert page.locator('[data-row-action="back_to_review"]').count() == 0
    # Ready to update: Accept pressed, and it is the undo; no Back to review
    # icon beside it.
    chosen = icon(page, 2, "Accept")
    assert chosen.get_attribute("aria-pressed") == "true"
    assert chosen.get_attribute("aria-disabled") is None
    undo = f"Accepted; select to send {name(2)} back to review"
    assert chosen.get_attribute("title") == undo
    visible(row(page, 2).get_by_role("button", name=undo, exact=True))
    # Ignore waits for the undo, saying why; choosing it does nothing.
    ignore = icon(page, 2, "Ignore")
    assert ignore.get_attribute("aria-disabled") == "true"
    # Its reason is its name and its tip, never a hover-only title (#2613).
    assert ignore.get_attribute("title") is None
    assert ignore.get_attribute("data-unavailable-tip") == (
        f"Ignore {name(2)}; send it back to review first"
    )
    sent = []
    page.on("request", lambda r: sent.append(r) if r.method == "POST" else None)
    ignore.click(force=True)
    assert page.locator("dialog[open]").count() == 0 and sent == []
    fill = "node => getComputedStyle(node).backgroundColor"
    assert chosen.evaluate(fill) != accept.evaluate(fill)
    # An edited item's Accept is selected and says so.
    assert (
        icon(page, 3, "Accept").get_attribute("title").startswith("Accepted (edited);")
    )
    assert icon(page, 4, "Ignore").get_attribute("aria-pressed") == "true"
    # Entered by hand: Accept and the mark pressed; the mark is the undo
    # (#1840), its box's one kind, and Accept waits for it; Not seen flagged.
    marked = row(page, 6)
    assert icon(page, 6, "Mark").get_attribute("aria-pressed") == "true"
    assert icon(page, 6, "Mark").get_attribute("aria-disabled") is None
    assert icon(page, 6, "Accept").get_attribute("aria-disabled") == "true"
    assert icon(page, 6, "Accept").get_attribute("data-unavailable-tip") == (
        "Accepted; undo Entered by hand first"
    )
    assert page.locator("[aria-disabled=true][title]").count() == 0
    box = marked.locator("input[data-select-row]")
    assert box.get_attribute("data-confirm-kind") == "back_to_review"
    visible(marked.locator(".stage-chip.status-warning"))
    # Entered incorrectly: the Error look and ParishSoft now beside it.
    wrong = row(page, 5)
    has_text(wrong.locator(".stage-chip.status-error"), "Entered incorrectly")
    assert "555-0177" in wrong.inner_text()
    assert "555-0177" not in row(page, 0).inner_text()
    # Every row with a bulk action has a box (UX conventions, "Several rows"),
    # the Entered by hand row too since its pressed mark undoes it (#1840).
    assert page.locator("input[data-select-row]").count() == 8
    visible(page.locator(".bulk-bar").get_by_role("button", name="Add"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_accessible(page, axe_source)


def test_a_row_decision_records_in_place(page, component_origin):
    """Accept asks in the shared dialog naming the row, posts the row's
    fields with the page's view, and the answer redraws the page in place:
    the notice is announced, the row's Accept is now selected and focused,
    and nothing above the table moved."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, ACCEPTED)
    table = page.locator(".table-scroll")
    before = top(table)
    icon(page, 0, "Accept").click()
    dialog = page.locator("#worklist-decide-dialog")
    has_text(dialog.locator("h2"), f"Accept {name(0)}?")
    dialog.get_by_label("Note (optional)").fill("Fine")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#worklist-notice"), ACCEPTED_NOTICE)
    has_text(page.get_by_role("status").filter(has_text="accepted."), ACCEPTED_NOTICE)
    hidden(dialog)
    selected = icon(page, 0, "Accept")
    assert selected.get_attribute("aria-pressed") == "true"
    assert page.evaluate("document.activeElement.dataset.rowAction") == "accept"
    assert page.evaluate("document.activeElement.closest('tr').id") == (
        "worklist-row-0"
    )
    body = sent[-1]
    assert "decide=accept" in body and "item=0" in body and "version=1" in body
    assert "request_key=" in body and "note=Fine" in body and "stage=all" in body
    assert top(table) == before
    assert page.evaluate(MARKED) == "kept"


def test_a_long_name_wraps_in_the_dialogs_title(page, component_origin):
    """The title names the row whole, its Family with it (#4347), on a phone too:
    it wraps, a long word included, and nothing scrolls sideways."""
    page.set_viewport_size({"width": 320, "height": 700})
    page.goto(component_origin + PATH)
    long = (
        "No longer in this household (taken back by the Family) for "
        "Montgomery-Featherstonehaughworthington, Alexandrina and Bartholomew "
        "(Family DUID 4123456)"
    )
    accept = icon(page, 0, "Accept")
    accept.evaluate("(node, name) => { node.dataset.confirmName = name; }", long)
    accept.click()
    dialog = page.locator("#worklist-decide-dialog")
    has_text(dialog.locator("h2"), f"Accept {long}?")
    assert dialog.evaluate(
        """node => {
            const edge = node.getBoundingClientRect();
            const range = document.createRange();
            range.selectNodeContents(node.querySelector("h2"));
            return node.scrollWidth <= node.clientWidth
                && [...range.getClientRects()].every((box) =>
                    box.left >= edge.left && box.right <= edge.right);
        }"""
    )


def test_bulk_buttons_wait_for_rows_that_all_offer_them(page, component_origin):
    """A bulk decision is available only while every ticked row offers it,
    the bar says why otherwise, and the dialog counts the rows it records,
    all in place."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, BULKED)
    bar = page.locator(".bulk-bar")
    accept = bar.get_by_role("button", name="Accept", exact=True)
    assert accept.is_disabled()
    page.get_by_label(f"Select {name(0)}").check()
    page.get_by_label(f"Select {name(1)}").check()
    available(accept)
    # A Ready to update row cannot be accepted again.
    page.get_by_label(f"Select {name(2)}").check()
    assert accept.is_disabled()
    has_text(
        bar.locator("[data-selection-hint]"),
        "Not every ticked row offers that action. Tick changes at the same "
        "stage, or use each row's own buttons.",
    )
    page.get_by_label(f"Select {name(2)}").uncheck()
    available(accept)
    accept.click()
    dialog = page.locator("#worklist-bulk-dialog")
    has_text(dialog.locator("h2"), "Accept 2 changes?")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#worklist-notice"), BULK_NOTICE)
    body = sent[-1]
    assert "bulk=accept" in body and "bulk_key=" in body
    assert "item=0%3A1" in body and "item=1%3A1" in body and "item=2" not in body
    assert icon(page, 1, "Accept").get_attribute("aria-pressed") == "true"
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("width", [1280, 1920])
def test_ticking_rows_never_moves_the_table_on_a_desktop(page, component_origin, width):
    """The reason line holds each of its texts on one line, so the table
    stays where it is as rows are ticked (UI-R-011, #3759)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    table = page.locator(".table-scroll")
    line = page.locator("[data-selection-hint]")
    has_text(line, "Tick changes on this page to decide them together.")
    before = (top(table), line.bounding_box()["height"])
    # One row: some buttons do not fit it, so the longest text shows.
    page.get_by_label(f"Select {name(0)}").check()
    has_text(
        line,
        "Not every ticked row offers that action. Tick changes at the same "
        "stage, or use each row's own buttons.",
    )
    visible(line)
    assert (top(table), line.bounding_box()["height"]) == before
    page.get_by_role("button", name="Select all").click()
    visible(page.get_by_role("button", name="Clear selection"))
    assert (top(table), line.bounding_box()["height"]) == before


def test_the_bulk_mark_speaks_of_one_row_or_of_several(page, component_origin):
    """Entered by hand on one ticked row says "this", on two "them" (#3759)."""
    page.goto(component_origin + PATH)
    mark = page.locator(".bulk-bar").get_by_role(
        "button", name="Entered by hand", exact=True
    )
    dialog = page.locator("#worklist-bulk-dialog")
    body = dialog.locator("[data-confirm-body]")
    page.get_by_label(f"Select {name(3)}").check()
    available(mark)
    mark.click()
    has_text(
        body,
        "Record that you typed this into ParishSoft. Check ParishSoft first; "
        "choose Entered again to undo the mark.",
    )
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    page.get_by_label(f"Select {name(5)}").check()
    available(mark)
    mark.click()
    has_text(dialog.locator("h2"), "Mark 2 changes entered by hand?")
    has_text(
        body,
        "Record that you typed them into ParishSoft. Check ParishSoft first; "
        "choose Entered again on a row to undo its mark. "
        "If someone else changed one of them first, nothing is recorded.",
    )


def test_a_refused_bulk_mark_says_none_and_keeps_the_other_ticks(
    page, component_origin
):
    """When someone else changed one of several rows, the notice says first
    that none was recorded, and is announced; the unchanged row stays ticked,
    so the same button records it, and the changed one does not (#4299)."""
    page.goto(component_origin + PATH)
    posts_to(page, component_origin, BULK_STALED)
    kept = page.get_by_label(f"Select {name(3)}")
    changed = page.get_by_label(f"Select {name(5)}")
    kept.check()
    changed.check()
    mark = page.locator(".bulk-bar").get_by_role(
        "button", name="Entered by hand", exact=True
    )
    available(mark)
    mark.click()
    dialog = page.locator("#worklist-bulk-dialog")
    dialog.get_by_role("button", name="Record").click()
    assert BULK_STALE_NOTICE.startswith("None of the 2 was recorded. ")
    has_text(page.locator("#worklist-notice"), BULK_STALE_NOTICE)
    has_text(
        page.get_by_role("status").filter(has_text="None of the 2 was recorded"),
        BULK_STALE_NOTICE,
    )
    assert kept.is_checked() and not changed.is_checked()
    available(mark)


def test_reopening_an_ignored_item_takes_an_optional_note(page, component_origin):
    """Back to review on an Ignored item (its pressed Ignore chosen again,
    #2131), as on an accepted one, records with no note (#1889). A bulk Back
    to review asks for one only while a ticked row is at a terminal stage,
    not while only an Ignored row is."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, REOPENED)
    dialog = page.locator("#worklist-decide-dialog")
    record = dialog.get_by_role("button", name="Record")
    icon(page, 2, "Accept").click()
    has_text(dialog.locator("h2"), f"Send {name(2)} back to review?")
    available(record)
    # The note's label follows the action in place (R38 finding 3).
    has_text(dialog.locator("label[for$=-note]"), "Note (optional)")
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    icon(page, 4, "Ignore").click()
    has_text(
        dialog.locator("[data-confirm-body]"),
        "The ignored item goes back to To review, to be decided again.",
    )
    has_text(dialog.locator("label[for$=-note]"), "Note (optional)")
    available(record)
    record.click()
    has_text(page.locator("#worklist-notice"), REOPENED_NOTICE)
    assert "decide=back_to_review" in sent[-1] and "note=&" in sent[-1]
    assert page.evaluate(MARKED) == "kept"
    # The bulk dialog: an accepted and an Ignored row ticked take an
    # optional note; a terminal row ticked as well makes it required.
    page.goto(component_origin + PATH)
    back = page.locator(".bulk-bar").get_by_role("button", name="Back to review")
    bulk = page.locator("#worklist-bulk-dialog")
    page.get_by_label(f"Select {name(2)}").check()
    page.get_by_label(f"Select {name(4)}").check()
    back.click()
    available(bulk.get_by_role("button", name="Record"))
    has_text(bulk.locator("label[for$=-note]"), "Note (optional)")
    bulk.get_by_role("button", name="Cancel").click()
    hidden(bulk)
    page.get_by_label(f"Select {name(6)}").check()
    back.click()
    assert bulk.get_by_role("button", name="Record").is_disabled()
    has_text(bulk.locator("label[for$=-note]"), "Note (required)")


def test_a_pressed_mark_undoes_with_its_note_in_place(page, component_origin):
    """Choosing the pressed Entered by hand opens Back to review's own
    dialog, which requires a note on a terminal stage (#1840); recording
    posts Back to review, and the row is redrawn in place with the same
    buttons in the same places, the mark now unpressed and focused
    (#2131)."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, UNDONE)
    actions = row(page, 6).locator(".table-actions")
    before = boxes(actions)
    icon(page, 6, "Mark").click()
    dialog = page.locator("#worklist-decide-dialog")
    has_text(dialog.locator("h2"), f"Send {name(6)} back to To enter by hand?")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Entered by hand is undone: the item goes back to To enter by hand, "
        "with its decision kept. Say why.",
    )
    has_text(dialog.locator("label[for$=-note]"), "Note (required)")
    record = dialog.get_by_role("button", name="Record")
    assert record.is_disabled()
    dialog.get_by_label("Note (required)").fill("Typed in the wrong Member")
    available(record)
    record.click()
    has_text(page.locator("#worklist-notice"), UNDONE_NOTICE)
    hidden(dialog)
    body = sent[-1]
    assert "decide=back_to_review" in body and "item=6" in body
    assert "note=Typed+in+the+wrong+Member" in body
    mark = icon(page, 6, "Mark")
    assert mark.get_attribute("aria-pressed") == "false"
    assert page.evaluate("document.activeElement.dataset.rowAction") == (
        "entered_by_hand"
    )
    assert boxes(actions) == before
    assert page.evaluate(MARKED) == "kept"


def test_a_confirmed_rows_pressed_accept_undoes_in_place(page, component_origin):
    """A change ParishSoft already held has no decision behind it, so its
    Accept is drawn pressed as its undo, with no Back to review button of
    its own (#2131). Choosing it opens Back to review's dialog, which needs
    a note on a terminal stage; the row is redrawn To review with every
    button in its place and Accept unpressed and focused."""
    page.goto(component_origin + CONFIRMED)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, CONFIRMED_UNDONE)
    actions = row(page, 8).locator(".table-actions")
    assert actions.locator('[data-row-action="back_to_review"]').count() == 0
    accept = icon(page, 8, "Accept")
    assert accept.get_attribute("aria-pressed") == "true"
    # Labelled, its name is led by its word, Accept (#2767).
    undo = f"Accept: Already in ParishSoft; select to send {name(8)} back to review"
    visible(row(page, 8).get_by_role("button", name=undo, exact=True))
    before = boxes(actions)
    accept.click()
    dialog = page.locator("#worklist-decide-dialog")
    has_text(dialog.locator("h2"), f"Send {name(8)} back to review?")
    dialog.get_by_label("Note (required)").fill("ParishSoft was wrong")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#worklist-notice"), CONFIRMED_NOTICE)
    hidden(dialog)
    assert "decide=back_to_review" in sent[-1] and "item=8" in sent[-1]
    assert icon(page, 8, "Accept").get_attribute("aria-pressed") == "false"
    assert page.evaluate("document.activeElement.dataset.rowAction") == "accept"
    assert boxes(actions) == before
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("width", [1366, 320])
def test_a_decision_keeps_every_button_in_place(page, component_origin, width):
    """Accept fills its own button and nothing appears or disappears: every
    button of the row keeps its bounding box (UX conventions, "No layout
    shift"; #2131), labelled ones too, whose word stays (#2767), in the
    table and in the cards; the row is redrawn in place and focus returns
    to the same button, now pressed."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, ACCEPTED)
    actions = row(page, 0).locator(".table-actions")
    before = boxes(actions)
    words = actions.locator("button").all_inner_texts()
    icon(page, 0, "Accept").click()
    page.locator("#worklist-decide-dialog").get_by_role("button", name="Record").click()
    has_text(page.locator("#worklist-notice"), ACCEPTED_NOTICE)
    assert "decide=accept" in sent[-1]
    assert icon(page, 0, "Accept").get_attribute("aria-pressed") == "true"
    assert page.evaluate("document.activeElement.dataset.rowAction") == "accept"
    assert boxes(actions) == before
    assert actions.locator("button").all_inner_texts() == words
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("key", ["Space", "Enter"])
def test_space_and_enter_press_and_unpress(page, component_origin, key):
    """From the keyboard, Space and Enter choose a decision and choose a
    pressed one again, each opening its own dialog; an unavailable button
    opens nothing.

    Each Escape waits for the dialog's close event, where the page returns
    focus to the opener, before the test moves focus on (#2160)."""
    page.goto(component_origin + PATH)
    dialog = page.locator("#worklist-decide-dialog")
    icon(page, 0, "Accept").focus()
    page.keyboard.press(key)
    has_text(dialog.locator("h2"), f"Accept {name(0)}?")
    closes(dialog, lambda: page.keyboard.press("Escape"))
    focused(icon(page, 0, "Accept"))
    icon(page, 2, "Accept").focus()
    page.keyboard.press(key)
    has_text(dialog.locator("h2"), f"Send {name(2)} back to review?")
    closes(dialog, lambda: page.keyboard.press("Escape"))
    focused(icon(page, 2, "Accept"))
    icon(page, 2, "Ignore").focus()
    page.keyboard.press(key)
    assert page.locator("dialog[open]").count() == 0


def test_edit_and_add_open_the_value_editor(page, component_origin):
    """Edit opens the row's value editor holding the value carried forward,
    and Add the stream's own; each posts its decision and value."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts_to(page, component_origin, ACCEPTED)
    icon(page, 0, "Edit").click()
    editor = page.locator("#worklist-edit-dialog-0")
    has_text(editor.locator("h2"), f"Edit {name(0)}")
    value = editor.get_by_label("Reviewer's value")
    assert value.input_value() == "555-0000"
    # Save waits until the value changes, saying why (R38 finding 4): the
    # same value would record only a plain Accept.
    save = editor.get_by_role("button", name="Save")
    assert save.is_disabled()
    has_text(
        editor.locator("[data-complete-hint]"),
        "Change the value to save it; Accept keeps it as it is.",
    )
    value.fill("555-0199")
    available(save)
    save.click()
    has_text(page.locator("#worklist-notice"), ACCEPTED_NOTICE)
    assert "decide=edit" in sent[-1] and "value=555-0199" in sent[-1]
    # The edit is drawn on the row's Accept, which takes focus.
    assert page.evaluate("document.activeElement.dataset.rowAction") == "accept"
    assert page.evaluate("document.activeElement.getAttribute('aria-pressed')") == (
        "true"
    )
    page.locator(".bulk-bar").get_by_role("button", name="Add").click()
    add = page.locator("#worklist-add-dialog")
    confirm = add.get_by_role("button", name="Add")
    assert confirm.is_disabled()
    add.get_by_label("Change to add").fill("Join Adult Choir")
    available(confirm)
    confirm.click()
    hidden(add)
    assert "decide=add" in sent[-1] and "value=Join+Adult+Choir" in sent[-1]
    assert "request_key=" in sent[-1] and "item=" not in sent[-1]
    assert page.evaluate(MARKED) == "kept"


def test_a_leader_sees_only_their_actions(page, component_origin):
    """A Ministry leader decides requests for Ministries they lead, never
    marks Entered by hand or Adds, and has no box on another Ministry's."""
    page.goto(component_origin + LEADER)
    assert [
        node.get_attribute("data-row-action")
        for node in row(page, 0).locator(".table-actions button").all()
    ] == ["accept", "edit", "ignore"]
    assert row(page, 1).locator(".table-actions button").count() == 0
    assert row(page, 1).locator("input[data-select-row]").count() == 0
    # Accepted: the same icons, Accept pressed as the undo (#2131).
    assert [
        node.get_attribute("data-row-action")
        for node in row(page, 2).locator(".table-actions button").all()
    ] == ["accept", "edit", "ignore"]
    assert icon(page, 2, "Accept").get_attribute("data-row-undo") is not None
    bar = page.locator(".bulk-bar")
    assert [node.inner_text() for node in bar.locator("[data-bulk-action]").all()] == [
        "Accept",
        "Ignore",
        "Back to review",
    ]
    assert bar.get_by_role("button", name="Add").count() == 0


@pytest.mark.parametrize("width", [390, 700, 1024, 1280])
def test_the_notice_line_sits_under_the_filters(page, component_origin, width):
    """The answer to the reader's own decision sits between the filters and
    the table on one reserved line, the same height empty or filled, so the
    table never moves; nothing reserves room above the filters (R38 finding
    10)."""
    page.set_viewport_size({"width": width, "height": 900})
    measure = """() => {
        const box = (selector) =>
            document.querySelector(selector).getBoundingClientRect();
        const heading = box("main h1"), form = box("#table-filters");
        const notice = box("#worklist-notice"), table = box("#table");
        return {gap: form.top - heading.bottom, formBottom: form.bottom,
                top: notice.top, height: notice.height, table: table.top};
    }"""
    page.goto(component_origin + PATH)
    empty = page.evaluate(measure)
    for path, notice in ((ACCEPTED, ACCEPTED_NOTICE), (STALED, STALE_NOTICE)):
        page.goto(component_origin + path)
        has_text(page.locator("#worklist-notice"), notice)
        filled = page.evaluate(measure)
        for shown in (empty, filled):
            assert shown["formBottom"] <= shown["top"] < shown["table"]
            assert shown["gap"] <= 40
        assert filled["height"] == empty["height"], notice
        assert filled["table"] == empty["table"], notice


# How much of the notice's first ``count`` characters its line shows: whether
# their boxes all lie inside the line's own, which cuts what does not fit.
DRAWN = """count => {
    const line = document.querySelector("#worklist-notice");
    const text = line.querySelector("p").firstChild;
    const range = document.createRange();
    range.setStart(text, 0);
    range.setEnd(text, count);
    const edge = line.getBoundingClientRect();
    return [...range.getClientRects()].every((box) =>
        box.right <= edge.right + 1 && box.bottom <= edge.bottom + 1);
}"""


@pytest.mark.parametrize("width", [320, 768, 1366])
def test_a_refused_bulk_notice_moves_nothing_and_leads_with_none(
    page, component_origin, width
):
    """The refusal of 50 rows keeps to the reserved line at every width, with
    a short name and with long ones, so the table never moves (UI-R-011). What
    does not fit is cut, never that none was recorded; with a Family's name
    it also shows which row was changed (#4299)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    line, table = page.locator("#worklist-notice"), page.locator("#table")
    empty = (top(line), line.bounding_box()["height"], top(table))
    for path, notice in FIFTY.items():
        page.goto(component_origin + path)
        has_text(line, notice)
        filled = (top(line), line.bounding_box()["height"], top(table))
        assert filled == empty, path
        assert page.evaluate(DRAWN, len("None of the 50 was recorded.")), path
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), path
    page.goto(component_origin + next(iter(FIFTY)))
    shown = "None of the 50 was recorded. Smith"
    if width > 320:
        shown += " was changed by someone else."
    assert page.evaluate(DRAWN, len(shown))


def test_a_phone_shows_where_a_row_with_a_long_name_went(page, component_origin):
    """Three lines are kept there, so the stage at the notice's end is whole
    and the table stays where it was (#4460)."""
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(component_origin + PATH)
    line, table = page.locator("#worklist-notice"), page.locator("#table")
    words = (
        "Mobile phone for Christopher Featherstonehaugh (Member DUID 1000234) "
        "accepted (edited). Now at To enter by hand."
    )
    page.goto(component_origin + ACCEPTED)
    before = (line.bounding_box()["height"], top(table))
    line.locator("p").evaluate("(node, text) => { node.textContent = text; }", words)
    assert page.evaluate(DRAWN, len(words))
    assert (line.bounding_box()["height"], top(table)) == before
    page.goto(component_origin + PATH)
    assert (line.bounding_box()["height"], top(table)) == before


def test_what_to_do_about_a_wrong_entry_is_never_cut(page, component_origin):
    """On a laptop the refused mark's notice shows what to do in ParishSoft whatever
    the row's name, on the reserved line; a screen reader has it whole (#4358)."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(component_origin + PATH)
    empty = top(page.locator("#table"))
    for path, (act, notice) in WRONG_ENTRY.items():
        page.goto(component_origin + path)
        has_text(page.locator("#worklist-notice"), notice)
        assert top(page.locator("#table")) == empty, path
        assert page.evaluate(DRAWN, notice.index(act) + len(act)), path


def test_a_reload_keeps_the_applied_filters(page, component_origin):
    """Apply puts the view's own address in the address bar, so a reload
    draws the same view; the plain address stays the default view (R38
    finding 6)."""
    page.goto(component_origin + PATH)
    sent = posts_to(page, component_origin, FILTERED)
    page.select_option("#worklist-stage", "ignored")
    page.get_by_role("button", name="Apply filters").click()
    page.wait_for_url(component_origin + FILTERED_ADDRESS)
    assert "stage=ignored" in sent[-1]
    page.reload()
    assert page.url == component_origin + FILTERED_ADDRESS
    assert page.locator("#worklist-stage").input_value() == "ignored"
    assert [node.get_attribute("id") for node in page.locator(ROWS).all()] == [
        "worklist-row-4"
    ]


@pytest.mark.parametrize(
    ("path", "hub"), [(PATH, True), (LEADER, False)], ids=["staff", "leader"]
)
def test_names_open_the_hub_and_items_their_page(page, component_origin, path, hub):
    """A Member's name opens the Family hub for Staff and Administrators
    and is plain text for a Ministry leader, who may not open it; the
    item's cell opens its own page for every viewer (R38 finding 13)."""
    page.goto(component_origin + path)
    first = row(page, 0)
    name = first.locator("th[scope=row]")
    if hub:
        assert name.locator("a").get_attribute("href") == HUB
    else:
        assert name.locator("a").count() == 0 and name.inner_text() == "Member 00"
    item = first.locator("td a")
    assert item.count() == 1 and item.get_attribute("href") == "/review-item/0"


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_labelled_decisions_pass_axe_in_both_schemes(
    page, component_origin, axe_source, scheme
):
    """On a converted page the labelled decisions, pressed, offered and
    unavailable, have no WCAG violation (contrast included) in the light
    and the dark scheme, at a laptop and a phone width, and the page never
    scrolls sideways (#2767)."""
    page.emulate_media(color_scheme=scheme)
    for width in (1366, 320):
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(component_origin + PATH)
        assert page.evaluate("document.documentElement.dataset.theme") == scheme
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert_accessible(page, axe_source)
