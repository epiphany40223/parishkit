"""The content editor's links: add, change and remove (#3268, change C).

In real browsers, on the real editor and dialog templates, with the real
sanitizer behind the live preview. ``Editor.stored`` holds each source to what
the server's sanitizer keeps. The files and the parish's addresses are
``ImageLibrary``'s.
"""

import pytest

from parishkit.stewardship.accounts import hosted_file_content
from parishkit.stewardship.mail_layout import email_document
from parishkit.stewardship.web.content import prepare_content

from .editor_tool_helpers import BUTTON, EMAIL, ImageLibrary, open_editor
from .report_email_editor_components import NEW
from .test_components import axe_violations
from .test_editor_images import CHOOSE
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
PICNIC = '<img src="{{ file.picnic }}" alt="Lunch" width="534">'
# Choose from before the first image to the space after it, or else to the end
# of the text.
FROM_IMAGE = """(pane) => {
  const image = pane.querySelector('img');
  const next = image.nextSibling;
  const range = document.createRange();
  range.setStartBefore(image);
  if (next?.data?.startsWith(' ')) range.setEnd(next, 1);
  else range.setEnd(pane.lastElementChild, pane.lastElementChild.childNodes.length);
  pane.focus();
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}"""
IS_LINK = "This is a link. Select Link to change or remove it."


def a(href, words):
    """A link as it is stored."""
    return f'<a href="{href}" rel="noopener noreferrer">{words}</a>'


def library():
    """An image and a document."""
    files = ImageLibrary(("picnic", 1600, 840))
    files.document("sign-up", "Sign-up.pdf")
    return files


def dialog_of(page):
    """The dialog, open."""
    dialog = page.get_by_role("dialog")
    visible(dialog)
    return dialog


def add(page, editor, address, words=None):
    """Link the chosen words, or new ones, to a web address."""
    editor.press("Link")
    dialog = dialog_of(page)
    if words:
        dialog.get_by_label("Words to show").fill(words)
    dialog.get_by_role("textbox", name="Web address").fill(address)
    dialog.get_by_role("button", name="Add link").click()
    hidden(dialog)


