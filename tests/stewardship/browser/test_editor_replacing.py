"""Replacing chosen words in the HTML content editor, every way there is (#3268).

Typing, a paste, a placeholder, Enter, Shift+Enter, deleting and an input
method all put their words where the chosen ones began, whatever lines and
tags the choice crossed, and what is on screen is always what is stored.
Three things hold in each: the next paragraph never takes the new words; the
green button keeps its link however its words are retyped; and a placeholder
is never left in pieces. ``test_a_random_walk...`` does all of it in a random
order with a fixed seed.
"""

import random
import re

import pytest

from parishkit.stewardship.web.content import sanitize_html

from .editor_tool_helpers import BUTTON, EMAIL, Editor, open_editor
from .waits import eventually, has_attribute

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

FOUR = "<p>One one</p><p>Two two</p><p>Three three</p><p>Four four</p>"
NESTED = (
    "<ul><li>One<ul><li>Two</li><li>Three</li></ul></li><li>Four</li></ul><p>End</p>"
)
FAMILY = "{{ family_name }}"


def insert(editor, name="Parish name"):
    """Choose an entry of the Placeholder list."""
    editor.press("Placeholder")
    editor.page.get_by_role("menuitem", name=name).click()


def button(words):
    """The green button reading ``words``."""
    return BUTTON.replace("Begin your renewal", words)


WAYS = {
    "type": (lambda editor: editor.type("XX"), "XX"),
    "paste": (lambda editor: editor.paste("XX"), "XX"),
    "placeholder": (insert, "{{ parish_name }}"),
    "break": (lambda editor: editor.page.keyboard.press("Shift+Enter"), "<br>"),
    "enter": (lambda editor: editor.page.keyboard.press("Enter"), None),
    "delete": (lambda editor: editor.page.keyboard.press("Backspace"), ""),
}


@pytest.mark.parametrize("way", WAYS)
def test_words_go_where_the_chosen_ones_began(page, component_origin, way):
    """Over a choice that crosses paragraphs, list items or a nested list, the
    new words stand at its start, joined to what is left of its last line."""
    act, words = WAYS[way]
    cases = [
        (FOUR, "e one", "Thr", "<p>On", "ee three</p><p>Four four</p>", "p"),
        (
            "<ul><li>a1</li><li>b2</li><li>c3</li></ul><p>End</p>",
            "1",
            "b",
            "<ul><li>a",
            "2</li><li>c3</li></ul><p>End</p>",
            "li",
        ),
        (
            NESTED,
            "wo",
            "Th",
            "<ul><li>One<ul><li>T",
            "ree</li></ul></li><li>Four</li></ul><p>End</p>",
            "li",
        ),
        # From an item into the list inside it, and out to the item after.
        (
            NESTED,
            "ne",
            "Tw",
            "<ul><li>O",
            "o<ul><li>Three</li></ul></li><li>Four</li></ul><p>End</p>",
            "li",
        ),
        (
            NESTED,
            "hree",
            "Fo",
            "<ul><li>One<ul><li>Two</li><li>T",
            "ur</li></ul></li></ul><p>End</p>",
            "li",
        ),
        # Out of a heading's bold words and into a quote: they stay bold.
        (
            "<h2>Head <strong>bold</strong></h2>"
            "<blockquote><p>In quote</p></blockquote>",
            "ld",
            "In ",
            "<h2>Head <strong>bo",
            "</strong>quote</h2>",
            "h2",
        ),
    ]
    for html, start, end, before, after, tag in cases:
        editor = open_editor(page, component_origin, html)
        editor.select(start, end)
        act(editor)
        source = editor.stored()
        if words is None:
            # Each half keeps its own line, and nothing is lost.
            halves = [re.sub("<[^>]+>", "", part) for part in (before, after)]
            assert re.sub("<[^>]+>", "", source) == "".join(halves), html
            assert f"</{tag}><{tag}>" in re.sub("</?(strong|em)>", "", source), html
        else:
            assert source == before + words + after, html
        editor.press("Undo")
        assert editor.source() == html
        assert editor.failures == []


@pytest.mark.parametrize("way", WAYS)
def test_a_triple_click_replaces_that_paragraph_alone(page, component_origin, way):
    """A triple click chooses up to the next paragraph's start in Chromium and
    WebKit, and the paragraph's own tags in Firefox. Either way its words are
    replaced and the next line, here the button, is not touched."""
    act, words = WAYS[way]
    for index, old in ((1, "Please answer soon."), (2, "Thank you for giving.")):
        editor = open_editor(page, component_origin)
        editor.pane.locator("p").nth(index).click(click_count=3)
        act(editor)
        source = editor.stored()
        left = "" if way in ("enter", "break", "delete") else f"<p>{words}</p>"
        assert source == EMAIL.replace(f"<p>{old}</p>", left), old
        # The caret is in that line, so more words go there.
        editor.type("Z")
        assert "Z</p>" in editor.stored() and BUTTON in editor.stored()
        assert editor.failures == []


def test_two_paragraphs_pasted_over_two_stay_two(page, component_origin):
    """The last pasted paragraph never joins the one after the choice."""
    editor = open_editor(page, component_origin, FOUR)
    editor.select("Two two", "Three three")
    editor.paste("New A\n\nNew B")
    assert editor.stored() == ("<p>One one</p><p>New A</p><p>New B</p><p>Four four</p>")
    page.keyboard.press("ControlOrMeta+a")
    editor.paste("All\n\nnew")
    assert editor.stored() == "<p>All</p><p>new</p>"


