"""The content editor's Form part (#1063): placed, moved, and sent back.

In real browsers, on the real editor template with the real sanitizer. A part is
drawn as a picture, in the text or, without a token, under the sheet; the HTML
source holds only its token, alone in a paragraph, whatever is done round it.
"""

import pytest

from ..family_pages_cases import asked, choice, tick
from .editor_tool_helpers import ImageLibrary, open_editor
from .test_components import axe_violations
from .waits import has_attribute, has_count, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PART = "<p>{{ part.system }}</p>"
LINES = "<p>One more</p><p>Two</p>"
PASTED = "A form part in the pasted text was left out. Place it with Form part."
BACK = "The form part is back at the end of the page."


def opened(page, origin, html, slot="financial", **options):
    """The editor of one page's text."""
    options |= {"kind": "page", "slot": slot}
    options["library"] = ImageLibrary(("picnic", 1600, 840))
    return open_editor(page, origin, html, **options)


def tool(page):
    """The Form part tool, whose name says which part it is."""
    return page.get_by_role("button", name="Form part: your pledge")


def test_a_part_is_placed_moved_and_undone(page, component_origin, axe_source):
    """It parts the paragraph at the caret; each step is one for Undo; under the
    sheet it stands only while it isn't in the text."""
    editor = opened(page, component_origin, LINES)
    end = page.locator("[data-editor-part-end]")
    visible(end.get_by_role("img", name="Form part: your pledge"))
    editor.caret("One")
    tool(page).click()
    has_text(editor.status, "Form part placed in the text.")
    placed = f"<p>One</p>{PART}<p> more</p><p>Two</p>"
    assert editor.stored() == placed
    hidden(end)
    visible(editor.pane.get_by_role("img", name="Form part: your pledge"))
    assert axe_violations(page, axe_source) == []
    editor.caret("Two")
    tool(page).click()
    has_text(editor.status, "Form part moved here.")
    moved = f"<p>One</p><p> more</p><p>Two</p>{PART}"
    assert editor.stored() == moved
    has_count(editor.pane.locator("img"), 1)
    editor.press("Undo")
    assert editor.source() == placed
    editor.press("Undo")
    assert editor.source() == LINES
    visible(end)
    editor.press("Redo")
    assert editor.source() == placed
    assert editor.failures == []


def test_a_saved_part_is_a_block_that_takes_no_words(page, component_origin):
    """Opened, it is a picture and the source is untouched. Chosen by a click it
    opens no dialog, and letters typed then go below it."""
    text = f"<p>One</p>{PART}<p>Two</p>"
    editor = opened(page, component_origin, text)
    assert editor.source() == text
    block = editor.pane.locator("img")
    block.click()
    has_text(
        editor.status,
        "This is a form part. Delete sends it back to the end of the page.",
    )
    assert page.locator("dialog[open]").count() == 0
    has_attribute(page.get_by_role("button", name="Bold"), "aria-disabled", "true")
    page.keyboard.type("new")
    assert editor.stored() == f"<p>One</p>{PART}<p>new</p><p>Two</p>"
    has_count(block, 1)
    assert editor.failures == []


@pytest.mark.parametrize("way", ["Delete", "Backspace", "before", "after"])
def test_delete_sends_a_part_to_the_end(page, component_origin, way):
    """On the block, or from the end of the line above or the start of the one
    below, whose words stay as they are. Undo brings it back in one step."""
    text = f"<p>One</p>{PART}<p>Two</p>"
    editor = opened(page, component_origin, text)
    if way == "before":
        editor.caret("One")
        page.keyboard.press("Delete")
    elif way == "after":
        editor.caret("Two", before=True)
        page.keyboard.press("Backspace")
    else:
        editor.pane.locator("img").click()
        page.keyboard.press(way)
    has_text(editor.status, BACK)
    assert editor.stored() == "<p>One</p><p>Two</p>"
    visible(page.locator("[data-editor-part-end]"))
    editor.press("Undo")
    assert editor.source() == text
    has_count(editor.pane.locator("img"), 1)
    assert editor.failures == []