def test_a_link_on_chosen_words_is_added_changed_and_removed(page, component_origin):
    """The whole life of a link: the words stay as they were and stay chosen,
    and Undo and Redo take each step back and again."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.select("more")
    add(page, editor, "www.example.org/picnic")
    has_text(editor.status, "Link added.")
    focused(editor.pane)
    added = LINES.replace("more", a("https://www.example.org/picnic", "more"))
    assert editor.stored() == added
    assert editor.selected() == "more"
    # By the caret alone: the line says what it is, and the dialog has it all.
    editor.caret("One")
    has_text(editor.status, "")
    editor.caret("mo")
    has_text(editor.status, IS_LINK)
    editor.press("Link")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Change this link"))
    has_text(dialog.locator("[data-link-chosen]"), "more")
    address = dialog.get_by_role("textbox", name="Web address")
    has_value(address, "https://www.example.org/picnic")
    focused(address)
    address.fill("http://example.org/?a=1&b=2")
    dialog.get_by_role("button", name="Change link").click()
    hidden(dialog)
    has_text(editor.status, "Link changed.")
    changed = LINES.replace("more", a("http://example.org/?a=1&amp;b=2", "more"))
    assert editor.stored() == changed
    editor.press("Link")
    dialog_of(page).get_by_role("button", name="Remove link").click()
    hidden(dialog)
    has_text(editor.status, "Link removed.")
    assert editor.source() == LINES
    for source in (changed, added, LINES):
        editor.press("Undo")
        assert editor.source() == source
    for source in (added, changed):
        editor.press("Redo")
        assert editor.source() == source
    assert editor.failures == []


def test_everything_works_from_the_keyboard(page, component_origin):
    """The shortcut asks for the words and the address, Enter adds the link at
    the caret, and what is typed next is not in it."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.caret("Two")
    editor.keys("k")
    dialog = dialog_of(page)
    words = dialog.get_by_label("Words to show")
    focused(words)
    page.keyboard.type("our site")
    page.keyboard.press("Tab")
    focused(dialog.get_by_role("radio", name="Web address"))
    page.keyboard.press("Tab")
    page.keyboard.type("example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    focused(editor.pane)
    has_text(editor.status, "Link added.")
    link = a("https://example.org", "our site")
    assert editor.stored() == f"<p>One more</p><p>Two{link}</p>"
    editor.type(" now")
    assert editor.stored() == f"<p>One more</p><p>Two{link} now</p>"
    # Cancel changes nothing and goes back to the tool it came from.
    tool = editor.tool("Link")
    tool.focus()
    page.keyboard.press("Enter")
    visible(dialog)
    page.keyboard.press("Escape")
    hidden(dialog)
    focused(tool)
    assert editor.stored() == f"<p>One more</p><p>Two{link} now</p>"
    assert editor.failures == []


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("example.org", "https://example.org"),
        (" https://example.org/a b ", "https://example.org/a%20b"),
        ("HTTP://Example.org/A", "http://Example.org/A"),
        ("//example.org/a", None),
        ("example.org:8080/a?b=c#d", "https://example.org:8080/a?b=c#d"),
        ("tel:+1 202-555-0100", "tel:+1202-555-0100"),
        ("mailto:office@example.org", "mailto:office@example.org"),
        ("office@example.org", "Choose Email address"),
        ("javascript:alert(1)", "javascript:"),
        ("javascript:1", None),
        ("ftp://example.org", "ftp:"),
        ("data:text/html,x", "data:"),
        ("/admin", None),
        ("picnic sign-up", None),
        ("example", None),
        ("https://", None),
        ("https://someone:secret@example.org", None),
        ("https://:secret@example.org", None),
        ("https://example.org,", None),
        ("3.5", None),
        ("10:30", None),
        ("http://192.0.2.7/a", "http://192.0.2.7/a"),
        ("{{ parish_website }}", "A placeholder can't be typed here."),
        ("https://example.org/{{ family_code }}", "A placeholder can't be typed here."),
    ],
)
def test_what_a_web_address_may_be(page, component_origin, typed, stored):
    """What the sanitizer keeps is stored as it says; anything else is refused
    at the field, in words, and the dialog stays."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    address = dialog.get_by_role("textbox", name="Web address")
    address.fill(typed)
    before = dialog.bounding_box()
    page.keyboard.press("Enter")
    if stored and stored.startswith(("http", "tel:+", "mailto:")):
        hidden(dialog)
        assert editor.stored() == LINES.replace("Two", a(stored, "Two"))
        return
    error = dialog.locator("[data-link-web-error]")
    visible(error.get_by_text(stored or "That isn't a web address."))
    has_attribute(address, "aria-invalid", "true")
    focused(address)
    assert dialog.bounding_box() == before
    assert editor.source() == LINES
    # The next letter clears the mark.
    page.keyboard.type("x")
    has_text(error, "")
    assert address.get_attribute("aria-invalid") is None


def test_no_refusal_moves_anything_on_a_phone(page, component_origin):
    """Each has its room there too, where its words wrap (UI-R-011)."""
    editor = open_editor(page, component_origin, LINES, library=library(), width=320)
    editor.caret("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    words = dialog.get_by_label("Words to show")
    address = dialog.get_by_role("textbox", name="Web address")
    accept = dialog.get_by_role("button", name="Add link")
    words.fill("{{ family_url }}")
    address.fill("example")
    styled(page)
    before = (dialog.bounding_box(), address.evaluate("(node) => node.offsetTop"))
    accept.click()
    visible(dialog.get_by_text("The Family's own link can't go here."))
    words.fill("here")
    for typed in ("example", "javascript:x()", "office@example.org", "{{ a }}"):
        address.fill(typed)
        page.keyboard.press("Enter")
        has_attribute(address, "aria-invalid", "true")
        assert before == (
            dialog.bounding_box(),
            address.evaluate("(node) => node.offsetTop"),
        ), typed


@pytest.mark.parametrize(
    ("kind", "stored"),
    [
        ("Online giving page", "{{ online_giving_url }}"),
        ("Parish website", "{{ parish_website }}"),
        ("Sign-in page", "{{ generic_family_url }}"),
        ("Hosted file", "{{ file.sign-up }}"),
        ("Email address", "mailto:office@example.org"),
    ],
)
def test_the_other_places_a_link_can_go(page, component_origin, kind, stored):
    """Each is stored as its placeholder or scheme, opens again as itself, and
    choosing among them moves nothing."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    visible(dialog.get_by_text("Only an address, like example.org/picnic."))
    before = dialog.bounding_box()
    dialog.get_by_role("radio", name=kind).check()
    assert dialog.bounding_box() == before
    has_count(dialog.locator(".link-parts > .is-chosen"), 1)
    if kind == "Hosted file":
        why = dialog.locator("[data-link-why]")
        has_text(why, "Choose a file.")
        dialog.get_by_role("combobox", name=kind).select_option("Sign-up.pdf (PDF)")
        has_text(why, "")
    elif kind == "Email address":
        field = dialog.get_by_role("textbox", name=kind)
        field.fill("office")
        page.keyboard.press("Enter")
        visible(dialog.get_by_text("That isn't an email address."))
        field.fill("office@example.org")
    else:
        address = {
            "Online giving page": ImageLibrary.giving,
            "Parish website": ImageLibrary.website,
            "Sign-in page": "this site's sign-in page",
        }
        visible(dialog.locator(".is-chosen").get_by_text(address[kind]))
    assert dialog.bounding_box() == before
    dialog.get_by_role("button", name="Add link").click()
    hidden(dialog)
    assert editor.stored() == LINES.replace("Two", a(stored, "Two"))
    editor.press("Link")
    visible(dialog.get_by_role("heading", name="Change this link"))
    assert dialog.get_by_role("radio", name=kind).is_checked()
    if kind == "Hosted file":
        chosen = library().documents[0].token
        has_value(dialog.get_by_role("combobox", name=kind), f"/files/{chosen}")
    dialog.get_by_role("button", name="Change link").click()
    hidden(dialog)
    assert editor.stored() == LINES.replace("Two", a(stored, "Two"))