def test_a_paste_takes_the_bold_and_the_link_it_lands_in(page, component_origin):
    """Pasted in the middle of bold words or a link it is part of them, as
    typed words are: one link stays one."""
    html = (
        '<p><strong>One two</strong> <a href="https://example.org/"'
        ' rel="noopener noreferrer">the link</a></p>'
    )
    editor = open_editor(page, component_origin, html)
    editor.caret("One")
    editor.paste(" big")
    editor.caret("the")
    editor.paste(" new")
    assert editor.stored() == html.replace("One", "One big").replace("the", "the new")


@pytest.mark.parametrize(
    "clear",
    [
        lambda editor: None,
        lambda editor: editor.page.keyboard.press("Backspace"),
        lambda editor: editor.page.keyboard.press("Delete"),
        lambda editor: editor.keys("x"),
        lambda editor: [
            editor.caret("Begin your renewal"),
            *[editor.page.keyboard.press("Backspace") for _ in "Begin your renewal"],
        ],
    ],
    ids=["over", "backspace", "delete", "cut", "letters"],
)
@pytest.mark.parametrize("again", ["type", "paste", "placeholder"])
def test_the_button_s_words_can_be_retyped_any_way(
    page, component_origin, clear, again
):
    """All its words gone, by any key, the button and its link stay for the
    next words; while it is empty nothing is stored for it, and Must include
    says so."""
    act, words = WAYS[again]
    editor = open_editor(page, component_origin)
    editor.select("Begin your renewal")
    clear(editor)
    if editor.source() != EMAIL:
        assert editor.stored() == EMAIL.replace(BUTTON, "")
        assert page.locator("[data-editor-button]").count() == 1
    act(editor)
    assert editor.stored() == EMAIL.replace(BUTTON, button(words))
    # Elsewhere and back again, its first and last words retyped too.
    editor.caret("Your code")
    editor.select(words)
    page.keyboard.press("Backspace")
    editor.caret("Your code")
    editor.type("!")
    editor.pane.locator("[data-editor-button] a").click()
    editor.type("Back")
    assert button("Back") in editor.stored()
    assert editor.failures == []


def test_a_triple_click_in_the_button_chooses_its_words(page, component_origin):
    """Firefox chooses the whole paragraph, its link included."""
    for act, words in (WAYS["type"], WAYS["paste"]):
        editor = open_editor(page, component_origin)
        editor.pane.locator("[data-editor-button] a").click(click_count=3)
        act(editor)
        assert editor.stored() == EMAIL.replace(BUTTON, button(words))


def test_the_button_never_joins_another_line(page, component_origin):
    """Backspace at its start, Delete before it, and a choice that ends or
    begins inside it leave it a line of its own with its own words. A blank
    line beside it goes. Delete once it is empty takes it away."""
    editor = open_editor(page, component_origin)
    editor.caret("for giving.")
    page.keyboard.press("Delete")
    editor.caret("Begin", before=True)
    page.keyboard.press("Backspace")
    editor.caret("renewal")
    page.keyboard.press("Delete")
    editor.caret("Your", before=True)
    page.keyboard.press("Backspace")
    assert editor.source() == EMAIL
    editor.select("giving.", "Begin ")
    editor.type("Q")
    assert "<p>Thank you for Q</p>" + button("your renewal") in editor.stored()
    editor.press("Undo")
    assert editor.source() == EMAIL
    editor.select("renewal", "Your ")
    editor.type("Q")
    assert button("Begin your Q") + "<p>code: " in editor.stored()
    editor.press("Undo")
    editor.caret("giving.")
    page.keyboard.press("Enter")
    editor.caret("Begin", before=True)
    page.keyboard.press("Backspace")
    editor.type("Please ")
    assert editor.pane.locator("> p").count() == 5
    assert "giving.</p>" + button("Please Begin your renewal") in editor.stored()
    editor.select("Please Begin your renewal")
    page.keyboard.press("Backspace")
    page.keyboard.press("Backspace")
    assert page.locator("[data-editor-button]").count() == 0
    editor.type("Plain")
    assert "<p>Plain</p>" in editor.stored() and "<a " not in editor.stored()


def test_joining_two_lines_loses_nothing(page, component_origin):
    """Delete at a line's end and Backspace at the next one's start join them
    with every word and its bold (Firefox drops bold words when it joins a
    heading to a paragraph); a blank line between is what goes first."""
    html = "<p>One</p><h2>Two <strong>bold</strong></h2><ul><li>Item</li></ul>"
    joined = "<p>OneTwo <strong>bold</strong></p><ul><li>Item</li></ul>"
    for words, before, key in (("One", False, "Delete"), ("Two", True, "Backspace")):
        editor = open_editor(page, component_origin, html)
        editor.caret(words, before=before)
        page.keyboard.press(key)
        assert editor.stored() == joined
        editor.type("&")
        assert "One&amp;Two" in editor.stored()
    editor = open_editor(page, component_origin, html)
    editor.caret("One")
    page.keyboard.press("Enter")
    page.keyboard.press("Delete")
    editor.type("&")
    assert editor.stored() == html.replace("Two", "&amp;Two")
    editor.caret("Item", before=True)
    page.keyboard.press("Backspace")
    assert editor.stored() == "<p>One</p><h2>&amp;Two <strong>bold</strong>Item</h2>"


