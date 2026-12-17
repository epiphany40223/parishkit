"""The content editor's images: insert, change and remove (#3268, change B).

In real browsers, on the real editor and dialog templates, with the real
sanitizer behind the live preview. The writing area shows the real picture,
while the HTML source, which ``Editor.stored`` runs through the server's
sanitizer, holds only its placeholder. The list, the uploads and the pictures
are ``ImageLibrary``'s.
"""

import re

import pytest

from parishkit.stewardship.accounts import hosted_file_content

from .editor_tool_helpers import BUTTON, EMAIL, ImageLibrary, open_editor
from .report_email_editor_components import NEW
from .test_components import axe_violations
from .waits import (
    eventually,
    focused,
    has_attribute,
    has_count,
    has_text,
    has_value,
    hidden,
    recorded,
    styled,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

LINES = "<p>One more</p><p>Two</p>"
# Choose an image as Shift and an arrow key do.
CHOOSE = """(node) => {
  const range = document.createRange();
  range.selectNode(node);
  getSelection().removeAllRanges();
  getSelection().addRange(range);
}"""
PICNIC = '<img src="{{ file.picnic }}" alt="Lunch &amp; games" width="534">'


def library():
    """Three images: a photo, a smaller one and a little logo."""
    return ImageLibrary(("picnic", 1600, 840), ("garden", 400, 300), ("logo", 160, 160))


def dialog_of(page):
    """The dialog, open and with its list read."""
    dialog = page.get_by_role("dialog")
    visible(dialog)
    visible(dialog.get_by_role("radio", name=re.compile("pixels")).first)
    return dialog


def choose(dialog, name):
    """Choose one image in the list, by its name."""
    dialog.get_by_role("radio", name=re.compile(f"^{name}")).check()


def insert(page, editor, name="picnic", words="Lunch & games"):
    """Insert an image with a description at the caret."""
    editor.press("Image")
    dialog = dialog_of(page)
    choose(dialog, name)
    dialog.get_by_label("Description", exact=True).fill(words)
    dialog.get_by_role("button", name="Insert image").click()
    hidden(dialog)


def picture(editor):
    """What the writing area's one picture shows and how wide it is."""
    return editor.pane.locator("img").evaluate(
        "(node) => ({src: node.getAttribute('src'), "
        "width: Math.round(node.getBoundingClientRect().width), "
        "whole: node.naturalWidth > 0})"
    )


def test_an_image_is_inserted_changed_and_removed(page, component_origin):
    """The whole life of an image. The real picture is on the sheet, as wide
    as the email's text, the source has its placeholder alone, and Undo and
    Redo take each step back and again."""
    files = library()
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.caret("One")
    insert(page, editor)
    has_text(editor.status, "Image inserted.")
    inserted = f"<p>One</p><p>{PICNIC}</p><p> more</p><p>Two</p>"
    assert editor.stored() == inserted
    visible(editor.pane.locator("img"))
    page.wait_for_load_state("networkidle")
    assert picture(editor) == {
        "src": f"/files/{files.files[0].token}",
        "width": 534,
        "whole": True,
    }
    focused(editor.pane)
    # Its size and description, by choosing it.
    editor.pane.locator("img").click()
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Change this image"))
    assert dialog.get_by_role("radio", name=re.compile("^picnic")).is_checked()
    assert dialog.get_by_label("Description", exact=True).input_value() == (
        "Lunch & games"
    )
    assert dialog.get_by_role("radio", name="Full width").is_checked()
    dialog.get_by_text("Medium", exact=True).click()
    dialog.get_by_label("It's only decoration, so it needs no description").check()
    dialog.get_by_role("button", name="Change image").click()
    hidden(dialog)
    has_text(editor.status, "Image changed.")
    changed = inserted.replace(
        PICNIC, '<img src="{{ file.picnic }}" alt="" width="340">'
    )
    assert editor.stored() == changed
    # And away.
    editor.press("Image")
    dialog_of(page).get_by_role("button", name="Remove image").click()
    hidden(page.get_by_role("dialog"))
    has_text(editor.status, "Image removed.")
    assert "<img" not in editor.stored()
    for source in (changed, inserted, LINES):
        editor.press("Undo")
        assert editor.source() == source
    for source in (inserted, changed):
        editor.press("Redo")
        assert editor.source() == source
    # The picture was never asked for by its placeholder.
    assert all(asked == "list" for asked in files.asked)
    assert editor.failures == []


@pytest.mark.parametrize("target", ["Remove image", "image-card", "image-decoration"])
def test_a_double_click_on_an_image_only_opens_the_dialog(
    page, component_origin, target
):
    """Its second click lands on what the dialog put under the pointer, and
    does nothing there; a click of its own then works."""
    lines = "<p>Words</p>" * 30
    html = f"{lines}<p>{PICNIC}</p>{lines}"
    editor = open_editor(page, component_origin, html, library=library())
    styled(page)
    image = editor.pane.locator("img")
    image.click()
    dialog = dialog_of(page)
    spot = {
        "Remove image": dialog.get_by_role("button", name="Remove image"),
        "image-card": dialog.locator(".image-card").nth(1),
        "image-decoration": dialog.locator("[data-image-decoration]"),
    }[target]
    box = spot.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.keyboard.press("Escape")
    hidden(dialog)
    # Bring the picture under that place.
    place = image.bounding_box()
    page.mouse.move(x, y)
    page.mouse.wheel(0, place["y"] + place["height"] / 2 - y)
    eventually(
        page,
        "([x, y]) => document.elementFromPoint(x, y)?.nodeName",
        "IMG",
        arg=[x, y],
    )
    page.mouse.click(x, y)
    visible(dialog_of(page).get_by_role("heading", name="Change this image"))
    page.mouse.down(click_count=2)
    page.mouse.up(click_count=2)
    assert dialog.get_by_role("radio", name=re.compile("^picnic")).is_checked()
    assert not dialog.locator("[data-image-decoration]").is_checked()
    has_value(dialog.get_by_label("Description", exact=True), "Lunch & games")
    assert editor.source() == html
    dialog.get_by_role("button", name="Remove image").click()
    hidden(dialog)
    assert editor.stored() == lines * 2


def test_a_double_tap_on_an_image_only_opens_the_dialog(page, component_origin):
    """A browser may count a second tap as a first click, so one that comes
    with the dialog is told by its time; the same tap by a mouse counts."""
    html = f"{LINES}<p>{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    tap = """(image, pointerType) => {
      image.click();
      const tap = {bubbles: true, cancelable: true, detail: 1, pointerType};
      document.querySelector("[data-image-remove]")
        .dispatchEvent(new PointerEvent("click", tap));
      return document.querySelector(".image-dialog").open;
    }"""
    assert editor.pane.locator("img").evaluate(tap, "touch")
    assert editor.source() == html
    page.keyboard.press("Escape")
    hidden(page.get_by_role("dialog"))
    assert not editor.pane.locator("img").evaluate(tap, "mouse")
    assert editor.stored() == LINES


def test_an_image_at_the_text_s_end_is_not_chosen_by_itself(page, component_origin):
    """Before a caret is placed, Image inserts another after it."""
    html = f"{LINES}<p>{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.press("Image")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Insert an image"))
    choose(dialog, "garden")
    dialog.get_by_label("Description", exact=True).fill("Roses")
    dialog.get_by_role("button", name="Insert image").click()
    hidden(dialog)
    assert editor.stored() == (
        f'{html}<p><img src="{{{{ file.garden }}}}" alt="Roses" width="400"></p>'
    )


def test_a_description_goes_with_its_image(page, component_origin):
    """Another image starts without one; words typed before any is chosen
    stay, and the image in the text gets its own back."""
    html = f"{LINES}<p>{PICNIC}</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.caret("Two")
    editor.press("Image")
    dialog = dialog_of(page)
    words = dialog.get_by_label("Description", exact=True)
    words.fill("Lunch at the picnic")
    choose(dialog, "picnic")
    has_value(words, "Lunch at the picnic")
    choose(dialog, "logo")
    has_value(words, "")
    has_attribute(
        dialog.get_by_role("button", name="Insert image"), "aria-disabled", "true"
    )
    page.keyboard.press("Escape")
    hidden(dialog)
    editor.pane.locator("img").click()
    dialog_of(page)
    words.fill("Supper")
    choose(dialog, "garden")
    has_value(words, "")
    choose(dialog, "picnic")
    has_value(words, "Lunch & games")


def test_pictures_are_asked_for_as_they_come_into_view(page, component_origin):
    """A full library costs a few files on opening, not all of them, and a
    card has its picture's room before that comes."""
    files = ImageLibrary(*((f"photo-{n}", 400, 300) for n in range(100)))
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.press("Image")
    dialog = dialog_of(page)
    styled(page)
    page.wait_for_load_state("networkidle")
    assert 4 <= len(files.shown) <= 16, files.shown
    last = dialog.locator(".image-card img").last
    room = last.evaluate("(node) => [node.offsetWidth, node.offsetHeight]")
    assert room[0] > 60 and abs(room[0] * 3 / 4 - room[1]) <= 1
    last.scroll_into_view_if_needed()
    eventually(
        page,
        "() => [...document.querySelectorAll('.image-card img')].pop()"
        ".naturalWidth > 0",
    )
    assert "photo-99" in files.shown and "photo-50" not in files.shown
    assert last.evaluate("(node) => [node.offsetWidth, node.offsetHeight]") == room


def test_focus_in_the_list_survives_an_upload(page, component_origin):
    """The list is drawn anew when an upload ends, and the keyboard is then on
    the new image rather than nowhere."""
    files = library()
    editor = open_editor(page, component_origin, LINES, library=files)
    held = []
    page.route("**/admin/parish/files/uploads/", lambda route: held.append(route))
    editor.press("Image")
    dialog = dialog_of(page)
    sample = {"name": "Choir.png", "mimeType": "image/png", "buffer": b"sample"}
    dialog.locator("[data-image-file]").set_input_files(sample)
    has_text(dialog.locator("[data-image-upload-line]"), "Uploading…")
    # The shared working mark, from the template.
    has_count(dialog.locator("[data-image-upload-line] > .spinner"), 1)
    dialog.get_by_role("radio", name=re.compile("^garden")).focus()
    recorded(page, held, 1)
    files.answer = ("Choir.png", 900, 600)
    files._upload(held[0])
    new = dialog.get_by_role("radio", name=re.compile("^Choir"))
    focused(new)
    assert new.is_checked()


def test_everything_works_from_the_keyboard(page, component_origin):
    """The tool, the list, the description, the size and the buttons, then
    Undo; focus comes back to the text, and after Cancel to the tool."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.caret("Two")
    image = editor.tool("Image")
    image.focus()
    page.keyboard.press("Enter")
    dialog = dialog_of(page)
    focused(dialog.get_by_role("heading", name="Insert an image"))
    page.keyboard.press("Escape")
    hidden(dialog)
    focused(image)
    page.keyboard.press("Enter")
    dialog_of(page)
    page.keyboard.press("Tab")
    focused(dialog.get_by_role("button", name="Upload an image"))
    page.keyboard.press("Tab")
    page.keyboard.press("Space")
    page.keyboard.press("ArrowDown")
    assert dialog.get_by_role("radio", name=re.compile("^garden")).is_checked()
    page.keyboard.press("Tab")
    page.keyboard.type("Roses")
    page.keyboard.press("Enter")
    hidden(dialog)
    focused(editor.pane)
    garden = '<p><img src="{{ file.garden }}" alt="Roses" width="400"></p>'
    assert editor.stored() == LINES + garden
    # The caret is on the next line, and what is typed goes there.
    editor.type("Come")
    assert editor.stored() == LINES + garden + "<p>Come</p>"
    # Arrow keys reach the image: the line says what it is, and Enter opens it.
    editor.pane.locator("img").evaluate(CHOOSE)
    has_text(editor.status, "This is an image. Select Image to change or remove it.")
    has_attribute(editor.tool("Bold"), "aria-disabled", "true")
    has_attribute(editor.tool("Heading"), "aria-disabled", "true")
    page.keyboard.press("Enter")
    visible(dialog_of(page).get_by_role("heading", name="Change this image"))
    page.keyboard.press("Escape")
    hidden(dialog)
    # Still chosen, so Delete takes it away, and Undo brings it back.
    page.keyboard.press("Delete")
    assert "<img" not in editor.stored()
    editor.keys("z")
    assert editor.stored() == LINES + garden + "<p>Come</p>"
    assert editor.failures == []


def test_insert_waits_for_an_image_and_its_description(page, component_origin):
    """Insert says what is missing, a size that can't differ is not offered,
    and a description of spaces is none."""
    editor = open_editor(page, component_origin, LINES, library=library())
    editor.press("Image")
    dialog = dialog_of(page)
    accept = dialog.get_by_role("button", name="Insert image")
    why = dialog.locator("[data-image-why]")
    has_text(why, "Choose an image.")
    has_attribute(accept, "aria-disabled", "true")
    accept.click(force=True)
    visible(dialog)
    choose(dialog, "logo")
    has_text(why, "Describe the image, or say it's only decoration.")
    assert dialog.get_by_role("radio", name="Small").is_checked()
    assert dialog.get_by_role("radio", name="Medium").is_disabled()
    assert dialog.get_by_role("radio", name="Full width").is_disabled()
    assert "160 pixels wide" in dialog.locator("[data-image-size-help]").inner_text()
    dialog.get_by_label("Description", exact=True).fill("   ")
    has_attribute(accept, "aria-disabled", "true")
    decoration = dialog.get_by_label("It's only decoration, so it needs no description")
    decoration.check()
    has_text(why, "")
    assert dialog.get_by_label("Description", exact=True).is_disabled()
    choose(dialog, "picnic")
    assert dialog.get_by_role("radio", name="Full width").is_checked()
    choose(dialog, "logo")
    accept.click()
    hidden(dialog)
    assert '<img src="{{ file.logo }}" alt="" width="160">' in editor.stored()


def test_a_list_that_can_t_be_read_says_so(page, component_origin):
    """The dialog waits for the list in words, then says it can't be shown; an
    image in the text can still be removed."""
    editor = open_editor(
        page, component_origin, f"{LINES}<p>{PICNIC}</p>", library=library()
    )
    held = []
    page.route("**/admin/content/images", lambda route: held.append(route))
    editor.pane.locator("img").click()
    dialog = page.get_by_role("dialog")
    why = dialog.locator("[data-image-why]")
    has_text(why, "Loading the images…")
    held[0].fulfill(status=503)
    visible(dialog.get_by_text("The images can't be shown just now."))
    has_text(why, "Choose an image.")
    visible(dialog.get_by_text("sign in again if you were signed out"))
    dialog.get_by_role("button", name="Remove image").click()
    hidden(dialog)
    assert editor.stored() == LINES


def test_an_upload_is_chosen_and_stays_when_the_dialog_is_cancelled(
    page, component_origin
):
    """An upload joins the list, chosen; Cancel leaves the text alone and says
    where the image is."""
    files = library()
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.press("Image")
    dialog = dialog_of(page)
    files.answer = ("Choir.png", 900, 600)
    sample = {"name": "Choir.png", "mimeType": "image/png", "buffer": b"sample"}
    dialog.locator("[data-image-file]").set_input_files(sample)
    line = dialog.locator("[data-image-upload-line]")
    has_text(line, "Choir.png uploaded and chosen.")
    assert dialog.get_by_role("radio", name=re.compile("^Choir")).is_checked()
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    has_text(editor.status, "The image you uploaded stays in Hosted files.")
    assert editor.source() == LINES
    insert(page, editor, "Choir", "The choir")
    assert '<img src="{{ file.choir }}" alt="The choir" width="534">' in editor.stored()
    assert files.uploads == 1


def test_cancel_during_an_upload_promises_nothing(page, component_origin):
    """It may still be refused, so the image is not said to be there."""
    editor = open_editor(page, component_origin, LINES, library=library())
    held = []
    page.route("**/admin/parish/files/uploads/", lambda route: held.append(route))
    editor.press("Image")
    dialog = dialog_of(page)
    sample = {"name": "Choir.png", "mimeType": "image/png", "buffer": b"sample"}
    dialog.locator("[data-image-file]").set_input_files(sample)
    recorded(page, held, 1)
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    has_text(editor.status, "If the upload finishes, the image stays in Hosted files.")


def test_a_refused_upload_says_why_and_moves_nothing(page, component_origin):
    """Each refusal takes the place of the line about uploading, at 320 px
    too (UI-R-011): an iPhone photo, a document, an empty file, one that is
    too large, a server that can't answer and a full library."""
    files = library()
    for width in (1280, 320):
        files.full = False
        editor = open_editor(page, component_origin, LINES, library=files, width=width)
        editor.press("Image")
        dialog = dialog_of(page)
        styled(page)
        line = dialog.locator("[data-image-upload-line]")
        grid = dialog.locator("[data-image-list]")
        place = grid.bounding_box()
        photo = {"name": "a.heic", "mimeType": "image/heic", "buffer": b"photo"}
        for answer, words in (
            ("heic", "save or export it as a JPEG"),
            ("type", "isn't a JPEG, PNG or GIF"),
            ("animated", "upload a still image"),
            ("image", "16 million pixels"),
            (413, "no larger than 10 MB"),
            (503, "Try again in a moment"),
        ):
            files.answer = answer
            dialog.locator("[data-image-file]").set_input_files(photo)
            visible(line.get_by_text(words))
            assert grid.bounding_box() == place, (width, answer)
        before = files.uploads
        dialog.locator("[data-image-file]").set_input_files(photo | {"buffer": b""})
        visible(line.get_by_text("That file is empty"))
        assert files.uploads == before
        page.keyboard.press("Escape")
        files.full = True
        editor.press("Image")
        visible(line.get_by_text("Hosted files is full"))
        upload = dialog.get_by_role("button", name="Upload an image")
        has_attribute(upload, "aria-disabled", "true")
        assert grid.bounding_box() == place
        # What is there can still be chosen.
        choose(dialog, "garden")
        assert editor.failures == []


def test_a_file_deleted_or_renamed_meanwhile(page, component_origin):
    """Insert looks once more: a renamed image goes in by its new name, and a
    deleted one is said to be gone, with the dialog still open."""
    files = library()
    editor = open_editor(page, component_origin, LINES, library=files)
    editor.press("Image")
    dialog = dialog_of(page)
    dialog.get_by_label("Description", exact=True).fill("Lunch")
    choose(dialog, "picnic")
    files.files[0].slug = "summer-picnic"
    dialog.get_by_role("button", name="Insert image").click()
    hidden(dialog)
    assert "{{ file.summer-picnic }}" in editor.stored()
    editor.caret("Two")
    editor.press("Image")
    dialog_of(page)
    dialog.get_by_label("Description", exact=True).fill("Roses")
    choose(dialog, "garden")
    del files.files[1]
    dialog.get_by_role("button", name="Insert image").click()
    has_text(
        dialog.locator("[data-image-why]"),
        "That image is no longer in Hosted files. Choose another.",
    )
    assert dialog.get_by_role("radio", name=re.compile("^garden")).count() == 0
    choose(dialog, "logo")
    dialog.get_by_role("button", name="Insert image").click()
    hidden(dialog)
    assert "{{ file.logo }}" in editor.stored()


def test_an_image_that_is_gone_keeps_its_place(page, component_origin):
    """Its box and its description stand for it, other changes leave it alone,
    and the dialog offers another or Remove."""
    gone = LINES + PICNIC.replace("picnic", "old-photo").join(("<p>", "</p>"))
    files = library()
    editor = open_editor(page, component_origin, gone, library=files)
    image = editor.pane.locator("img")
    assert image.get_attribute("src") is None
    assert image.bounding_box()["height"] >= 64
    editor.caret("Two")
    editor.type("!")
    assert editor.stored() == gone.replace("Two", "Two!")
    image.click()
    dialog = dialog_of(page)
    has_text(
        dialog.locator("[data-image-why]"),
        "This image is no longer in Hosted files. Choose another, or remove it.",
    )
    choose(dialog, "garden")
    dialog.get_by_role("button", name="Change image").click()
    hidden(dialog)
    assert '<img src="{{ file.garden }}" alt="Lunch &amp; games" width="400">' in (
        editor.stored()
    )


def test_a_refusal_s_link_chooses_the_image_it_names(
    page, component_origin, monkeypatch
):
    """The error summary's link leads to the image that is gone, and Image then
    opens it (UI-R-015)."""
    gone = PICNIC.replace("picnic", "old-photo")
    message = "The image old-photo is no longer in Hosted files. Choose another."
    monkeypatch.setattr(
        hosted_file_content,
        "content_problems",
        lambda html, _text: [message] if "<img" in html else [],
    )
    html = f"{EMAIL}<p>{PICNIC}</p><p>{gone}</p>"
    data = {
        "base_digest": "a" * 64,
        "subject": "Please answer",
        "html": html,
        "text": "",
        "generate_text": "on",
    }
    editor = open_editor(page, component_origin, html, data=data, library=library())
    page.locator("[data-error-summary] a").click()
    editor.press("Image")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Change this image"))
    has_text(
        dialog.locator("[data-image-why]"),
        "This image is no longer in Hosted files. Choose another, or remove it.",
    )
    dialog.get_by_role("button", name="Remove image").click()
    hidden(dialog)
    assert editor.stored() == f"{EMAIL}<p>{PICNIC}</p>"


@pytest.mark.parametrize(
    "message",
    [
        "Email text: The image picnic is no longer in Hosted files. Choose another "
        "image, or remove it.",
        "Email text: {{ family_code }} can't be in an image's description.",
    ],
)
def test_a_preview_refused_in_place_leads_to_its_image(page, component_origin, message):
    """The writing area is not drawn anew then, so the image still looks well;
    the link chooses it, not another, and Image opens it."""
    other = '<img src="{{ file.image }}" alt="Other" width="100">'
    wrong = PICNIC.replace("Lunch", "{{ family_code }}")
    html = f"<p>{other}</p><p>Words</p><p>{wrong}</p><p>End</p>"
    files = library()
    files.files.append(files.file("image", 100, 100))
    editor = open_editor(page, component_origin, html, library=files)
    del files.files[0]
    page.evaluate(
        """(words) => {
          const link = document.createElement('a');
          link.href = '#content-editor-pane';
          link.textContent = words;
          const box = document.createElement('div');
          box.dataset.errorSummary = '';
          box.append(link);
          document.querySelector('form').before(box);
        }""",
        message,
    )
    page.locator("[data-error-summary] a").click()
    editor.press("Image")
    dialog = dialog_of(page)
    visible(dialog.get_by_role("heading", name="Change this image"))
    has_value(
        dialog.get_by_label("Description", exact=True), "{{ family_code }} & games"
    )
    has_text(
        dialog.locator("[data-image-why]"),
        "This image is no longer in Hosted files. Choose another, or remove it.",
    )


def test_an_image_chosen_among_words_says_what_it_is(page, component_origin):
    """As on a line of its own: the line says so and Bold waits."""
    html = f"<p>Beside {PICNIC} words</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.pane.locator("img").evaluate(CHOOSE)
    has_text(editor.status, "This is an image. Select Image to change or remove it.")
    has_attribute(editor.tool("Bold"), "aria-disabled", "true")
    editor.caret("words")
    has_text(editor.status, "")
    assert editor.tool("Bold").get_attribute("aria-disabled") is None


ROUND_TRIPS = [
    f"<p>Before</p>\n<p>{PICNIC}</p><p>After</p>",
    '<p>Beside <img alt="A &lt;sign&gt;" src="{{file.logo}}"> words</p>',
    '<h2><img src="{{ file.logo }}" alt=""></h2><ul><li>One</li></ul>',
    '<p><a href="https://example.org/" rel="noopener noreferrer">'
    '<img src="{{ file.logo }}" alt="Our site" width="120"></a></p><p>Words</p>',
    '<p><img src="{{ file.logo }}"></p><p>No description</p>',
]


@pytest.mark.parametrize("html", ROUND_TRIPS)
def test_the_stored_source_survives_a_round_trip(page, component_origin, html):
    """Opening a text with an image, changing other words and undoing that
    leaves the source byte for byte, and no change ever writes the public
    link, whatever the browser's own editing does beside the image."""
    files = library()
    editor = open_editor(page, component_origin, html, library=files)
    assert editor.source() == html
    editor.pane.press("ControlOrMeta+a")
    editor.press("Italic")
    assert "/files/" not in editor.source()
    assert editor.source().count("{{ file.") + editor.source().count("{{file.") == 1
    while editor.source() != html:
        editor.press("Undo")
    editor.pane.evaluate(
        """(pane) => {
          const range = document.createRange();
          range.setStartAfter(pane.querySelector('img'));
          pane.focus();
          getSelection().removeAllRanges();
          getSelection().addRange(range);
        }"""
    )
    editor.type("x")
    source = editor.stored()
    assert "/files/" not in source and "data-" not in source and "x" in source
    page.keyboard.press("Backspace")
    assert editor.source() == html
    assert not [asked for asked in files.asked if asked != "list"]


def test_an_address_is_never_stored(page, component_origin):
    """An image without its placeholder, however it got there, is left out."""
    editor = open_editor(
        page, component_origin, f"{LINES}<p>{PICNIC}</p>", library=library()
    )
    editor.pane.locator("img").evaluate("(node) => delete node.dataset.source")
    editor.caret("Two")
    editor.type("!")
    assert editor.stored() == "<p>One more</p><p>Two!</p>"


@pytest.mark.parametrize("after", ["", " words"])
def test_a_space_typed_after_an_image_at_a_line_s_start_stays(
    page, component_origin, after
):
    """An image that starts a line is not its edge (#3348): a space typed
    right after it stays, in the writing area and in the source."""
    html = f"<p>{PICNIC}{after}</p><p>Two</p>"
    editor = open_editor(page, component_origin, html, library=library())
    editor.pane.evaluate(
        """(pane) => {
          const range = document.createRange();
          range.setStartAfter(pane.querySelector('img'));
          pane.focus();
          getSelection().removeAllRanges();
          getSelection().addRange(range);
        }"""
    )
    editor.type(" and more")
    # Read exactly: has_text would close up the very space this is about.
    assert editor.pane.locator("p").first.text_content() == f" and more{after}"
    assert editor.stored() == f"<p>{PICNIC} and more{after}</p><p>Two</p>"


@pytest.mark.parametrize("html", [f"<p>{PICNIC} words</p>", f"<p>Words {PICNIC}</p>"])
def test_a_space_beside_an_image_stays_when_another_line_changes(
    page, component_origin, html
):
    """Opening the text must not trim it (#3348): the next change stores it."""
    editor = open_editor(page, component_origin, html + "<p>End</p>", library=library())
    editor.caret("End")
    editor.type("ing")
    assert editor.stored() == html + "<p>Ending</p>"


@pytest.mark.parametrize(
    ("words", "before"),
    [("Begin your", BUTTON), ("Point", "<ul><li>Point</li><li>Next</li></ul>")],
)
def test_an_image_never_goes_into_the_button_or_a_list(
    page, component_origin, words, before
):
    """It comes after them, on a line of its own, and the button stays one."""
    editor = open_editor(
        page, component_origin, before + "<p>End</p>", library=library()
    )
    editor.caret(words)
    insert(page, editor)
    assert editor.stored() == f"{before}<p>{PICNIC}</p><p>End</p>"


def test_a_width_written_by_hand_stays_until_a_size_is_chosen(page, component_origin):
    """A change of the description alone keeps it. One wider than the text,
    as Hosted files once copied it, becomes Full width."""
    files = library()
    for width, kept in (("300", "300"), ("600", "534")):
        html = f'<p><img src="{{{{ file.picnic }}}}" alt="Lunch" width="{width}"></p>'
        editor = open_editor(page, component_origin, html, library=files)
        editor.pane.locator("img").click()
        dialog = dialog_of(page)
        dialog.get_by_label("Description", exact=True).fill("Supper")
        dialog.get_by_role("button", name="Change image").click()
        hidden(dialog)
        assert f'alt="Supper" width="{kept}"' in editor.stored()


def test_a_page_has_wider_images_and_a_report_email_none(page, component_origin):
    """Full width is 640 on a Family page, an image fits itself to the narrower
    sign-in card, and an Introduction, which can't hold one, has no tool."""
    for slot, shown in (("welcome", 640), ("pre_start", 398)):
        editor = open_editor(
            page,
            component_origin,
            "<p>Hello</p>",
            kind="page",
            slot=slot,
            library=library(),
        )
        editor.caret("Hello")
        insert(page, editor)
        assert 'width="640"' in editor.stored()
        assert picture(editor)["width"] == shown
    page.goto(component_origin + NEW)
    visible(page.get_by_role("button", name="Placeholder", exact=True))
    assert page.get_by_role("button", name="Image", exact=True).count() == 0
    assert page.locator("template[data-image-dialog]").count() == 0


def test_the_source_s_image_is_drawn_after_an_edit_of_it(page, component_origin):
    """The live preview's answer carries the link for the writing area, and the
    source keeps what was typed."""
    editor = open_editor(page, component_origin, LINES, library=library())
    page.locator("[data-html-source] > summary").click()
    html = f"<p>{PICNIC}</p>"
    page.locator('textarea[name="html"]').fill(html)
    has_attribute(page.locator("[data-visual-content]"), "aria-busy", "true")
    has_attribute(page.locator("[data-visual-content]"), "aria-busy", "false")
    assert picture(editor)["src"].startswith("/files/")
    assert editor.source() == html


WHOLE_CARDS = """(cards) => cards.length > 2 && cards.every((card) => {
  const box = card.getBoundingClientRect();
  const size = card.querySelector('.image-card-size').getBoundingClientRect();
  return size.height > 0 && size.bottom <= box.bottom
    && cards.every((other) => {
      const next = other.getBoundingClientRect();
      return other === card || next.top >= box.bottom || next.bottom <= box.top
        || next.left >= box.right || next.right <= box.left;
    });
})"""


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_the_dialog_fits_and_passes_axe(page, component_origin, axe_source, width):
    """UI-A-002 at phone and laptop widths, in light and dark: nothing scrolls
    sideways, and the buttons are in view without scrolling."""
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        html = EMAIL + f"<p>{PICNIC}</p>"
        editor = open_editor(page, component_origin, html, library=library())
        page.set_viewport_size({"width": width, "height": 740})
        editor.pane.locator("img").click()
        dialog = dialog_of(page)
        styled(page)
        page.wait_for_load_state("networkidle")
        for name in ("Cancel", "Change image", "Remove image"):
            box = dialog.get_by_role("button", name=name).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
            assert box["y"] + box["height"] <= 740
        body = dialog.locator(".dialog-body")
        assert body.evaluate("(node) => node.scrollWidth <= node.clientWidth")
        # Each card holds its picture, name and size, and covers no other.
        assert dialog.locator(".image-card").evaluate_all(WHOLE_CARDS)
        assert axe_violations(page, axe_source) == []


def test_nothing_of_the_dialog_is_posted(page, component_origin):
    """Its fields are not the form's, so a choice is no change to the text."""
    editor = open_editor(page, component_origin, LINES, library=library())
    names = "() => [...new FormData(document.querySelector('form')).keys()]"
    before = page.evaluate(names)
    editor.press("Image")
    choose(dialog_of(page), "picnic")
    assert page.evaluate(names) == before
    assert "image-dialog-choice" not in before