def test_an_unset_giving_page_is_said_to_be_the_website(page, component_origin):
    """The link is the giving page's all the same, for when one is set."""
    files = library()
    files.giving = ""
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_role("radio", name="Online giving page").check()
    visible(
        dialog.get_by_text(
            "Parish settings has no online giving page, so this link goes to the "
            "parish website, https://www.example.org, until one is set."
        )
    )
    dialog.get_by_role("button", name="Add link").click()
    hidden(dialog)
    assert a("{{ online_giving_url }}", "Two") in editor.stored()


def test_an_image_is_linked_and_its_description_says_where(page, component_origin):
    """The description names the link, so it is asked for and can't be empty;
    the image stays chosen, whichever tool comes next."""
    html = f"<p>One</p><p>{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.pane.locator("img").click()
    visible(dialog_of(page).get_by_text("select Cancel and then Link"))
    page.keyboard.press("Escape")
    hidden(page.get_by_role("dialog"))
    editor.press("Link")
    dialog = dialog_of(page)
    alt = dialog.get_by_label("The image's description")
    has_value(alt, "Lunch")
    focused(alt)
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    alt.fill(" ")
    has_text(dialog.locator("[data-link-why]"), "Describe the image.")
    alt.fill("{{ family_code }}")
    page.keyboard.press("Enter")
    visible(dialog.get_by_text("A description can't hold the Family's code or link."))
    alt.fill("Sign up for the picnic")
    page.keyboard.press("Enter")
    hidden(dialog)
    image = PICNIC.replace("Lunch", "Sign up for the picnic")
    linked = html.replace(PICNIC, a("https://example.org", image))
    assert editor.stored() == linked
    assert prepare_content(linked).text == (
        "One\n\n[Image: Sign up for the picnic]: https://example.org"
    )
    editor.caret("One")
    editor.pane.locator("img").evaluate(CHOOSE)
    has_text(editor.status, "This image is a link. Select Image or Link to change it.")
    # Never only decoration while it is a link.
    editor.press("Image")
    dialog.get_by_label("It's only decoration, so it needs no description").check()
    visible(dialog.get_by_text("This image is a link, so it needs a description"))
    page.keyboard.press("Escape")
    hidden(dialog)
    editor.press("Link")
    dialog.get_by_role("button", name="Remove link").click()
    hidden(dialog)
    assert editor.stored() == html.replace(PICNIC, image)
    assert editor.failures == []