def test_what_is_typed_after_a_removal_is_like_what_went(page, component_origin):
    """Bold words deleted whole, and Enter after bold words, leave Bold on for
    the next ones. A row emptied at a line's end stays a row, and a blank
    line's own closing break goes as it gets words."""
    editor = open_editor(page, component_origin, "<p>One <strong>two</strong></p>")
    editor.select("two")
    page.keyboard.press("Backspace")
    assert editor.stored() == "<p>One </p>"
    assert editor.pressed() == ["bold"]
    editor.type("x")
    assert editor.stored() == "<p>One <strong>x</strong></p>"
    page.keyboard.press("Enter")
    editor.type("y")
    assert editor.stored().endswith("</p><p><strong>y</strong></p>")
    editor = open_editor(page, component_origin, "<p>One<br>two</p>")
    editor.select("two")
    page.keyboard.press("Backspace")
    assert editor.pane.locator("br").count() == 2
    editor.type("x")
    assert editor.stored() == "<p>One<br>x</p>"
    page.keyboard.press("Enter")
    editor.paste("y")
    assert editor.pane.locator("p").last.inner_html() == "y"


def test_a_text_the_browser_left_in_pieces(page, component_origin):
    """A browser may hold one run of words as several; they count as one."""
    editor = open_editor(page, component_origin, FOUR)
    editor.pane.evaluate(
        """(pane) => {
          const word = pane.children[1].firstChild;
          word.splitText(2);
          word.splitText(1);
        }"""
    )
    editor.select("o two", "Three")
    editor.paste("X")
    assert editor.stored() == FOUR.replace("o two</p><p>Three", "X")


def test_everything_chosen_takes_the_button_too(page, component_origin):
    """A choice of the whole button and other lines replaces them all: the new
    words are an ordinary paragraph, not the button's."""
    for html in (EMAIL, BUTTON + "<p>Two</p>"):
        editor = open_editor(page, component_origin, html)
        editor.pane.click()
        page.keyboard.press("ControlOrMeta+a")
        editor.paste("New\n\ntext")
        assert editor.stored() == "<p>New</p><p>text</p>"


def test_enter_over_the_button_s_words_keeps_them(page, component_origin):
    """Enter after inserting the button, whose words are then chosen, goes on
    below it; Shift+Enter there changes nothing, on screen either."""
    editor = open_editor(page, component_origin)
    editor.select("your renewal")
    page.keyboard.press("Shift+Enter")
    assert editor.source() == EMAIL
    assert "Begin your renewal" in editor.pane.inner_text()
    has_attribute(editor.tool("Undo"), "aria-disabled", "true")
    page.keyboard.press("Enter")
    editor.type("Next")
    assert BUTTON + "<p>Next</p>" in editor.stored()


# An input method's own events, for the engines Playwright can't make it in.
COMPOSE = """(pane, words) => {
  const send = (type, data) => pane.dispatchEvent(
    new CompositionEvent(type, {bubbles: true, data}));
  send('compositionstart', window.getSelection().toString());
  document.execCommand('insertText', false, words);
  send('compositionend', words);
}"""


def compose(editor, words):
    """Write ``words`` with an input method, as a phone's keyboard does."""
    page = editor.page
    if page.context.browser.browser_type.name != "chromium":
        editor.pane.evaluate(COMPOSE, words)
        return
    session = page.context.new_cdp_session(page)
    for end in range(1, len(words) + 1):
        session.send(
            "Input.imeSetComposition",
            {"text": words[:end], "selectionStart": end, "selectionEnd": end},
        )
        # What is being written is stored as it is written.
        assert words[:end] in editor.source()
    session.send("Input.insertText", {"text": words})
    session.detach()


def test_an_input_method_writes_like_any_typing(page, component_origin):
    """Over all the button's words, at its end, over a triple click before it,
    over two paragraphs and with Bold chosen; Undo takes each back whole."""
    from playwright.sync_api import expect

    def check(choose, expected):
        """Choose a place, write there, and undo it."""
        editor = open_editor(page, component_origin)
        choose(editor)
        compose(editor, "Neu")
        assert editor.stored() == expected
        expect(editor.tool("Undo")).not_to_have_attribute("aria-disabled", "true")
        editor.press("Undo")
        assert editor.source() == EMAIL
        assert editor.failures == []

    check(
        lambda editor: editor.select("Begin your renewal"),
        EMAIL.replace(BUTTON, button("Neu")),
    )
    check(
        lambda editor: editor.caret("Begin your renewal"),
        EMAIL.replace(BUTTON, button("Begin your renewalNeu")),
    )
    check(
        lambda editor: editor.pane.locator("p").nth(2).click(click_count=3),
        EMAIL.replace("Thank you for giving.", "Neu"),
    )
    check(
        lambda editor: editor.select("answer soon.", "Thank you"),
        EMAIL.replace("answer soon.</p><p>Thank you", "Neu"),
    )

    def bold(editor):
        """Bold for what is typed next."""
        editor.caret("soon.")
        editor.press("Bold")

    check(bold, EMAIL.replace("soon.", "soon.<strong>Neu</strong>"))
    # After a blank line's closing <br>, where Chromium by itself writes the
    # first letter twice.
    editor = open_editor(page, component_origin, "<p>One</p>")
    editor.caret("One")
    page.keyboard.press("Enter")
    editor.pane.evaluate("(pane) => getSelection().collapse(pane.lastChild, 1)")
    compose(editor, "Neu")
    assert editor.stored() == "<p>One</p><p>Neu</p>"
    # The button just inserted, its words chosen, is the first thing a phone
    # types over.
    editor = open_editor(page, component_origin, "<p>One</p>")
    editor.caret("One")
    insert(editor, "Button to the")
    compose(editor, "Begin")
    assert editor.stored() == "<p>One</p>" + button("Begin")