def test_a_paste_brings_a_part_once(page, component_origin):
    """This page's part comes along in a paragraph of its own; one that is there
    already, another page's and one in a list are left out, and the line says so."""
    editor = opened(page, component_origin, "<p>One</p><ul><li>Two</li></ul>")
    editor.caret("One")
    editor.paste("a {{ part.system }} b")
    assert editor.stored() == f"<p>Onea </p>{PART}<p>b</p><ul><li>Two</li></ul>"
    before = editor.stored()
    for words in ("{{ part.system }}", "{{ part.mass }}"):
        editor.paste(words)
        has_text(editor.status, PASTED)
        assert editor.stored() == before
    editor = opened(page, component_origin, "<p>One</p><ul><li>Two</li></ul>")
    editor.caret("Two")
    editor.paste(" more{{ part.system }}")
    has_text(editor.status, PASTED)
    assert editor.stored() == "<p>One</p><ul><li>Two more</li></ul>"
    assert editor.failures == []


def test_a_page_without_parts_has_no_tool(page, component_origin):
    """As an own page, for now."""
    editor = opened(page, component_origin, LINES, slot="own_1")
    assert page.locator("[data-part], [data-editor-part-end]").count() == 0
    assert editor.stored() == LINES


def test_a_page_with_two_parts_names_each(page, component_origin, axe_source):
    """The pledge and "cannot attend Mass", which this campaign put there: two tools
    and two pictures, and each is placed and sent back alone."""
    values = {"family_boxes": {"off": [], "attend_page": "financial"}}
    editor = opened(page, component_origin, LINES, values=values)
    mass = page.get_by_role("button", name="Form part: cannot attend Mass")
    has_text(mass, "Form part: cannot attend Mass")
    has_text(tool(page), "Form part: your pledge")
    editor.caret("One")
    mass.click()
    editor.caret("Two")
    tool(page).click()
    placed = "<p>One</p><p>{{ part.mass }}</p><p> more</p><p>Two</p>"
    assert editor.stored() == placed + PART
    has_count(page.locator("[data-editor-part-end]:visible"), 0)
    assert axe_violations(page, axe_source) == []
    editor.pane.get_by_role("img", name="Form part: your pledge").click()
    page.keyboard.press("Delete")
    has_text(editor.status, BACK)
    assert editor.stored() == placed
    has_count(page.locator("[data-editor-part-end]:visible"), 1)
    assert editor.failures == []


@pytest.mark.parametrize("width", [1366, 320])
def test_ten_questions_fit_the_toolbar(page, component_origin, width):
    """Each on one line, cut, with its whole name for a screen reader and the pointer.
    On a phone the tools scroll away, so that they don't cover the text."""
    words = "Which of our Masses do you usually come to on a Sunday, number"
    ten = asked(
        *(tick(each, "own_1", words=f"{words} {each}?") for each in range(11)[1:])
    )
    editor = opened(
        page,
        component_origin,
        LINES * 30,
        slot="own_1",
        values={"family_questions": ten},
        width=width,
    )
    tools = page.locator("[data-part]")
    has_count(tools, 10)
    last = page.get_by_role("button", name=f"Form part: “{words} 10?”")
    has_attribute(last, "title", f"Form part: “{words} 10?”")
    measured = page.evaluate(
        """() => ({
          wide: document.documentElement.scrollWidth - innerWidth,
          tall: Math.max(...[...document.querySelectorAll('[data-part]')]
            .map((node) => node.getBoundingClientRect().height)),
          out: [...document.querySelectorAll('.editor-tools button')].filter((node) =>
            node.getBoundingClientRect().right
              > node.closest('.editor-tools').getBoundingClientRect().right).length,
        })"""
    )
    assert measured["wide"] <= 0 and measured["tall"] <= 45 and measured["out"] == 0
    editor.pane.get_by_text("Two").last.scroll_into_view_if_needed()
    covers = page.locator(".editor-tools").evaluate(
        "(node) => node.getBoundingClientRect().bottom > 0"
    )
    assert covers == (width == 1366)
    assert editor.failures == []


def test_a_question_of_the_parishs_own_is_placed_by_its_words(page, component_origin):
    """Each question of the page has a tool and a picture of its own."""
    questions = asked(tick(1, "own_1"), choice(2, page="own_1"), tick(3, "census"))
    values = {"family_questions": questions}
    editor = opened(page, component_origin, LINES, slot="own_1", values=values)
    has_count(page.locator("[data-part]"), 2)
    has_count(page.locator("[data-editor-part-end]:visible"), 2)
    editor.caret("One")
    how = "Form part: “How do you come to Mass?”"
    page.get_by_role("button", name=how).click()
    placed = "<p>One</p><p>{{ part.question_2 }}</p><p> more</p><p>Two</p>"
    assert editor.stored() == placed
    visible(editor.pane.get_by_role("img", name=how))
    has_count(page.locator("[data-editor-part-end]:visible"), 1)
    assert editor.failures == []