@pytest.mark.parametrize(
    "html", ["<p>One %s Two</p>", "<p>%s<br></p>", "<p>%s</p><p><br></p>"]
)
def test_an_image_chosen_with_a_space_is_that_image(page, component_origin, html):
    """So it is with a line break or an empty line: its description is asked for,
    since a decorative image would be a link without a name."""
    image = PICNIC.replace("Lunch", "")
    editor = open_editor(page, component_origin, html % image, library=library())
    editor.pane.evaluate(FROM_IMAGE)
    editor.press("Link")
    dialog = dialog_of(page)
    alt = dialog.get_by_label("The image's description")
    visible(alt)
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    has_text(dialog.locator("[data-link-why]"), "Describe the image.")
    alt.fill("Sign up")
    page.keyboard.press("Enter")
    hidden(dialog)
    link = a("https://example.org", image.replace('alt=""', 'alt="Sign up"'))
    assert link in editor.stored()


def test_several_images_are_not_one_link(page, component_origin):
    """Without words nothing would name it, so the tool says why not; with a
    word among them they are a link."""
    html = f"<p>{PICNIC}{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.pane.evaluate(FROM_IMAGE)
    has_attribute(editor.tool("Link"), "aria-disabled", "true")
    editor.keys("k")
    has_text(editor.status, "A link goes on one image, or on words. Choose one image.")
    assert page.get_by_role("dialog").count() == 0
    assert editor.source() == html
    html = f"<p>{PICNIC}here{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.pane.evaluate(FROM_IMAGE)
    add(page, editor, "example.org")
    link = a("https://example.org", f"{PICNIC}here{PICNIC}")
    assert editor.stored() == f"<p>{link}</p>"


@pytest.mark.parametrize(
    "html",
    [
        "<p>Give now</p>",
        "<p><strong>Give now</strong></p>",
        "<p><em><strong>Give now</strong></em></p>",
        f"<p><strong>{PICNIC}</strong></p>",
    ],
)
def test_a_link_alone_in_its_paragraph_is_no_green_button(page, component_origin, html):
    """In an email a paragraph of one bold link becomes the button, so a link
    goes outside bold, and Bold on a link goes inside it."""
    editor = open_editor(page, component_origin, html, library=library())
    if "img" in html:
        editor.pane.locator("img").evaluate(CHOOSE)
    else:
        editor.select("Give now")
    add(page, editor, "example.org")
    stored = editor.stored()
    assert '<p><a href="https://example.org"' in stored
    has_count(page.locator("[data-editor-button]"), 0)
    if html == "<p>Give now</p>":
        editor.press("Bold")
        stored = editor.stored()
        assert "<strong>Give now</strong></a></p>" in stored
        has_count(page.locator("[data-editor-button]"), 0)
    sent = email_document(prepare_content(stored).html, family=True)
    assert "border-collapse:separate" not in sent


