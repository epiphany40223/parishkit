"""The HTML content editor's tools change the text as they say (#3268).

In real browsers, on the real editor template: Bold, Italic, the two
headings and the two lists each switch on and off, over several paragraphs,
leave no empty or nested tag, never split a placeholder and never cost the
email its green button; Undo and Redo cover every tool, typing and a paste;
the Placeholder list offers what the text may hold and inserts it at the
caret; and the toolbar is one Tab stop with arrow keys. Every check reads the
HTML source the form posts, which ``Editor.stored`` also runs through the
server's sanitizer: it must already be what would be saved.
"""

import re

import pytest

from parishkit.stewardship.accounts.content_defaults import EMAILS, PAGES
from parishkit.stewardship.web.content import sanitize_html

from .editor_tool_helpers import (
    BUTTON,
    EMAIL,
    PATH,
    editor_html,
    open_editor,
    serve_preview,
)
from .waits import (
    available,
    greyed,
    has_attribute,
    has_count,
    hidden,
    recorded,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

LINES = "<p>One</p><p>Two</p><p>Three</p>"


def test_opening_and_choosing_words_never_rewrites_the_source(page, component_origin):
    """The source stays byte for byte until the text changes, even markup the
    browser would write otherwise, and a change undone, by Undo or by typing
    it back, restores exactly what was there."""
    html = '<p>One &amp; only</p>\n<ul>\n  <li>Two</li>\n</ul>\n<p><em>Three</em>"</p>'
    editor = open_editor(page, component_origin, html)
    assert editor.source() == html
    editor.select("One", "Two")
    editor.caret("only")
    editor.tool("Bold").focus()
    page.keyboard.press("ArrowRight")
    editor.keys("z")
    assert editor.source() == html
    editor.caret("only")
    editor.type("x")
    assert editor.source() != html
    page.keyboard.press("Backspace")
    assert editor.source() == html
    editor.select("One", "Three")
    editor.press("Heading")
    assert "<h2>" in editor.source()
    editor.press("Undo")
    assert editor.source() == html
    assert editor.failures == []


# Markup the sanitizer keeps that the editor itself would write otherwise.
ODD = [
    "<blockquote>Loose quote</blockquote><p>After</p>",
    "<blockquote>Intro<ul><li>a</li></ul>outro</blockquote>",
    "<ul><li><p>In item</p><p>Second</p></li><li>Plain</li></ul>",
    "<ul>\n  <li>One\n    <ol>\n      <li>In</li>\n    </ol>\n    tail\n  </li>\n</ul>",
    "Loose words <strong>bold</strong>\n\n<p>Then</p>",
    '<p><img src="{{ file.pic }}" alt="A &quot;pic&quot;" width="300"></p><p>x</p>',
    "<p>A&nbsp;&nbsp;B&nbsp;</p><p>&nbsp;</p><p>End</p>",
    "<p></p><p>One</p><p><br></p><p>Two</p>",
    "<p>One<br><br>Two<br></p><h2>Head<br>two</h2>",
    "<p><strong>a<strong>b</strong>c</strong> <em><em>x</em></em></p>",
    "<p>One  two\n   three</p>\n\n<p>\n  Four\n</p>",
    "<strong><p>In strong</p></strong>",
    "<li>orphan</li><p>x</p>",
    "<p>A <em>b</em><em>c</em> d <strong></strong>e</p>",
    "<ul><p>odd</p><li>x</li></ul>",
    "<ol><ol><li>x</li></ol></ol>",
]
# The caret in the middle of the text's middle words.
MIDDLE = """(pane) => {
  const walker = document.createTreeWalker(pane, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) {
    if (walker.currentNode.data.trim()) nodes.push(walker.currentNode);
  }
  const node = nodes[Math.floor(nodes.length / 2)];
  pane.focus();
  window.getSelection().collapse(node, Math.ceil(node.length / 2));
}"""


def test_every_text_comes_back_byte_for_byte(page, component_origin):
    """Opening a default text, or one with markup the editor would not write,
    changes nothing in its source. One letter typed in a default changes only
    that letter, and taken back, by Backspace or by Undo, it leaves the first
    source in every text."""
    defaults = [
        *[(text, {"kind": "page", "slot": slot}) for slot, text in PAGES.items()],
        *[
            (EMAILS[slot].html, {"slot": slot})
            for slot in ("initial", "reminder", "confirmation")
        ],
    ]
    # A default as a save stores it.
    defaults = [(sanitize_html(text), options) for text, options in defaults]
    for html, options in [*defaults, *[(text, {}) for text in ODD]]:
        page.unroute_all()
        editor = open_editor(page, component_origin, html, **options)
        assert editor.source() == html
        editor.pane.evaluate(MIDDLE)
        editor.type("\u00a4")
        typed = editor.stored()
        assert typed.count("\u00a4") == 1
        assert html in ODD or typed.replace("\u00a4", "") == html
        page.keyboard.press("Backspace")
        assert editor.source() == html
        editor.type("\u00a4")
        editor.press("Undo")
        assert editor.source() == html
        assert editor.failures == []


@pytest.mark.parametrize("empty", ["<p></p>", "<p><br></p>", "<p>&nbsp;</p>"])
def test_a_deleted_empty_line_is_a_change(page, component_origin, empty):
    """Families see the gap of the stored text, so Preview changes opens once it
    is deleted (#4400). Opened, typed in or undone, the text is as it was."""
    html = f"<p>One</p>{empty}{empty}<h2>Two</h2>"
    editor = open_editor(page, component_origin, html)
    preview = page.get_by_role("button", name="Preview changes")
    assert editor.source() == html
    greyed(preview)
    editor.caret("One")
    page.keyboard.press("Delete")
    has_count(editor.pane.locator("> *"), 3)
    assert editor.stored() == "<p>One</p><h2>Two</h2>"
    available(preview)
    editor.press("Undo")
    has_count(editor.pane.locator("> *"), 4)
    assert editor.source() == html
    greyed(preview)
    editor.caret("One")
    editor.type("x")
    available(preview)
    page.keyboard.press("Backspace")
    assert editor.source() == html
    greyed(preview)
    # A new empty line is still none of the text's.
    editor.caret("One")
    page.keyboard.press("Enter")
    has_count(editor.pane.locator("> *"), 5)
    assert editor.source() == html
    page.keyboard.press("Backspace")
    assert editor.source() == html
    greyed(preview)
    assert editor.failures == []


@pytest.mark.parametrize("keys", [("Delete", "Enter"), ("Enter", "Delete")])
def test_a_new_empty_line_elsewhere_hides_no_deleted_one(page, component_origin, keys):
    """One deleted above the heading and one added at the end, in either order,
    is still a change (#4400), as many as there are."""
    html = "<p>One</p><p></p><h2>Two</h2><p>End</p>"
    editor = open_editor(page, component_origin, html)
    preview = page.get_by_role("button", name="Preview changes")
    for key in keys:
        editor.caret("One" if key == "Delete" else "End")
        page.keyboard.press(key)
    has_count(editor.pane.locator("> *"), 4)
    assert editor.stored() == "<p>One</p><h2>Two</h2><p>End</p>"
    available(preview)
    editor.press("Undo")
    editor.press("Undo")
    assert editor.source() == html
    greyed(preview)
    assert editor.failures == []


@pytest.mark.parametrize(("name", "tag"), [("Bold", "strong"), ("Italic", "em")])
def test_a_mark_switches_on_and_off_over_several_paragraphs(
    page, component_origin, name, tag
):
    """Bold and Italic, on part of a word, across paragraphs and lists, and
    off again, leaving the text as it was."""
    html = "<p>One two</p><ul><li>Three</li><li>Four</li></ul><h2>Five</h2>"
    editor = open_editor(page, component_origin, html)
    editor.select("two", "Fi")
    editor.press(name)
    assert editor.stored() == (
        f"<p>One <{tag}>two</{tag}></p><ul><li><{tag}>Three</{tag}></li>"
        f"<li><{tag}>Four</{tag}></li></ul><h2><{tag}>Fi</{tag}>ve</h2>"
    )
    assert editor.pressed() == [name.lower()]
    assert editor.tool(name).get_attribute("aria-pressed") == "true"
    editor.press(name)
    assert editor.stored() == html
    assert editor.pressed() == []
    # Part of a marked run comes off alone, and goes back as one run.
    editor.select("One two")
    editor.press(name)
    editor.select("e t")
    editor.press(name)
    assert editor.stored().startswith(f"<p><{tag}>On</{tag}>e t<{tag}>wo</{tag}></p>")
    editor.press(name)
    assert editor.stored().startswith(f"<p><{tag}>One two</{tag}></p>")


def test_mixed_words_become_bold_before_they_stop_being_bold(page, component_origin):
    """A selection that is bold in part goes bold whole, then plain whole."""
    editor = open_editor(
        page, component_origin, "<p>One <strong>two</strong> three</p>"
    )
    editor.select("One two three")
    assert editor.pressed() == []
    editor.press("Bold")
    assert editor.stored() == "<p><strong>One two three</strong></p>"
    editor.press("Bold")
    assert editor.stored() == "<p>One two three</p>"


def test_bold_chosen_with_no_words_takes_what_is_typed_next(page, component_origin):
    """At a caret Bold and Italic show as on, take the next words typed, and
    come off again; moving the caret away forgets them."""
    editor = open_editor(page, component_origin, "<p>One</p><p>Two</p>")
    editor.caret("One")
    editor.press("Bold")
    assert editor.pressed() == ["bold"]
    editor.type(" big")
    editor.press("Bold")
    assert editor.pressed() == []
    editor.type(" small")
    assert editor.stored() == "<p>One<strong> big</strong> small</p><p>Two</p>"
    editor.press("Italic")
    editor.caret("Two")
    assert editor.pressed() == []
    editor.type("!")
    assert editor.stored().endswith("<p>Two!</p>")


def test_a_heading_changes_whole_lines_and_changes_them_back(page, component_origin):
    """Heading and Small heading act on the caret's line, or on every chosen
    line, never on part of one, and switch off to a paragraph."""
    editor = open_editor(page, component_origin, LINES)
    editor.caret("Tw")
    editor.press("Heading")
    assert editor.stored() == "<p>One</p><h2>Two</h2><p>Three</p>"
    assert editor.pressed() == ["h2"]
    editor.press("Small heading")
    assert editor.stored() == "<p>One</p><h3>Two</h3><p>Three</p>"
    assert editor.pressed() == ["h3"]
    editor.press("Small heading")
    assert editor.stored() == LINES
    editor.select("ne", "Th")
    editor.press("Heading")
    assert editor.stored() == "<h2>One</h2><h2>Two</h2><h2>Three</h2>"
    # The chosen words stay chosen, so a second choice acts on them too.
    editor.press("Heading")
    assert editor.stored() == LINES


@pytest.mark.parametrize(
    ("name", "tag", "other", "over"),
    [
        ("Bulleted list", "ul", "Numbered list", "ol"),
        ("Numbered list", "ol", "Bulleted list", "ul"),
    ],
)
def test_a_list_has_an_item_for_each_line_and_switches_off(
    page, component_origin, name, tag, other, over
):
    """Each chosen line is one item; the other list's tool changes its kind;
    a second press gives the paragraphs back; nothing nests."""
    editor = open_editor(page, component_origin, LINES)
    editor.select("One", "Three")
    editor.press(name)
    items = "<li>One</li><li>Two</li><li>Three</li>"
    assert editor.stored() == f"<{tag}>{items}</{tag}>"
    assert editor.pressed() == [tag]
    editor.press(other)
    assert editor.stored() == f"<{over}>{items}</{over}>"
    assert editor.pressed() == [over]
    editor.press(other)
    assert editor.stored() == LINES
    # One item out of the middle splits the list; back in, it is whole again.
    editor.select("One", "Three")
    editor.press(name)
    editor.caret("Two")
    editor.press(name)
    assert editor.stored() == (
        f"<{tag}><li>One</li></{tag}><p>Two</p><{tag}><li>Three</li></{tag}>"
    )
    editor.press(name)
    assert editor.stored() == f"<{tag}>{items}</{tag}>"


def test_lists_and_headings_take_each_other_s_place(page, component_origin):
    """A heading made in a list leaves it, and a list made of a heading is
    plain items, so a heading never stands inside a list item."""
    editor = open_editor(
        page, component_origin, "<ul><li>One</li><li>Two</li></ul><h2>Three</h2>"
    )
    editor.caret("Two")
    editor.press("Heading")
    assert editor.stored() == "<ul><li>One</li></ul><h2>Two</h2><h2>Three</h2>"
    editor.select("Two", "Three")
    editor.press("Bulleted list")
    assert editor.stored() == "<ul><li>One</li><li>Two</li><li>Three</li></ul>"


def test_a_list_inside_a_list_comes_apart_whole(page, component_origin):
    """The list tools on a nested item (from older content) lose no words."""
    html = "<ul><li>One<ul><li>Two</li><li>Three</li></ul></li><li>Four</li></ul>"
    editor = open_editor(page, component_origin, html)
    editor.caret("Two")
    editor.press("Bulleted list")
    stored = editor.stored()
    assert "<p>Two</p>" in stored and re.sub("<[^>]+>", " ", stored).split() == [
        "One",
        "Two",
        "Three",
        "Four",
    ]
    editor.press("Undo")
    assert editor.source() == html
    editor.select("One", "Four")
    editor.press("Bulleted list")
    assert editor.stored() == "<p>One</p><p>Two</p><p>Three</p><p>Four</p>"


def test_no_tool_splits_a_placeholder(page, component_origin):
    """Bold on part of a placeholder takes all of it."""
    editor = open_editor(page, component_origin, "<p>Dear {{ family_name }}:</p>")
    editor.select("ly_na")
    editor.press("Bold")
    assert editor.stored() == "<p>Dear <strong>{{ family_name }}</strong>:</p>"
    editor.caret("fam")
    editor.press("Placeholder")
    page.get_by_role("menuitem", name="Parish name").click()
    assert editor.stored() == (
        "<p>Dear <strong>{{ family_name }}{{ parish_name }}</strong>:</p>"
    )


def test_the_green_button_survives_every_tool(page, component_origin):
    """In the email's button the tools that would cost it its green are
    unavailable, still focusable, and say why (UI-R-013); over several
    paragraphs they change the others and leave it alone."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin)
    has_attribute(
        page.locator("[data-editor-button]"), "data-editor-button", "{{ family_url }}"
    )
    editor.caret("your ren")
    expect(editor.status).to_contain_text("green button")
    for name in ("Bold", "Italic", "Heading", "Small heading", "Bulleted list"):
        has_attribute(editor.tool(name), "aria-disabled", "true")
        described = editor.tool(name).get_attribute("aria-describedby")
        assert "green button" in page.locator(f"#{described}").text_content()
        editor.tool(name).click(force=True)
        assert editor.source() == EMAIL
    editor.keys("b")
    assert editor.source() == EMAIL
    # Outside it they are available again, and the reason goes.
    editor.select("Please", "Your")
    expect(editor.status).to_have_text("")
    for name in ("Bold", "Heading", "Bulleted list", "Numbered list"):
        assert editor.tool(name).get_attribute("aria-disabled") is None
        editor.press(name)
        assert BUTTON in editor.stored(), name
        editor.press("Undo")
        assert editor.source() == EMAIL


def test_words_typed_at_the_button_s_ends_stay_in_it(page, component_origin):
    """Typing at either end of the button, or over all its words, changes its
    words and keeps its link; Enter starts an ordinary paragraph."""
    editor = open_editor(page, component_origin)
    editor.caret("Begin your renewal")
    editor.type(" now")
    assert ">Begin your renewal now</a></strong></p>" in editor.stored()
    editor.caret("Begin", before=True)
    editor.type("Please ")
    assert ">Please Begin your renewal now</a></strong></p>" in editor.stored()
    editor.select("Please Begin your renewal now")
    editor.type("Answer")
    assert BUTTON.replace("Begin your renewal", "Answer") in editor.stored()
    page.keyboard.press("Enter")
    editor.type("Next")
    assert ">Answer</a></strong></p><p>Next</p><p>Your code" in editor.stored()
    assert page.locator("[data-editor-button]").count() == 1


def test_a_page_s_bold_link_is_a_button_too(page, component_origin):
    """As in an email (#3357), so Bold leaves it alone there as well."""
    editor = open_editor(page, component_origin, BUTTON, kind="page", slot="welcome")
    assert page.locator("[data-editor-button]").count() == 1
    editor.select("Begin your renewal")
    has_attribute(editor.tool("Bold"), "aria-disabled", "true")
    editor.keys("b")
    assert editor.source() == BUTTON


def test_part_of_a_bold_link_stays_one_link(page, component_origin):
    """Taking Bold off some of a link's words never makes it two links."""
    html = BUTTON.replace("<p>", "<p>Go: ")
    editor = open_editor(page, component_origin, html)
    editor.select("your")
    editor.press("Bold")
    assert editor.stored().count("<a ") == 1
    assert "<strong>Begin </strong>your<strong> renewal</strong></a>" in editor.stored()


def test_undo_and_redo_cover_typing_tools_and_a_paste(page, component_origin):
    """Each change comes off in turn, by the buttons and by the keys, with
    the tools' state and the source following; Undo and Redo say when there
    is nothing left."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin, LINES)
    steps = [editor.source()]

    def did(work):
        """Make one change and keep the source after it."""
        work()
        assert editor.source() != steps[-1]
        steps.append(editor.source())

    editor.caret("One")
    did(lambda: editor.type(" more"))
    editor.select("Two")
    did(lambda: editor.press("Bold"))
    did(lambda: editor.press("Numbered list"))
    editor.caret("Three")
    did(lambda: editor.paste(" and\n\nlast"))

    def add():
        """Insert a placeholder."""
        editor.press("Placeholder")
        page.get_by_role("menuitem", name="Family name").click()

    did(add)
    for expected in reversed(steps[:-1]):
        editor.press("Undo")
        assert editor.source() == expected
    has_attribute(editor.tool("Undo"), "aria-disabled", "true")
    editor.tool("Undo").click(force=True)
    expect(editor.status).to_have_text("Nothing to undo.")
    for expected in steps[1:]:
        editor.keys("Shift+z")
        assert editor.source() == expected
    has_attribute(editor.tool("Redo"), "aria-disabled", "true")
    editor.keys("z")
    editor.keys("z")
    assert editor.source() == steps[-3]
    # A new change after an undo starts from there.
    editor.caret("One more")
    editor.type("!")
    has_attribute(editor.tool("Redo"), "aria-disabled", "true")
    assert editor.failures == []


def test_the_shortcuts_people_know(page, component_origin):
    """Ctrl or Command with B, I, Shift+8 and Shift+7; U does nothing, since
    the content has no underline."""
    editor = open_editor(page, component_origin, LINES)
    editor.select("One")
    editor.keys("b")
    editor.keys("i")
    assert editor.stored().startswith("<p><em><strong>One</strong></em></p>") or (
        editor.stored().startswith("<p><strong><em>One</em></strong></p>")
    )
    editor.keys("b")
    editor.keys("i")
    assert editor.source() == LINES
    editor.keys("u")
    assert editor.source() == LINES and page.locator("u").count() == 0
    # Nor is the key left to the browser, whose own use of it may be another
    # (Firefox on Windows and Linux opens the page's source).
    left = """(pane) => {
      const apple = /Mac|iPhone|iPad/.test(navigator.platform);
      return pane.dispatchEvent(new KeyboardEvent('keydown',
        {key: 'u', metaKey: apple, ctrlKey: !apple, bubbles: true, cancelable: true}));
    }"""
    assert editor.pane.evaluate(left) is False
    editor.keys("Shift+Digit8")
    assert editor.stored().startswith("<ul><li>One</li></ul>")
    editor.keys("Shift+Digit7")
    assert editor.stored().startswith("<ol><li>One</li></ol>")
    shortcut = editor.tool("Bold").get_attribute("aria-keyshortcuts")
    assert shortcut in ("Meta+B", "Control+B")


def test_the_toolbar_is_one_tab_stop_with_arrow_keys(page, component_origin):
    """Tab reaches one tool, the arrows, Home and End move between them, and
    a tool chosen from the keyboard acts on the words chosen before."""
    editor = open_editor(page, component_origin, LINES)
    focused = (
        "() => document.activeElement.dataset.editorTool || document.activeElement.id"
    )
    stops = page.locator('[data-editor-tool][tabindex="0"]')
    assert stops.count() == 1
    editor.select("Two")
    editor.tool("Bold").focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate(focused) == "italic"
    assert stops.count() == 1
    page.keyboard.press("End")
    assert page.evaluate(focused) == "redo"
    page.keyboard.press("ArrowRight")
    assert page.evaluate(focused) == "bold"
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("Home")
    page.keyboard.press("Enter")
    assert editor.stored() == "<p>One</p><p><strong>Two</strong></p><p>Three</p>"
    # Back in the text, its words still chosen; the text is the next stop.
    assert page.evaluate(focused) == "content-editor-pane"
    assert editor.selected() == "Two"


def test_a_key_on_another_control_is_not_the_text_s(page, component_origin):
    """Once a button was pressed with the pointer, WebKit keeps the caret in
    the text as a tool, an entry of the Placeholder list or the next Tab stop
    takes the focus, and sends the text what is typed there (#4499). Back in
    the text, by a tool, by a click or by Shift+Tab, the first letter counts."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin, LINES)
    bold = editor.tool("Bold")

    def ignored(control):
        for key in ("z", "Backspace", "Delete"):
            page.keyboard.press(key)
            expect(control).to_be_focused()
            assert editor.source() == LINES, key
        assert editor.pane.inner_text().split() == ["One", "Two", "Three"]

    # The pointer press without which WebKit drops the caret with the focus.
    editor.press("Bold")
    editor.press("Bold")
    editor.caret("Two")
    bold.focus()
    ignored(bold)
    # Chosen words are as safe as a caret, and the tool still has its place.
    editor.select("Two")
    bold.focus()
    ignored(bold)
    page.keyboard.press("Enter")
    assert editor.stored() == "<p>One</p><p><strong>Two</strong></p><p>Three</p>"
    editor.type("Too")
    assert editor.stored() == "<p>One</p><p><strong>Too</strong></p><p>Three</p>"
    # Every letter may be a change of its own on a slow machine; an Undo more
    # than there are does nothing.
    for _ in range(4):
        editor.keys("z")
    assert editor.source() == LINES
    # No entry begins with z, so the letter moves nothing.
    editor.caret("Two")
    editor.tool("Placeholder").focus()
    page.keyboard.press("Enter")
    ignored(page.get_by_role("menuitem").first)
    page.keyboard.press("Escape")
    ignored(editor.tool("Placeholder"))
    # Tab on from the text, and back.
    editor.caret("Two")
    page.keyboard.press("Tab")
    ignored(page.locator("summary:focus"))
    page.keyboard.press("Shift+Tab")
    expect(editor.pane).to_be_focused()
    editor.type("q")
    assert "q" in editor.source()
    editor.pane.locator("p").last.click()
    editor.type("x")
    assert "x" in editor.source()
    assert editor.failures == []


@pytest.mark.parametrize("way", ["greyed button", "text still updating"])
def test_a_click_that_focuses_the_page_s_frame_stops_no_typing(
    page, component_origin, way
):
    """A click on what can't take the focus gives it to ``<main>``, which
    holds the text and is no control (#4499). WebKit still types at the caret
    then, and must go on doing so; the other engines never did."""
    editor = open_editor(page, component_origin, LINES)
    if way == "greyed button":
        editor.caret("Two")
        preview = page.get_by_role("button", name="Preview changes")
        assert preview.is_disabled()
        preview.scroll_into_view_if_needed()
        box = preview.bounding_box()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    else:
        held = []
        page.route("**/admin/content/plain-text", lambda route: held.append(route))
        page.locator("[data-html-source] > summary").click()
        page.locator('textarea[name="html"]').fill(LINES + "<p>Four</p>")
        recorded(page, held, 1)
        editor.pane.click()
        serve_preview(held[0])
        has_attribute(editor.pane, "contenteditable", "true")
    assert page.evaluate("() => document.activeElement.id") == "main"
    editor.type("q")
    if page.context.browser.browser_type.name == "webkit":
        assert "q" in editor.source()
    editor.pane.locator("p").last.click()
    editor.type("x")
    assert "x" in editor.source()
    assert editor.failures == []


def test_the_placeholder_list_inserts_at_the_caret(page, component_origin):
    """The list opens from the keyboard, moves with the arrows and letters,
    closes on Escape back to its button, and inserts where the caret was."""
    from playwright.sync_api import expect

    editor = open_editor(page, component_origin, LINES)
    editor.caret("Two")
    menu = page.get_by_role("menu", name="Insert a placeholder")
    hidden(menu)
    editor.tool("Placeholder").focus()
    page.keyboard.press("Enter")
    visible(menu)
    has_attribute(editor.tool("Placeholder"), "aria-expanded", "true")
    expect(page.get_by_role("menuitem").first).to_be_focused()
    page.keyboard.press("Escape")
    hidden(menu)
    expect(editor.tool("Placeholder")).to_be_focused()
    page.keyboard.press("Enter")
    page.keyboard.press("p")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    expect(page.get_by_role("menuitem", name="Parish name")).to_be_focused()
    page.keyboard.press("Enter")
    assert editor.stored() == "<p>One</p><p>Two{{ parish_name }}</p><p>Three</p>"
    expect(editor.status).to_have_text("Parish name inserted.")
    editor.type("!")
    assert "{{ parish_name }}!" in editor.stored()
    # Over chosen words it takes their place.
    editor.select("Three")
    editor.press("Placeholder")
    page.get_by_role("menuitem", name="Campaign name").click()
    assert editor.stored().endswith("<p>{{ campaign_name }}</p>")
    assert editor.failures == []


def test_the_button_to_the_form_can_be_put_back(page, component_origin):
    """The list puts the Family's link back as the green button, on a line
    of its own, its words chosen to be typed over."""
    editor = open_editor(page, component_origin, "<p>One</p><ul><li>Two</li></ul>")
    editor.caret("Two")
    editor.press("Placeholder")
    page.get_by_role("menuitem", name="Button to the Family's form").click()
    assert editor.selected() == "Open your household’s form"
    editor.type("Begin your renewal")
    assert editor.stored() == "<p>One</p><ul><li>Two</li></ul>" + BUTTON
    assert page.locator("[data-editor-button]").count() == 1


@pytest.mark.parametrize(
    ("options", "offered", "missing"),
    [
        ({}, ["Family's code", "Families who have responded"], []),
        (
            {"slot": "confirmation"},
            ["Family name", "Sign-in page address"],
            ["Family's code", "Button to the", "Families who have responded"],
        ),
        (
            {"kind": "page", "slot": "welcome"},
            ["Family name", "Parish name", "Commitment period"],
            ["Family's code", "Family's link", "Sign-in page", "Button to the"],
        ),
        (
            {"kind": "page", "slot": "pre_start"},
            ["Parish name", "First day"],
            ["Family name", "Heads of household", "Commitment period"],
        ),
    ],
)
def test_the_list_offers_only_what_the_text_may_hold(
    page, component_origin, options, offered, missing
):
    """Each text's own placeholders, in plain words, each with an example."""
    editor = open_editor(page, component_origin, LINES, **options)
    editor.press("Placeholder")
    menu = page.get_by_role("menu", name="Insert a placeholder")
    words = menu.inner_text()
    assert all(name in words for name in offered)
    assert not any(name in words for name in missing)
    assert "{{" not in words


def test_a_paste_keeps_its_lines_and_never_its_markup(page, component_origin):
    """Blank lines make paragraphs (items, in a list), single ones line
    breaks, and markup stays words; pasted in the button it is one line."""
    editor = open_editor(page, component_origin, EMAIL)
    editor.select("answer")
    editor.paste("one\ntwo\n\n<b>three</b>\n\nfour")
    assert (
        "<p>Please one<br>two</p><p>&lt;b&gt;three&lt;/b&gt;</p><p>four soon.</p>"
        in editor.stored()
    )
    editor.press("Undo")
    assert editor.source() == EMAIL
    editor.caret("Begin")
    editor.paste(" or\n\nend")
    assert ">Begin or end your renewal</a></strong></p>" in editor.stored()
    editor.caret("Please answer soon.")
    editor.press("Bulleted list")
    editor.paste("\n\nnext")
    assert "<li>Please answer soon.next</li>" in editor.stored()
    editor.paste(" a\n\nb")
    assert "<li>Please answer soon.next a</li><li>b</li>" in editor.stored()


def test_typing_stays_the_content_s_own_tags(page, component_origin):
    """Enter, Backspace and typing over everything, which each browser writes
    in its own way, leave only clean paragraphs, headings and lists."""
    editor = open_editor(page, component_origin, "<h2>Title</h2><p>One</p>")
    editor.caret("Title")
    page.keyboard.press("Enter")
    editor.type("Under it")
    assert editor.stored() == "<h2>Title</h2><p>Under it</p><p>One</p>"
    # Joining a paragraph to a heading adds no <span style>.
    editor.caret("Under", before=True)
    page.keyboard.press("Backspace")
    assert editor.stored() == "<h2>TitleUnder it</h2><p>One</p>"
    assert page.locator("[data-content-editor] :is(span, font, [style])").count() == 0
    editor.caret("One")
    page.keyboard.press("Enter")
    editor.press("Bulleted list")
    editor.type("a")
    page.keyboard.press("Enter")
    editor.type("b")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    editor.type("after")
    assert editor.stored().endswith(
        "<p>One</p><ul><li>a</li><li>b</li></ul><p>after</p>"
    )
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.press("Backspace")
    assert editor.source() == ""
    editor.type("Anew")
    assert re.fullmatch(r"<(p|h2)>Anew</\1>", editor.stored())
    assert editor.failures == []


def test_an_edited_source_redraws_the_text_and_undo_goes_back(page, component_origin):
    """After an HTML source edit the tools work on the new text, and Undo
    takes both back to what they were."""
    editor = open_editor(page, component_origin, LINES)
    page.locator("[data-html-source] > summary").click()
    page.locator('textarea[name="html"]').fill("<p>New <b>words</b></p>")
    has_attribute(editor.tool("Bold"), "aria-disabled", "true")
    has_attribute(page.locator("[data-visual-content]"), "aria-busy", "false")
    assert editor.source() == "<p>New <b>words</b></p>"
    editor.select("New words")
    editor.press("Bold")
    assert editor.stored() == "<p><strong>New words</strong></p>"
    editor.press("Undo")
    editor.press("Undo")
    assert editor.source() == LINES and editor.pane.inner_text().split() == [
        "One",
        "Two",
        "Three",
    ]


def test_the_editor_page_serves_no_other_sheet(page, component_origin):
    """``editor_html`` draws what ``open_editor`` serves, at one address."""
    open_editor(page, component_origin, body=editor_html(LINES))
    assert page.url.endswith(PATH)


def test_a_script_error_is_named(page, component_origin):
    """A test that fails because the editor's script did says what it said."""

    def broken(route):
        """The editor's script, failing at its end."""
        answer = route.fetch()
        more = "\nthrow new Error('named in the failure');"
        route.fulfill(response=answer, body=answer.text() + more)

    page.route("**/content-editor-v1.js", broken)
    with pytest.raises(AssertionError, match="named in the failure"):
        open_editor(page, component_origin, LINES)