def family_link(words):
    """A link with the Family's own address, in a sentence."""
    return f'<a href="{{{{ family_url }}}}" rel="noopener noreferrer">{words}</a>'


LINKED = f"<p>Please {family_link('begin here')} today</p>"
# Words chosen in LINKED (from, to), what is written there, and the link's words
# and the words after it then. Two words written are both the link's.
RETYPED = [
    ("begin here", "begin here", "Start now", "Start now", " today"),
    ("here", "here", "right now", "begin right now", " today"),
    ("begin", "begin", "Start", "Start here", " today"),
    ("here", "today", "now", "begin now", ""),
]


@pytest.mark.parametrize("how", ["type", "compose", "delete"])
def test_a_link_s_words_keep_the_link_retyped(page, component_origin, how):
    """Every letter written over a link's words is the link's, not only the
    first, whether typed, written word by word by an input method, or typed
    once the link's last or first word was deleted. Must include says the
    Family's link is there only with them in it."""
    need = page.locator("[data-editor-need=family_url]")
    for start, end, words, linked, rest in RETYPED:
        expected = f"<p>Please {family_link(linked)}{rest}</p>"
        if how == "delete" and start == end == "begin here":
            continue
        editor = open_editor(page, component_origin, LINKED)
        editor.select(start, end)
        if how == "compose":
            first, *more = words.split()
            compose(editor, first)
            for word in more:
                editor.type(" ")
                compose(editor, word)
        else:
            if how == "delete":
                page.keyboard.press("Backspace")
            editor.type(words)
        assert editor.stored() == expected, (start, end)
        assert need.get_attribute("data-missing") is None
        # Once the caret moves, what is typed elsewhere is not the link's.
        editor.caret("Please")
        editor.type("!!")
        assert editor.stored() == expected.replace("Please", "Please!!")
        for _ in range(12):
            if editor.source() != LINKED:
                editor.press("Undo")
        assert editor.source() == LINKED
        assert editor.failures == []


def test_a_link_s_letters_corrected_stay_in_it(page, component_origin):
    """Backspace takes the link's last letters and the next ones are the
    link's again; Backspace up to the link from the words after it is not."""
    editor = open_editor(page, component_origin, LINKED)
    editor.caret("here")
    for key in ("Backspace", "Backspace"):
        page.keyboard.press(key)
    editor.type("at")
    assert editor.stored() == LINKED.replace("here", "heat")
    # A new line ends the link.
    for key, between in (("Enter", "</p><p>"), ("Shift+Enter", "<br>")):
        editor = open_editor(page, component_origin, f"<p>{family_link('here')}</p>")
        editor.select("here")
        editor.type("now")
        page.keyboard.press(key)
        editor.type("Next")
        assert editor.stored() == f"<p>{family_link('now')}{between}Next</p>"
    editor = open_editor(page, component_origin, LINKED.replace(" today", "X"))
    editor.caret("X")
    page.keyboard.press("Backspace")
    editor.type(" and")
    assert editor.stored() == LINKED.replace("today", "and")


def test_a_link_with_bold_or_in_a_heading_keeps_its_words(page, component_origin):
    """The whole of a heading's link, and a link's bold last word, are retyped
    in it; one word of a page's other link too."""
    cases = [
        (f"<h2>{family_link('Begin it')}</h2>", "Begin it", "Go on"),
        (
            f"<p>{family_link('begin <strong>here</strong>')} x</p>",
            "here",
            "now",
        ),
        (
            f"<p>See <strong>{family_link('begin here')}</strong> x</p>",
            "here",
            "now",
        ),
        ('<p><a href="https://example.org/" rel="noopener noreferrer">Give</a></p>',
         "Give", "Share"),
    ]  # fmt: skip
    for write in (Editor.type, compose):
        for html, words, again in cases:
            editor = open_editor(page, component_origin, html)
            editor.select(words)
            write(editor, again)
            assert editor.stored() == html.replace(words, again)
            assert editor.failures == []


# A keyboard's suggestion put in place of the word the caret is after, for
# the engines Playwright can't make an input method in.
SUGGEST = """(pane, [old, words]) => {
  const send = (type, data) => pane.dispatchEvent(
    new CompositionEvent(type, {bubbles: true, data}));
  send('compositionstart', old);
  const selection = getSelection();
  const {focusNode: node, focusOffset: end} = selection;
  selection.setBaseAndExtent(node, end - old.length, node, end);
  document.execCommand('insertText', false, words);
  send('compositionend', words);
}"""


def suggest(editor, old, words):
    """Replace the word before the caret as a phone's suggestion does: the
    input method takes the written word back and writes another."""
    page = editor.page
    if page.context.browser.browser_type.name != "chromium":
        editor.pane.evaluate(SUGGEST, [old, words])
        return
    at = editor.pane.evaluate("(pane, old) => pane.innerText.indexOf(old)", old)
    session = page.context.new_cdp_session(page)
    session.send(
        "Input.imeSetComposition",
        {
            "text": words,
            "selectionStart": len(words),
            "selectionEnd": len(words),
            "replacementStart": at,
            "replacementEnd": at + len(old),
        },
    )
    session.send("Input.insertText", {"text": words})
    session.detach()