def test_new_words_in_bold_text_are_no_button_either(page, component_origin):
    """Even when the words round the link are deleted later."""
    editor = open_editor(
        page, component_origin, "<p><strong>Give</strong></p>", library=library()
    )
    editor.caret("Give")
    add(page, editor, "example.org", "here")
    editor.select("Give")
    page.keyboard.press("Delete")
    link = a("https://example.org", "<strong>here</strong>")
    assert editor.stored() == f"<p>{link}</p>"
    has_count(page.locator("[data-editor-button]"), 0)


@pytest.mark.parametrize("chosen", [True, False])
def test_a_bold_link_that_is_no_button_becomes_none(page, component_origin, chosen):
    """Written in the HTML source with a title it is a link; given another
    address it stays one, and the choice stays where it was."""
    link = a("https://old.example.org", "Write to us")
    link = link.replace(" rel=", ' title="Old" rel=')
    html = f"<p><strong>{link}</strong></p>"
    editor = open_editor(page, component_origin, html, library=library())
    has_count(page.locator("[data-editor-button]"), 0)
    if chosen:
        editor.select("to us")
    else:
        editor.caret("Write")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    has_text(editor.status, "Link changed.")
    new = a("https://example.org", "<strong>Write to us</strong>")
    assert editor.stored() == f"<p>{new}</p>"
    has_count(page.locator("[data-editor-button]"), 0)
    if chosen:
        assert editor.selected() == "to us"
    else:
        editor.type("X")
        assert "WriteX to us" in editor.stored()


def test_the_family_s_code_may_be_among_the_words(page, component_origin):
    """It stays visible there, unlike in an address or a description."""
    html = "<p>Your code: {{ family_code }}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("Your code", "family_code }}")
    add(page, editor, "example.org")
    link = a("https://example.org", "Your code: {{ family_code }}")
    assert editor.stored() == f"<p>{link}</p>"


def test_the_family_s_own_link_is_not_this_tool_s(page, component_origin):
    """Its button, a link to it and its written out address: the tool is
    unavailable, says to use Placeholder, and changes nothing."""
    own = a("{{ family_url }}", "your form")
    html = f"{EMAIL}<p>Open {own} here</p><p>Or go to {{{{ family_url }}}} now</p>"
    editor = open_editor(page, component_origin, html, library=library())
    words = "This is the Family's own link. To put one in, use Placeholder."
    tool = editor.tool("Link")
    for choose in (
        lambda: editor.caret("Begin your"),
        lambda: editor.select("Begin your renewal"),
        lambda: editor.caret("your fo"),
        lambda: editor.select("Open", "here"),
        lambda: editor.select("go to", "now"),
    ):
        choose()
        has_attribute(tool, "aria-disabled", "true")
        editor.keys("k")
        has_text(editor.status, words)
        assert page.get_by_role("dialog").count() == 0
    assert editor.source() == html
    # The reason goes as the caret leaves.
    editor.caret("Please")
    has_text(editor.status, "")
    available(tool)
    # Nor is it said or typed in the dialog.
    editor.caret("Please")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_label("Words to show").fill("{{ family_url }}")
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    page.keyboard.press("Enter")
    visible(dialog.get_by_text("The Family's own link can't go here."))
    page.keyboard.press("Escape")
    hidden(dialog)
    assert editor.source() == html


