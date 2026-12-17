"""The content editor's buttons: add, change and remove, and how a page and an
email then show them (#3357).

In real browsers, on the real editor, dialog, Family and Admin templates, with
the real sanitizer behind the live preview. ``Editor.stored`` holds each source
to what the server's sanitizer keeps. The Link tool, whose dialog this is, has
``test_editor_links.py``.
"""

import pytest

from parishkit.stewardship.mail_layout import email_document
from parishkit.stewardship.web.buttons import page_buttons
from parishkit.stewardship.web.content import prepare_content, sanitize_html

from .editor_tool_helpers import BUTTON, EMAIL, open_editor
from .test_components import axe_violations
from .test_editor_links import FROM_IMAGE, PICNIC, a, add, dialog_of, library
from .waits import (
    available,
    focused,
    has_attribute,
    has_count,
    has_text,
    has_value,
    hidden,
    styled,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

LINES = "<p>One more</p><p>Two</p>"
IS_BUTTON = "This is a button. Select Button to change or remove it."
LONG = "Give online to the parish with our Pneumonoultramicroscopicsilicovolcano page"
PAGE = {"kind": "page", "slot": "thank_you"}


def button(href, words):
    """A button as it is stored."""
    return f"<p><strong>{a(href, words)}</strong></p>"


def add_button(page, editor, words, address="example.org"):
    """Add a button that leads to a web address."""
    editor.press("Button")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Add a button"))
    dialog.get_by_label("Words on the button").fill(words)
    dialog.get_by_role("textbox", name="Web address").fill(address)
    dialog.get_by_role("button", name="Add button").click()
    hidden(dialog)


@pytest.mark.parametrize("options", [{}, PAGE], ids=["email", "page"])
def test_a_button_is_added_changed_and_removed(page, component_origin, options):
    """The whole life of a button, in an email and on a page, with Undo and Redo
    over each step."""
    editor = open_editor(page, component_origin, LINES, library=library(), **options)
    editor.caret("One")
    add_button(page, editor, "Click here for online giving", "www.example.org/give")
    has_text(editor.status, "Button added.")
    focused(editor.pane)
    # After the whole paragraph, never inside it.
    made = button("https://www.example.org/give", "Click here for online giving")
    added = LINES.replace("<p>Two", f"{made}<p>Two")
    assert editor.stored() == added
    has_count(page.locator("[data-editor-button]"), 1)
    # By the caret alone: the line says what it is, and the dialog has it all.
    editor.caret("Click")
    has_text(editor.status, IS_BUTTON)
    editor.press("Button")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Change this button"))
    words = dialog.get_by_label("Words on the button")
    has_value(words, "Click here for online giving")
    focused(words)
    address = dialog.get_by_role("textbox", name="Web address")
    has_value(address, "https://www.example.org/give")
    words.fill("Give now")
    address.fill("http://example.org/?a=1&b=2")
    dialog.get_by_role("button", name="Change button").click()
    hidden(dialog)
    has_text(editor.status, "Button changed.")
    changed = added.replace(made, button("http://example.org/?a=1&amp;b=2", "Give now"))
    assert editor.stored() == changed
    editor.press("Button")
    dialog_of(page).get_by_role("button", name="Remove button").click()
    hidden(dialog)
    has_text(editor.status, "Button removed.")
    assert editor.source() == LINES
    for source in (changed, added, LINES):
        editor.press("Undo")
        assert editor.source() == source
    for source in (added, changed, LINES):
        editor.press("Redo")
        assert editor.source() == source
    assert editor.failures == []


def test_everything_works_from_the_keyboard(page, component_origin):
    """The tool by the arrow keys, the words, the address, Enter; typing goes on
    in the next line, and Escape goes back to the tool."""
    editor = open_editor(page, component_origin, "<p>One</p>", library=library())
    editor.caret("One")
    page.keyboard.press("Shift+Tab")
    for _step in range(20):
        if page.evaluate("() => document.activeElement.dataset.editorTool") == "button":
            break
        page.keyboard.press("ArrowRight")
    tool = editor.tool("Button")
    focused(tool)
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    focused(dialog.get_by_label("Words on the button"))
    page.keyboard.press("Escape")
    hidden(dialog)
    focused(tool)
    assert editor.source() == "<p>One</p>"
    page.keyboard.press("Enter")
    visible(dialog)
    page.keyboard.type("Give online")
    page.keyboard.press("Tab")
    focused(dialog.get_by_role("radio", name="Web address"))
    page.keyboard.press("Tab")
    page.keyboard.type("example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    focused(editor.pane)
    made = button("https://example.org", "Give online")
    assert editor.stored() == f"<p>One</p>{made}"
    editor.type("Next")
    assert editor.stored() == f"<p>One</p>{made}<p>Next</p>"
    # Words typed in the button are its own.
    editor.caret("Give online")
    editor.type(" now")
    assert (
        editor.stored() == f"<p>One</p>{made.replace('line<', 'line now<')}<p>Next</p>"
    )
    assert editor.failures == []


@pytest.mark.parametrize("options", [{}, PAGE], ids=["email", "page"])
@pytest.mark.parametrize(
    ("kind", "stored"),
    [
        ("Online giving page", "{{ online_giving_url }}"),
        ("Parish website", "{{ parish_website }}"),
        ("Hosted file", "{{ file.sign-up }}"),
        ("Email address", "mailto:office@example.org"),
        ("Web address", "tel:+12025550100"),
    ],
)
def test_every_place_a_button_can_lead(page, component_origin, options, kind, stored):
    """Each is drawn as a button, and opens again as itself."""
    editor = open_editor(page, component_origin, LINES, library=library(), **options)
    editor.caret("Two")
    editor.press("Button")
    dialog = dialog_of(page)
    dialog.get_by_label("Words on the button").fill("Go there")
    dialog.get_by_role("radio", name=kind).check()
    if kind == "Hosted file":
        dialog.get_by_role("combobox", name=kind).select_option("Sign-up.pdf (PDF)")
    elif "address" in kind:
        dialog.get_by_role("textbox", name=kind).fill(stored.removeprefix("mailto:"))
    else:
        visible(dialog.locator(".is-chosen").get_by_text("the button follows"))
    dialog.get_by_role("button", name="Add button").click()
    hidden(dialog)
    assert editor.stored() == LINES + button(stored, "Go there")
    has_attribute(page.locator("[data-editor-button]"), "data-editor-button", stored)
    editor.caret("Go")
    editor.press("Button")
    visible(dialog.get_by_role("heading", name="Change this button"))
    assert dialog.get_by_role("radio", name=kind).is_checked()
    dialog.get_by_role("button", name="Change button").click()
    hidden(dialog)
    assert editor.stored() == LINES + button(stored, "Go there")


@pytest.mark.parametrize(
    ("html", "chosen", "left"),
    [
        # All of a paragraph, a heading or a list item: the button stands there.
        ("<p>Give</p><p>Two</p>", "Give", "%s<p>Two</p>"),
        ("<h2>Give</h2><p>Two</p>", "Give", "%s<p>Two</p>"),
        ("<ul><li>Give</li></ul><p>Two</p>", "Give", "%s<p>Two</p>"),
        ("<ul><li>A</li><li>Give</li></ul>", "Give", "<ul><li>A</li></ul>%s"),
        # Some of one: after all of it, with one space where they stood.
        ("<p>Please Give today.</p><p>B</p>", "Give", "<p>Please today.</p>%s<p>B</p>"),
        ("<p>Please <em>Give</em></p>", "Give", "<p>Please </p>%s"),
        ("<h3>To Give now</h3><p>B</p>", " Give ", "<h3>To now</h3>%s<p>B</p>"),
        ("<blockquote><p>A Give</p></blockquote>", "Give", None),
    ],
)
def test_chosen_words_become_the_button_s(page, component_origin, html, chosen, left):
    """They leave the text, and the dialog starts with them."""
    editor = open_editor(page, component_origin, html, library=library())
    editor.select(chosen)
    editor.press("Button")
    dialog = dialog_of(page)
    has_value(dialog.get_by_label("Words on the button"), "Give")
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    left = left or "<blockquote><p>A </p></blockquote>%s"
    assert editor.stored() == left % button("https://example.org", "Give")
    editor.press("Undo")
    assert editor.source() == html


@pytest.mark.parametrize(
    "html",
    [
        "<p>Thank you for your Give.</p><p>B</p>",
        "<ul><li>Give</li></ul><p>B</p>",
        f"<p>See {a('https://one.example.org', 'Give')}</p><p>B</p>",
    ],
    ids=["words", "line", "link"],
)
def test_chosen_words_stay_in_the_text_if_others_are_typed(
    page, component_origin, html
):
    """Nothing the writer chose is lost: the button has the new words."""
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("Give")
    add_button(page, editor, "Online")
    first, rest = html.split("<p>B</p>")[0], "<p>B</p>"
    assert editor.stored() == first + button("https://example.org", "Online") + rest
    editor.press("Undo")
    assert editor.source() == html


def test_a_chosen_link_brings_its_address(page, component_origin):
    """So a link becomes a button without looking its address up again."""
    html = f"<p>{a('mailto:office@example.org', 'Write to us')}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("Write to us")
    editor.press("Button")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Add a button"))
    hidden(dialog.get_by_role("button", name="Remove"))
    assert dialog.get_by_role("radio", name="Email address").is_checked()
    has_value(dialog.get_by_role("textbox", name="Email address"), "office@example.org")
    dialog.get_by_role("button", name="Add button").click()
    hidden(dialog)
    assert editor.stored() == button("mailto:office@example.org", "Write to us")


@pytest.mark.parametrize(
    ("html", "where", "stored"),
    [
        ("<p>One<br>two</p>", "One", "<p>One<br>two</p>%s"),
        ("<ul><li>A</li><li>B</li></ul>", "A", "<ul><li>A</li><li>B</li></ul>%s"),
        ("<h2>One</h2><p>B</p>", "One", "<h2>One</h2>%s<p>B</p>"),
        (BUTTON, "Begin", BUTTON),
        (f"<p>{PICNIC}</p>", None, f"<p>{PICNIC}</p>%s"),
    ],
)
def test_it_stands_after_the_whole_of_what_the_caret_is_in(
    page, component_origin, html, where, stored
):
    """A paragraph with a line break, a list, a heading, a chosen image. In the
    Family's own button the tool adds nothing."""
    editor = open_editor(page, component_origin, html, library=library())
    if where:
        editor.caret(where)
    else:
        editor.pane.evaluate(FROM_IMAGE)
    if stored == BUTTON:
        has_attribute(editor.tool("Button"), "aria-disabled", "true")
        return
    add_button(page, editor, "Go")
    assert editor.stored() == stored % button("https://example.org", "Go")


@pytest.mark.parametrize(
    "last", [button("https://one.example.org", "One"), BUTTON], ids=["plain", "own"]
)
def test_at_the_text_s_end_before_a_caret_is_placed(page, component_origin, last):
    """A button is added after one that ends the text, which is left alone,
    the Family's own too."""
    editor = open_editor(page, component_origin, last, library=library())
    add_button(page, editor, "Two")
    assert editor.stored() == last + button("https://example.org", "Two")


def test_the_family_s_own_button_keeps_its_rule(page, component_origin):
    """Its words are typed in place; the tool is unavailable there, and at any
    other form of the Family's link, with the reason."""
    own = a("{{ family_url }}", "your form")
    html = f"{EMAIL}<p>Open {own} here</p><p>Or go to {{{{ family_url }}}} now</p>"
    editor = open_editor(page, component_origin, html, library=library())
    tool = editor.tool("Button")
    theirs = (
        "This is the Family's green button. You can change its words, not its address."
    )
    for words in ("Begin your", "renewal"):
        editor.caret(words)
        has_text(editor.status, theirs)
        has_attribute(tool, "aria-disabled", "true")
        tool.click(force=True)
        has_text(editor.status, theirs)
    for chosen in (("Open", "here"), ("go to", "now")):
        editor.select(*chosen)
        has_attribute(tool, "aria-disabled", "true")
        tool.click(force=True)
        has_text(
            editor.status,
            "This is the Family's own link. To put one in, use Placeholder.",
        )
    has_count(page.get_by_role("dialog"), 0)
    assert editor.source() == html
    editor.caret("Please")
    has_text(editor.status, "")
    available(tool)
    # Nor do its words take the Family's link.
    editor.press("Button")
    dialog = dialog_of(page)
    dialog.get_by_label("Words on the button").fill("{{ family_url }}")
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    page.keyboard.press("Enter")
    visible(dialog.get_by_text("The Family's own link can't go here."))
    assert editor.source() == html


def test_why_it_is_unavailable(page, component_origin):
    """Over several paragraphs, or words with an image among them (UI-R-013)."""
    html = f"{LINES}<p>See {PICNIC} here</p>"
    editor = open_editor(page, component_origin, html, library=library())
    for chosen in (("more", "Two"), ("See", "here")):
        editor.select(*chosen)
        has_attribute(editor.tool("Button"), "aria-disabled", "true")
        editor.tool("Button").click(force=True)
        has_text(
            editor.status,
            "A button takes words from one paragraph, with no image. "
            "Choose fewer words.",
        )
    has_count(page.get_by_role("dialog"), 0)
    editor.select("more")
    available(editor.tool("Button"))
    has_text(editor.status, "")
    assert editor.source() == html


def test_no_reason_moves_what_is_below(page, component_origin):
    """Each fits the room kept for the status line on a phone (UI-R-011)."""
    html = f"{EMAIL}{button('https://example.org', 'Give')}<p>See {PICNIC} here</p>"
    editor = open_editor(page, component_origin, html, library=library(), width=390)
    fold = page.locator("[data-html-source]")
    top = "(node) => node.getBoundingClientRect().top + window.scrollY"
    styled(page)
    before = fold.evaluate(top)
    for chosen, words in (
        (("Begin",), "the Family's green button"),
        (("Give",), IS_BUTTON),
        (("See", "here"), "A button takes words"),
    ):
        editor.select(*chosen)
        if chosen[0] == "See":
            editor.tool("Button").click(force=True)
        visible(editor.status.get_by_text(words))
        assert fold.evaluate(top) == pytest.approx(before, abs=1), words


def test_link_leaves_a_button_to_this_tool(page, component_origin):
    """In a button Link is unavailable and names Button, and its own links
    beside one are still links."""
    html = button("https://example.org", "Give") + "<p>Two</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.caret("Gi")
    has_attribute(editor.tool("Link"), "aria-disabled", "true")
    editor.keys("k")
    has_text(editor.status, IS_BUTTON)
    has_count(page.get_by_role("dialog"), 0)
    editor.select("Two")
    add(page, editor, "example.org")
    assert editor.stored() == html.replace("Two", a("https://example.org", "Two"))
    has_count(page.locator("[data-editor-button]"), 1)


def test_an_emptied_button_is_changed_or_goes(page, component_origin):
    """With its words deleted the tool still has its address; Delete once more
    takes it away."""
    html = "<p>One</p>" + button("https://example.org", "Give")
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("Give")
    page.keyboard.press("Delete")
    assert editor.stored() == "<p>One</p>"
    editor.press("Button")
    dialog = dialog_of(page)
    has_value(dialog.get_by_role("textbox", name="Web address"), "https://example.org")
    has_text(dialog.locator("[data-link-why]"), "Type the words on the button.")
    dialog.get_by_label("Words on the button").fill("Donate")
    page.keyboard.press("Enter")
    hidden(dialog)
    assert editor.stored() == html.replace("Give", "Donate")


def test_a_round_trip_leaves_the_source_as_it_was(page, component_origin):
    """Opened, and a changed word typed back: letter for letter, with a button
    of every kind in it, also one written over several lines."""
    html = (
        "<p>\n  <strong>"
        + a("https://example.org", "Give")
        + "</strong>\n</p>\n"
        + button("mailto:office@example.org", "Write")
        + button("{{ online_giving_url }}", "Donate")
        + "<p>End</p>"
    )
    assert sanitize_html(html) == html
    editor = open_editor(page, component_origin, html, library=library(), **PAGE)
    has_count(page.locator("[data-editor-button]"), 3)
    assert (
        page_buttons(html).count("btn-primary") == 3 - 1
    )  # the placeholder's is later
    assert editor.source() == html
    editor.caret("End")
    editor.type("s")
    page.keyboard.press("Backspace")
    assert editor.source() == html


def test_the_writing_area_and_the_page_agree(page, component_origin):
    """What the area draws as a button is what an email and a page draw."""
    cases = [
        ("https://a.example", "Go", True),
        ("tel:+12025550100", "Go", True),
        ("https://a.example", "<em>Go</em>", False),
        ("give", "Go", False),
        ("https:///give", "Go", False),
        ("mailto:", "Go", False),
        ("#a", "Go", False),
    ]
    html = "".join(button(href, words) for href, words, _is in cases)
    html += f"<p>See <strong>{a('https://a.example', 'this')}</strong></p>"
    for options, count in (
        ({}, email_document(html, family=True).count("border-collapse:separate")),
        (PAGE, page_buttons(html).count("btn-primary")),
    ):
        open_editor(page, component_origin, html, library=library(), **options)
        has_count(page.locator("[data-editor-button]"), count)
        assert count == sum(is_button for *_rest, is_button in cases)
    # A path on this site is a page's alone.
    path = button("/family/", "Go")
    for options, count in (({}, 0), (PAGE, 1)):
        open_editor(page, component_origin, path, library=library(), **options)
        has_count(page.locator("[data-editor-button]"), count)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_the_tool_and_its_dialog_fit_and_pass_axe(
    page, component_origin, axe_source, width
):
    """UI-A-002 in light and dark: nothing scrolls sideways, the dialog's
    buttons are in view, no refusal moves anything, and a long button wraps."""
    html = button("https://example.org", LONG) + "<p>Two</p>"
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        editor = open_editor(
            page, component_origin, html, library=library(), width=width, **PAGE
        )
        page.set_viewport_size({"width": width, "height": 740})
        assert page.evaluate(
            "() => document.documentElement.scrollWidth <= window.innerWidth"
        )
        editor.caret("Give")
        editor.press("Button")
        dialog = dialog_of(page)
        styled(page)
        before = dialog.bounding_box()
        dialog.get_by_role("textbox", name="Web address").fill("ftp://example.org")
        page.keyboard.press("Enter")
        visible(dialog.get_by_text("A button's address can't start with ftp:."))
        assert dialog.bounding_box() == before
        for name in ("Cancel", "Change button", "Remove button"):
            box = dialog.get_by_role("button", name=name).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
            assert box["y"] + box["height"] <= 740
        assert axe_violations(page, axe_source) == []


def test_the_sent_email_has_the_button_and_the_plain_text_its_address(
    page, component_origin
):
    """From the tool to the email: the green button with the mailto address."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.caret("One")
    editor.press("Button")
    dialog = dialog_of(page)
    dialog.get_by_label("Words on the button").fill("Write to us")
    dialog.get_by_role("radio", name="Email address").check()
    dialog.get_by_role("textbox", name="Email address").fill("office@example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    content = prepare_content(editor.stored())
    assert content.text == ("One more\n\nWrite to us: mailto:office@example.org\n\nTwo")
    page.route(
        "**/sent-email",
        lambda route: route.fulfill(
            body=email_document(content.html, family=True), content_type="text/html"
        ),
    )
    page.goto(component_origin + "/sent-email")
    link = page.get_by_role("link", name="Write to us")
    has_attribute(link, "href", "mailto:office@example.org")
    cell = link.evaluate(
        "(node) => getComputedStyle(node.closest('td')).backgroundColor"
    )
    assert cell == "rgb(17, 94, 86)"