def test_a_keyboard_s_suggestion_stays_in_the_link(page, component_origin):
    """A phone's suggestion over the link's last word, or over all of it, is
    the link's, as is the word after it. A browser may write only the letters
    that differ ("hers"), or that are new ("hereby"). A word written after the
    link, where the caret was put, is not the link's."""
    for old, new in (
        ("here", "now"),
        ("here", "hers"),
        ("here", "hereby"),
        ("begin here", "now"),
        ("begin here", "begin her"),
    ):
        editor = open_editor(page, component_origin, LINKED)
        editor.pane.click()
        editor.caret("here")
        suggest(editor, old, new)
        assert editor.stored() == LINKED.replace(old, new), new
        if new == "now":
            editor.type("!")
            assert editor.stored() == LINKED.replace(old, "now!")
        assert editor.failures == []
    editor = open_editor(page, component_origin, LINKED)
    editor.pane.click()
    editor.caret(" today")
    suggest(editor, "today", "soon")
    assert editor.stored() == LINKED.replace("today", "soon")


def test_autocorrect_stays_in_the_link(page, component_origin):
    """A browser that corrects the link's last word, or all of it, without an
    input method says so first (insertReplacementText)."""
    for old in ("here", "begin here"):
        editor = open_editor(page, component_origin, LINKED)
        editor.pane.click()
        editor.caret("here")
        editor.pane.evaluate(
            """(pane, old) => {
              const {focusNode: node, focusOffset: end} = getSelection();
              const event = new InputEvent('beforeinput', {bubbles: true,
                cancelable: true, inputType: 'insertReplacementText', data: 'now'});
              const range = new StaticRange({startContainer: node,
                startOffset: end - old.length, endContainer: node, endOffset: end});
              event.getTargetRanges = () => [range];
              pane.dispatchEvent(event);
            }""",
            old,
        )
        editor.type("!")
        assert editor.stored() == LINKED.replace(old, "now!")
        assert editor.failures == []


def test_enter_leaves_a_list_whose_empty_item_has_a_paragraph(page, component_origin):
    """As Enter does in any empty item: no bullet after bullet."""
    for html, end in (
        ("<ul><li>One</li><li><p>Two</p></li></ul><p>End</p>", "<p>End</p>"),
        (
            "<ul><li>One</li><li><p>Two</p></li><li>Three</li></ul>",
            "<ul><li>Three</li></ul>",
        ),
    ):
        editor = open_editor(page, component_origin, html)
        editor.caret("Two")
        page.keyboard.press("Enter")
        assert editor.pane.locator("li").count() == html.count("<li>") + 1
        page.keyboard.press("Enter")
        assert editor.pane.locator("li").count() == html.count("<li>")
        editor.type("after")
        assert editor.stored() == (
            "<ul><li>One</li><li><p>Two</p></li></ul><p>after</p>" + end
        )
        assert editor.failures == []


def test_a_word_document_s_line_break_is_one(page, component_origin):
    """Word copies its manual line break (Shift+Enter) as a vertical tab."""
    editor = open_editor(page, component_origin, "<p>x</p>")
    editor.select("x")
    editor.paste("One\vTwo\r\n\r\nThree\r\n")
    assert editor.stored() == "<p>One<br>Two</p><p>Three</p>"


def test_autocorrect_in_the_button_keeps_its_link(page, component_origin):
    """The browser replaces a word itself; whatever it does to the link, the
    button has it back."""
    editor = open_editor(page, component_origin, button("Beginn") + "<p>x</p>")
    editor.pane.evaluate(
        """(pane) => {
          const line = pane.querySelector('[data-editor-button]');
          line.textContent = 'Begin';
          window.getSelection().collapse(line.firstChild, 5);
          pane.dispatchEvent(new InputEvent('input',
            {bubbles: true, inputType: 'insertReplacementText'}));
        }"""
    )
    assert editor.stored() == button("Begin") + "<p>x</p>"
    editor.type("!")
    assert editor.stored() == button("Begin!") + "<p>x</p>"


def test_every_tool_works_in_a_quote_without_a_paragraph(page, component_origin):
    """Words that stand in a quote with no <p>, as someone writing HTML leaves
    them, are a line like any other; the source keeps them as they are until
    the first change."""
    html = "<blockquote>Loose quote</blockquote><p>x</p>"
    expected = {
        "Bold": "<blockquote><p>Loose <strong>quote</strong></p></blockquote>",
        "Heading": "<blockquote><h2>Loose quote</h2></blockquote>",
        "Bulleted list": "<blockquote><ul><li>Loose quote</li></ul></blockquote>",
    }
    for name, quote in expected.items():
        editor = open_editor(page, component_origin, html)
        assert editor.source() == html
        editor.select("quote")
        editor.press(name)
        assert editor.stored() == quote + "<p>x</p>"
        editor.press(name)
        assert "Loose quote" in re.sub("<[^>]+>", "", editor.stored())
    for act, words in (WAYS[way] for way in ("type", "paste", "placeholder", "break")):
        editor = open_editor(page, component_origin, html)
        editor.select("quo")
        act(editor)
        assert editor.stored() == (
            f"<blockquote><p>Loose {words}te</p></blockquote><p>x</p>"
        )
        editor.press("Undo")
        assert editor.source() == html
        assert editor.failures == []