def test_several_paragraphs_are_not_one_link(page, component_origin):
    """The tool is unavailable over them, with the reason (UI-R-013)."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.select("more", "Two")
    has_attribute(editor.tool("Link"), "aria-disabled", "true")
    editor.tool("Link").click(force=True)
    has_text(
        editor.status, "A link goes on words in one paragraph. Choose fewer words."
    )
    editor.select("more")
    available(editor.tool("Link"))
    has_text(editor.status, "")


def test_a_link_takes_in_the_one_it_touches(page, component_origin):
    """No link inside a link, whichever part of one is chosen; spaces at the
    ends of the choice stay outside."""
    html = f"<p>See {a('https://old.example.org', 'our old site')} for more</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("site", "for ")
    editor.press("Link")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Add a link"))
    has_text(dialog.locator("[data-link-chosen]"), "our old site for")
    dialog.get_by_role("textbox", name="Web address").fill("new.example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    new = a("https://new.example.org", "our old site for")
    assert editor.stored() == f"<p>See {new} more</p>"


def test_an_address_of_the_source_s_own_stays(page, component_origin):
    """One that could not be typed is shown as it is and kept."""
    link = a("{{ parish_website }}/picnic", "Two")
    html = LINES.replace("Two", link)
    editor = open_editor(page, component_origin, html, library=library())
    editor.caret("Tw")
    editor.press("Link")
    dialog = dialog_of(page)
    has_value(
        dialog.get_by_role("textbox", name="Web address"), "{{ parish_website }}/picnic"
    )
    dialog.get_by_role("button", name="Change link").click()
    hidden(dialog)
    assert editor.source() == html


def test_words_over_a_line_break_are_shown_apart(page, component_origin):
    """In the dialog, as they read; what is stored keeps the line break."""
    html = "<p>One<br>two</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("One", "two")
    editor.press("Link")
    dialog = dialog_of(page)
    has_text(dialog.locator("[data-link-chosen]"), "One two")
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    assert editor.stored() == f"<p>{a('https://example.org', 'One<br>two')}</p>"
    editor.press("Link")
    has_text(dialog.locator("[data-link-chosen]"), "One two")


def test_files_of_one_name_are_told_apart(page, component_origin):
    """By their placeholder names, and only where a name repeats."""
    files = library()
    files.document("sign-up-2", "Sign-up.pdf")
    files.document("guide", "Guide.pdf")
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_role("radio", name="Hosted file").check()
    choice = dialog.get_by_role("combobox", name="Hosted file")
    choice.select_option("Sign-up.pdf (PDF, sign-up-2)")
    assert choice.locator("option").all_text_contents()[2:] == [
        "Sign-up.pdf (PDF, sign-up)",
        "Sign-up.pdf (PDF, sign-up-2)",
        "Guide.pdf (PDF)",
    ]
    dialog.get_by_role("button", name="Add link").click()
    hidden(dialog)
    assert a("{{ file.sign-up-2 }}", "Two") in editor.stored()


def test_a_file_deleted_or_renamed_meanwhile(page, component_origin):
    """Add link reads the library once more: a renamed file goes in by its new
    name, and a deleted one is said to be gone."""
    files = library()
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_role("radio", name="Hosted file").check()
    choice = dialog.get_by_role("combobox", name="Hosted file")
    choice.select_option("Sign-up.pdf (PDF)")
    [row] = files.documents
    files.documents.clear()
    dialog.get_by_role("button", name="Add link").click()
    why = dialog.locator("[data-link-why]")
    has_text(why, "That file is no longer in Hosted files. Choose another.")
    files.documents.append(row)
    page.keyboard.press("Escape")
    hidden(dialog)
    editor.press("Link")
    dialog.get_by_role("radio", name="Hosted file").check()
    choice.select_option("Sign-up.pdf (PDF)")
    row.slug = "picnic-form"
    dialog.get_by_role("button", name="Add link").click()
    hidden(dialog)
    assert a("{{ file.picnic-form }}", "Two") in editor.stored()


def test_a_refusal_s_link_leads_to_the_link_whose_file_is_gone(
    page, component_origin, monkeypatch
):
    """The error summary's link chooses its words, and Link then opens it and
    says what is wrong (UI-R-015)."""
    message = "{{ file.old-form }} does not match any hosted file."
    monkeypatch.setattr(
        hosted_file_content,
        "content_problems",
        lambda html, _text: [message] if "old-form" in html else [],
    )
    html = f"{EMAIL}<p>{a('{{ file.old-form }}', 'The form')}</p>"
    data = {
        "base_digest": "a" * 64,
        "subject": "Please answer",
        "html": html,
        "text": "",
        "generate_text": "on",
    }
    editor = open_editor(page, component_origin, html, data=data, library=library())
    page.locator("[data-error-summary] a").click()
    assert editor.selected() == "The form"
    editor.press("Link")
    dialog = dialog_of(page)
    assert dialog.get_by_role("radio", name="Hosted file").is_checked()
    visible(dialog.get_by_text("The file this link went to is no longer"))
    dialog.get_by_role("button", name="Remove link").click()
    hidden(dialog)
    assert editor.stored() == f"{EMAIL}<p>The form</p>"


def test_a_list_that_can_t_be_read_leaves_the_other_choices(page, component_origin):
    """The files are said to be out of reach; an address still works."""
    editor = open_editor(page, component_origin, LINES, library=library())
    page.route("**/admin/content/link-targets", lambda route: route.fulfill(status=503))
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_role("radio", name="Hosted file").check()
    visible(dialog.get_by_role("status").get_by_text("The files can't be shown"))
    dialog.get_by_role("radio", name="Parish website").check()
    visible(dialog.get_by_text("It goes to the parish website in Parish settings."))
    dialog.get_by_role("button", name="Add link").click()
    hidden(dialog)
    assert a("{{ parish_website }}", "Two") in editor.stored()


def test_a_double_click_on_the_tool_only_opens_the_dialog(page, component_origin):
    """The rest of it lands on what the dialog put under the pointer, and does
    nothing there (Remove link for one)."""
    html = LINES.replace("Two", a("https://example.org", "Two"))
    editor = open_editor(page, component_origin, html, library=library())
    styled(page)
    editor.caret("Tw")
    editor.press("Link")
    dialog = dialog_of(page)
    box = dialog.get_by_role("button", name="Remove link").bounding_box()
    page.keyboard.press("Escape")
    hidden(dialog)
    # Bring the tool under that place: it stays where the toolbar is put.
    tool = editor.tool("Link")
    tool.evaluate(
        """(node, [x, y]) => {
          const own = node.getBoundingClientRect();
          node.style.translate = `${x - own.left}px ${y - own.top}px`;
        }""",
        [box["x"], box["y"]],
    )
    page.mouse.dblclick(box["x"] + 12, box["y"] + box["height"] / 2)
    visible(dialog)
    assert editor.source() == html
    dialog.get_by_role("button", name="Remove link").click()
    hidden(dialog)
    assert editor.source() == LINES


def test_a_double_click_on_add_link_only_adds_it(page, component_origin):
    """The rest of it lands on the page the dialog has left, and opens nothing
    there, though Firefox moves the caret; the next click does."""
    html = f"{LINES}<p>{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.select("Two")
    editor.press("Link")
    dialog = dialog_of(page)
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    # Bring the image under the whole dialog, which is above it while open. The
    # CSP allows a sheet made by a script.
    page.evaluate(
        """() => {
          const sheet = new CSSStyleSheet();
          sheet.replaceSync(`[data-content-editor] img {position: fixed; inset: 0;
            width: 100vw; height: 100vh; max-width: none; z-index: 99}`);
          document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
        }"""
    )
    styled(page)
    dialog.get_by_role("button", name="Add link").dblclick()
    hidden(dialog)
    assert page.locator("dialog[open]").count() == 0
    assert a("https://example.org", "Two") in editor.stored()
    editor.pane.locator("img").click()
    visible(page.get_by_role("dialog", name="Change this image"))


def test_at_the_text_s_end_before_a_caret_is_placed(page, component_origin):
    """A link is added after the button, or after a link, that ends the text,
    and that one is left alone."""
    last = f"<p>See {a('https://example.org', 'this')}</p>"
    new = a("https://new.example.org", "here")
    for html, stored in (
        (EMAIL + BUTTON, f"{EMAIL}{BUTTON}<p>{new}</p>"),
        (last, last.replace("</p>", f"{new}</p>")),
        (f"<p>{PICNIC}</p>", f"<p>{PICNIC}</p><p>{new}</p>"),
    ):
        editor = open_editor(page, component_origin, html, library=library())
        add(page, editor, "new.example.org", "here")
        assert editor.stored() == stored


def test_a_report_email_s_introduction_links_no_hosted_file(page, component_origin):
    """It has the tool, without the choice its text may not hold."""
    page.goto(component_origin + NEW)
    page.get_by_role("button", name="Link", exact=True).click()
    dialog = page.get_by_role("dialog", name="Add a link")
    visible(dialog)
    names = dialog.get_by_role("radio").evaluate_all(
        "(nodes) => nodes.map((node) => node.value)"
    )
    assert names == ["web", "mail", "giving", "website"]
    dialog.get_by_label("Words to show").fill("our site")
    dialog.get_by_role("textbox", name="Web address").fill("example.org")
    page.keyboard.press("Enter")
    hidden(dialog)
    has_value(
        page.locator('textarea[name="html"]'),
        f"<p>{a('https://example.org', 'our site')}</p>",
    )


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_the_dialog_fits_and_passes_axe(page, component_origin, axe_source, width):
    """UI-A-002 at phone and laptop widths, in light and dark, with a refusal
    shown: nothing scrolls sideways, and the buttons are in view."""
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        html = f"<p>{a('https://example.org', PICNIC)}</p><p>Two</p>"
        editor = open_editor(page, component_origin, html, library=library())
        page.set_viewport_size({"width": width, "height": 740})
        tools = page.locator("[data-editor-frame]")
        assert tools.evaluate("(node) => node.scrollWidth <= node.clientWidth")
        editor.pane.locator("img").click()
        page.keyboard.press("Escape")
        hidden(page.get_by_role("dialog"))
        editor.press("Link")
        dialog = dialog_of(page)
        styled(page)
        dialog.get_by_role("textbox", name="Web address").fill("picnic")
        page.keyboard.press("Enter")
        visible(dialog.get_by_text("That isn't a web address."))
        for name in ("Cancel", "Change link", "Remove link"):
            box = dialog.get_by_role("button", name=name).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
            assert box["y"] + box["height"] <= 740
        body = dialog.locator(".dialog-body")
        assert body.evaluate("(node) => node.scrollWidth <= node.clientWidth")
        assert axe_violations(page, axe_source) == []


def test_nothing_of_the_dialog_is_posted(page, component_origin):
    """Its fields are not the form's, so typing there is no change."""
    editor = open_editor(page, component_origin, LINES, library=library())
    names = "() => [...new FormData(document.querySelector('form')).keys()]"
    before = page.evaluate(names)
    editor.press("Link")
    dialog_of(page).get_by_label("Words to show").fill("here")
    assert page.evaluate(names) == before


def test_the_default_s_sign_in_link_opens_as_that_choice(page, component_origin):
    """The link the default invitation has (#4400) is the Link tool's own, and
    changed to nothing else it stays byte for byte."""
    words = "{{ generic_family_url }}"
    html = f"{EMAIL}<p>Or go to {a(words, words)} now</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.caret("{{ generic")
    editor.press("Link")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Change this link"))
    assert dialog.get_by_role("radio", name="Sign-in page").is_checked()
    dialog.get_by_role("button", name="Change link").click()
    hidden(dialog)
    assert editor.source() == html
    assert editor.failures == []


def test_a_page_has_no_sign_in_choice(page, component_origin):
    """It lists no site address, and one in its source stays as it is."""
    html = LINES.replace("Two", a("{{ generic_family_url }}", "Two"))
    editor = open_editor(
        page, component_origin, html, kind="page", slot="welcome", library=library()
    )
    editor.caret("Tw")
    editor.press("Link")
    dialog = dialog_of(page)
    has_count(dialog.get_by_role("radio", name="Sign-in page"), 0)
    dialog.get_by_role("button", name="Change link").click()
    hidden(dialog)
    assert editor.source() == html