def test_a_paste_after_one_space_in_an_empty_text(page, component_origin):
    """An empty text has a line to write in from the start."""
    editor = open_editor(page, component_origin, "")
    editor.pane.click()
    editor.type(" ")
    assert editor.source() == ""
    editor.paste("Hello")
    assert editor.stored().split() == ["<p>", "Hello</p>"]
    assert editor.failures == []


@pytest.mark.parametrize(
    ("html", "caret", "actions", "expected"),
    [
        # Backspace after one, and Delete before one, take all of it.
        (f"<p>Dear {FAMILY}!</p>", (FAMILY, False), ["Backspace"], "<p>Dear !</p>"),
        (f"<p>Dear {FAMILY}!</p>", ("Dear ", False), ["Delete"], "<p>Dear !</p>"),
        # A name that does not exist is letters like any other.
        ("<p>{{ fam }}</p>", ("{{ fam }}", False), ["Backspace"], "<p>{{ fam }</p>"),
        # Inside one, a new line or a paste goes after it.
        (f"<p>{FAMILY} a</p>", ("fam", False), ["Enter"], f"<p>{FAMILY}</p><p> a</p>"),
        (f"<p>{FAMILY}a</p>", ("fam", False), ["Shift+Enter"], f"<p>{FAMILY}<br>a</p>"),
        (f"<p>{FAMILY}a</p>", ("fam", False), ["paste"], f"<p>{FAMILY}XXa</p>"),
        # Its name can still be corrected a letter at a time.
        (f"<p>{FAMILY}</p>", ("fam", False), ["Backspace"], "<p>{{ faily_name }}</p>"),
    ],
)  # fmt: skip
def test_a_placeholder_is_one_thing(
    page, component_origin, html, caret, actions, expected
):
    """What the keys do at a placeholder's edge and inside it."""
    editor = open_editor(page, component_origin, html)
    editor.caret(caret[0], before=caret[1])
    for action in actions:
        if action == "paste":
            editor.paste("XX")
        else:
            page.keyboard.press(action)
    assert editor.stored() == expected
    editor.press("Undo")
    assert editor.source() == html


def test_a_choice_that_cuts_into_a_placeholder_takes_all_of_it(page, component_origin):
    """Half of one is never left; letters chosen inside it are only letters.
    A name joined again by Backspace is whole again for Bold."""
    html = f"<p>Dear {FAMILY}: hi</p>"
    editor = open_editor(page, component_origin, html)
    editor.select("name }}", ": h")
    editor.type("X")
    assert editor.stored() == "<p>Dear Xi</p>"
    editor.press("Undo")
    editor.select("family")
    editor.paste("parish")
    assert editor.stored() == "<p>Dear {{ parish_name }}: hi</p>"
    editor.caret("par")
    editor.type("q")
    page.keyboard.press("Backspace")
    editor.select("ish_")
    editor.press("Bold")
    assert editor.stored() == "<p>Dear <strong>{{ parish_name }}</strong>: hi</p>"


def test_odd_stored_lists_and_bold_come_out_whole(page, component_origin):
    """A heading made of a nested list's only item leaves no empty bullet;
    words after an inner list keep their place; and Bold round a whole
    paragraph stays round its words."""
    editor = open_editor(
        page, component_origin, "<ul><li><ul><li>Two</li></ul></li></ul>"
    )
    editor.caret("Two")
    editor.press("Heading")
    assert editor.stored() == "<h2>Two</h2>"
    html = "<ul><li>One<ul><li>Two</li></ul>tail</li></ul>"
    editor = open_editor(page, component_origin, html)
    assert editor.source() == html
    editor.caret("One")
    editor.press("Bulleted list")
    assert re.findall(r"\w{3,}", editor.stored()) == ["One", "Two", "tail"]
    editor = open_editor(
        page, component_origin, "<strong><p>In bold</p></strong><p>x</p>"
    )
    editor.caret("x")
    editor.type("y")
    assert editor.stored() == "<p><strong>In bold</strong></p><p>xy</p>"


CARET = """() => {
  const range = getSelection().getRangeAt(0);
  const node = range.startContainer.parentElement.closest('p, li');
  const box = range.getClientRects()[0] || node.getBoundingClientRect();
  const tools = document.querySelector('.editor-tools').getBoundingClientRect();
  return box.top >= tools.bottom && box.bottom <= innerHeight;
}"""


@pytest.mark.parametrize("width", [1280, 390])
def test_the_tools_never_cover_the_caret(page, component_origin, width):
    """Undo, and the arrow keys up a long text, bring the caret's line into
    view below the tools, which stay in view over the text (UI-A-005)."""
    html = "".join(f"<p>Line {index} of a long text</p>" for index in range(50))
    editor = open_editor(page, component_origin, html, width=width)
    for line, scroll in (("Line 10", 99999), ("Line 40", 0)):
        editor.caret(line)
        editor.type("Z")
        page.evaluate("(to) => window.scrollTo(0, to)", scroll)
        editor.keys("z")
        assert editor.source() == html
        eventually(page, CARET)
    editor.pane.locator("p").nth(30).click()
    page.evaluate(
        "() => document.querySelectorAll('[data-content-editor] p')[30]"
        ".scrollIntoView({block: 'center'})"
    )
    for _ in range(26):
        page.keyboard.press("ArrowUp")
        eventually(page, CARET)


@pytest.mark.parametrize("width", [1280, 390])
def test_a_new_row_in_a_long_paragraph_keeps_the_page_still(
    page, component_origin, width
):
    """Shift+Enter at the end of a paragraph taller than the window, where the
    new row has no words for the caret's place to be read from, leaves the
    caret in view and the page where it was, but for the new row's height: a
    browser may hold still what stands below it."""
    editor = open_editor(
        page, component_origin, f"<p>{'word ' * 900}end</p><p>x</p>", width=width
    )
    editor.caret("end")
    page.evaluate(
        """() => {
          const box = getSelection().getRangeAt(0).getClientRects()[0];
          window.scrollBy(0, box.top - innerHeight / 2);
        }"""
    )
    before = page.evaluate("() => scrollY")
    page.keyboard.press("Shift+Enter")
    assert abs(page.evaluate("() => scrollY") - before) < 30
    editor.type("Z")
    eventually(page, CARET)
    assert abs(page.evaluate("() => scrollY") - before) < 30


# What a walk compares. Each character on screen with the marks, link and
# list it stands in, spaces aside, and the same of a piece of HTML.
READ = r"""(html) => {
  const read = (root) => {
    const found = [];
    const go = (node, marks) => {
      if (node.nodeType === 3) {
        for (const letter of node.data.replace(/\s/g, '')) found.push(letter + marks);
        return;
      }
      const tag = {STRONG: 'b', EM: 'i', A: 'a', H2: '2', H3: '3', LI: '.', OL: 'o',
        UL: 'u', BLOCKQUOTE: 'q'}[node.nodeName] || '';
      node.childNodes.forEach((child) => go(child, marks + tag));
    };
    root.childNodes.forEach((node) => go(node, ' '));
    return found.join('|');
  };
  const pane = document.querySelector('[data-content-editor]');
  const copy = document.createElement('template');
  copy.innerHTML = html;
  const loose = [...copy.content.childNodes].filter((node) => node.nodeType === 3
    || ['STRONG', 'EM', 'A', 'BR', 'IMG'].includes(node.nodeName)).length;
  const every = (names) => [...copy.content.querySelectorAll(names)];
  const empty = every('p, h2, h3, li, strong, em, a, ul, ol')
    .filter((node) => !node.textContent.trim()).length;
  const bad = every('strong strong, em em, a a, p p, p ul, p ol, h2 p, h3 p, li > li,'
    + ' ul > p, ol > p, ul > ul, ol > ol').length;
  // A list or a quote with nothing left in it still takes room on screen.
  const husks = [...pane.querySelectorAll('ul, ol, blockquote')]
    .filter((node) => !node.children.length).length;
  const before = document.createRange();
  before.selectNodeContents(pane);
  const selection = getSelection();
  if (selection.focusNode) before.setEnd(selection.focusNode, selection.focusOffset);
  return {at: before.toString().replace(/\s/g, '').length,
    screen: read(pane), stored: read(copy.content), wrong: loose + empty + bad + husks,
    text: pane.textContent.replace(/\s/g, ''),
    buttons: pane.querySelectorAll('[data-editor-button]').length};
}"""
# Choose at random: two places, or one, anywhere a browser could put them.
CHOOSE = r"""([one, two, caret]) => {
  const pane = document.querySelector('[data-content-editor]');
  const walker = document.createTreeWalker(pane, NodeFilter.SHOW_ALL);
  const places = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.nodeType === 3) {
      for (let at = 0; at <= node.length; at += 1) places.push([node, at]);
    } else if (['P', 'LI', 'H2', 'H3'].includes(node.nodeName)) {
      places.push([node, 0]);
      if (!node.querySelector('ul, ol')) places.push([node, node.childNodes.length]);
    }
  }
  const first = places[Math.floor(one * places.length)];
  const other = caret ? first : places[Math.floor(two * places.length)];
  const range = document.createRange();
  range.setStart(...first);
  range.collapse(true);
  if (range.comparePoint(...other) < 0) range.setStart(...other);
  else range.setEnd(...other);
  pane.focus();
  const selection = getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  const before = document.createRange();
  before.selectNodeContents(pane);
  before.setEnd(range.startContainer, range.startOffset);
  const size = (found) => found.toString().replace(/\s/g, '').length;
  const line = (node) => (node.closest ? node : node.parentElement)
    .closest('p, h2, h3, li');
  // A line only touched by the end, as by a triple click, is not chosen.
  const leaves = [];
  const all = document.createTreeWalker(pane, NodeFilter.SHOW_ALL);
  while (all.nextNode()) {
    const node = all.currentNode;
    if ((node.nodeName === 'BR' || node.data) && range.intersectsNode(node)
      && !(node === range.startContainer && range.startOffset === node.length)
      && !(node === range.endContainer && !range.endOffset)) leaves.push(node);
  }
  const from = line(range.startContainer);
  const to = line((!range.collapsed && leaves.pop()) || range.endContainer);
  const start = size(before);
  return {caret: range.collapsed, start, end: start + size(range), same: from === to,
    button: Boolean(from?.hasAttribute('data-editor-button'))};
}"""
HELD = "(name) => document.querySelector(`[data-editor-tool=${name}]`).dataset.held"
CLICK = "(name) => document.querySelector(`[data-editor-tool=${name}]`).click()"
ENTRY = """(name) => {
  document.querySelector('[data-editor-tool=placeholder]').click();
  document.querySelector(`[data-editor-menu] [data-placeholder=${name}]`).click();
}"""
WALKS = [
    EMAIL,
    "<p>One</p><p>Two {{ family_name }} b</p><p>Three {{ wrong_name }} c</p>",
    "<ul><li>One<ul><li>Two</li><li>Three</li></ul></li><li>Four</li></ul>"
    + BUTTON
    + "<p>x</p>",
    "<ol><li>a</li><li><strong>bold</strong></li></ol><blockquote>loose"
    "<p>q one</p></blockquote><h2>Head {{ parish_name }}</h2><p>y<br>z</p>",
    f"<p>Please {family_link('begin <strong>here</strong>')} today</p>"
    f"<h2>{family_link('Begin')}</h2><p>x</p>",
]
PLACEHOLDER = re.compile(
    r"\{\{(?:family_name|parish_name|family_code|head_salutation)\}\}"
)


def outcome(text, chosen, act, words):
    """The text a replacement must leave, and where the caret is in it, spaces
    aside.

    ``text`` with the chosen part gone and ``words`` there, after a chosen end
    inside a placeholder is moved out of it, and with the button's own rule
    for a new line.
    """
    start, end = chosen["start"], chosen["end"]
    if chosen["button"] and (act == "break" or (act == "enter" and chosen["same"])):
        return text, None
    letters = act in ("type", "compose", "delete") or (
        act == "paste" and not chosen["caret"]
    )
    for found in re.finditer(r"\{\{[^{}]*\}\}", text):
        if letters and not PLACEHOLDER.fullmatch(found[0]):
            continue
        first, last = found.span()
        into = first < start < last
        out = first < end < last
        if into and out and letters:
            continue
        if chosen["caret"]:
            start = end = last if into else start
            continue
        start = first if into else start
        end = last if out else end
    return text[:start] + words + text[end:], start + len(words)


def test_a_random_walk_keeps_screen_and_source_the_same(page, component_origin):
    """Random choices, each replaced in a random way, with the tools and Undo
    between: after every step the words are those the replacement should
    leave, each written word with one set of marks and one link or none; the
    screen and the source hold the same words with the same marks;
    the sanitizer would change nothing; nothing is empty, nested or loose; and
    only a choice of a whole button, or Delete in an empty one, takes one
    away. At the end Undo leads back to the first text, byte for byte, and
    Redo to the last."""
    pick = random.Random(3268)
    tools = ["bold", "italic", "h2", "h3", "ul", "ol", "undo", "redo"]
    ways = ["type", "compose", "paste", "placeholder", "break", "enter", "delete"]
    keys = {"break": ["Shift+Enter"], "enter": ["Enter"]}
    keys["delete"] = ["Backspace", "Delete", "ControlOrMeta+x"]
    for html in WALKS * 3:
        page.unroute_all()
        editor = open_editor(page, component_origin, html)
        log = [html]
        seen = page.evaluate(READ, html)
        for _ in range(16):
            caret = pick.random() < 0.35
            chosen = page.evaluate(CHOOSE, [pick.random(), pick.random(), caret])
            act = pick.choice(tools if pick.random() < 0.3 else ways)
            words = ""
            if act in tools:
                page.evaluate(CLICK, act)
            elif act == "type":
                words = pick.choice(["q", "new"])
                page.keyboard.type(words)
            elif act == "compose":
                words = "kk"
                compose(editor, words)
            elif act == "paste":
                words = pick.choice(["pp", "a\nb", "c\n\nd"])
                editor.paste(words)
            elif act == "placeholder":
                words = "{{family_name}}"
                page.evaluate(ENTRY, "family_name")
            else:
                words = pick.choice(keys[act])
                page.keyboard.press(words)
            log.append((act, words, chosen))
            words = "" if act in keys else words
            source = editor.source()
            log.append(source)
            now = page.evaluate(READ, source)
            assert editor.failures == [], log[-3:]
            assert now["screen"] == now["stored"], log[-3:]
            assert sanitize_html(source) == source, log[-3:]
            assert now["wrong"] == 0, log[-3:]
            before = seen["text"]
            lone = chosen["caret"]
            if act not in tools and not (act == "delete" and lone):
                plain = re.sub(r"\s", "", words)
                if act == "paste" and "\n" in words and not lone:
                    act = "lines"
                text, at = outcome(before, chosen, act, plain)
                assert now["text"] == text, log[-3:]
                assert at is None or now["at"] == at, (now["at"], at, log[-3:])
                # A word just written is all bold, or all a link's, or neither.
                if at is not None and act in ("type", "compose"):
                    word = now["screen"].split("|")[at - len(plain) : at]
                    assert len({letter[1:] for letter in word}) == 1, log[-3:]
            elif act == "delete":
                gone = len(before) - len(now["text"])
                taken = [
                    before[place : place + gone]
                    for place in range(len(before) + 1)
                    if before[:place] + before[place + gone :] == now["text"]
                ]
                assert taken, log[-3:]
                assert gone <= 1 or any(map(PLACEHOLDER.fullmatch, taken)), log[-3:]
            elif act not in ("undo", "redo"):
                assert now["text"] == before, log[-3:]
            if act not in ("undo", "redo") and chosen["same"] and not lone:
                assert now["buttons"] == seen["buttons"], log[-3:]
            seen = now
        # Forward to the newest change, back to the first text, and forward.
        trips = []
        for name in ("redo", "undo", "redo"):
            trips.append([editor.source()])
            while not page.evaluate(HELD, name) and len(trips[-1]) < 60:
                page.evaluate(CLICK, name)
                trips[-1].append(editor.source())
        assert trips[1][-1] == html, log
        assert trips[2] == trips[1][::-1], log
