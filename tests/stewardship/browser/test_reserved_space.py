"""No blank room before it is needed, and nothing moves when it is (#3425).

The resolution question on a Mail message page holds one prompt line until
an answer is chosen, and each answer then opens below the radio buttons. A
Campaign images slot with no image holds one line; its preview opens in the
review dialog, and the image, once applied, above the slot's controls with
the page scrolled by as much. Each test measures that room and that what the
reader is using stays put (UI-R-011), at a desktop and a phone width.
"""

import pytest

from .artwork_components import EMPTY, PAGE, REMOVAL, STEP
from .delivery_components import REPORT_EMAIL
from .review_helpers import answer_reviews
from .test_artwork_dialog import FOCUSED, dialog_of, png, said, slot
from .test_components import axe_violations
from .test_image_scheme_pair import is_image, serve_images
from .waits import eventually, hidden, painted, recorded, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
WINDOWS = {1366: 768, 320: 720}
BANNER = "Banner (top of the Family emails only)"
FITS = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"

# The places in the document of the question's heading, legend and radio
# buttons, hidden ones left out.
QUESTION = """() => [...document.querySelectorAll(
    '#outcome-heading, .choice-question legend, .choice-options input')]
  .filter((node) => node.checkVisibility()).map((node) => {
    const box = node.getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY, box.width, box.height];
  })"""
# The question's slot: its height, the height of the part it shows, the
# height of one of the prompt's lines, and its distance from the radio
# buttons' end.
SLOT = """() => {
  const slot = document.querySelector('.choice-slot');
  const shown = [...slot.children].filter((node) => node.checkVisibility());
  const box = slot.getBoundingClientRect();
  return {
    height: box.height,
    parts: shown.length,
    part: shown[0].getBoundingClientRect().height,
    line: parseFloat(getComputedStyle(slot.querySelector('p')).lineHeight),
    below: box.top - slot.previousElementSibling.getBoundingClientRect().bottom,
  };
}"""
# Each page's answers: the radio buttons to choose in turn, each then
# changed for the next, and the form they open (none for a question that
# asks another).
QUESTIONS = {
    REPORT_EMAIL: [
        ("Yes, it was sent", "reached"),
        ("No, or I can't tell", "not_reached"),
        ("Yes, it was sent", "reached"),
    ],
    "/delivery": [
        ("It was not sent", None),
        ("Yes", "resend"),
        ("No", "not_sent"),
        ("It was sent", "sent"),
        ("I can't tell yet", "unsure"),
        ("It was not sent", "not_sent"),
    ],
    "/delivery-notice": [
        ("It was sent", "sent"),
        ("It was not sent", "not_sent"),
        ("I can't tell yet", "unsure"),
    ],
    "/delivery-failed": [("Yes", "send_again"), ("No", "keep_failed")],
}


def radio(page, name):
    """The radio button named ``name``."""
    return page.get_by_role("radio", name=name, exact=True)


@pytest.mark.parametrize("width", WINDOWS)
@pytest.mark.parametrize("path", QUESTIONS)
def test_an_answer_opens_below_a_question_that_never_moves(
    page, component_origin, axe_source, path, width
):
    """Before a choice the slot is the prompt's one line (two on a phone).
    Each answer, chosen or changed, fills the slot exactly, in the same
    place below the radio buttons, with the page no wider; the heading, the
    question and every radio button stay where they were."""
    page.set_viewport_size({"width": width, "height": WINDOWS[width]})
    page.goto(component_origin + path)
    visible(page.locator("#outcome-heading"))
    before = page.evaluate(QUESTION)
    empty = page.evaluate(SLOT)
    assert empty["parts"] == 1
    assert empty["height"] <= (1 if width == 1366 else 2) * empty["line"] + 1, empty
    assert axe_violations(page, axe_source) == []
    for name, choice in QUESTIONS[path]:
        radio(page, name).check()
        if choice:
            visible(page.locator(f"#answer-{choice}"))
        shown = page.evaluate(SLOT)
        assert shown["parts"] == 1 and same_place(shown["height"], shown["part"])
        assert same_place(shown["below"], empty["below"]), (name, shown)
        # A nested question's own radio buttons come after the outer ones.
        assert same_place(page.evaluate(QUESTION)[: len(before)], before), name
        assert page.evaluate(FITS), name
        assert axe_violations(page, axe_source) == []


def test_the_keyboard_changes_an_answer_then_enters_its_note(page, component_origin):
    """Arrow keys change the answer with focus kept on the radio buttons,
    which do not move on the screen, and Tab then enters the chosen
    answer's note, past the answers not chosen."""
    page.goto(component_origin + REPORT_EMAIL)
    yes, no = radio(page, "Yes, it was sent"), radio(page, "No, or I can't tell")
    yes.focus()
    page.keyboard.press("Space")
    place = no.bounding_box()
    page.keyboard.press("ArrowRight")
    visible(page.locator("#answer-not_reached"))
    hidden(page.locator("#answer-reached"))
    assert no.is_checked() and no.evaluate("node => node === document.activeElement")
    assert same_place(no.bounding_box(), place)
    page.keyboard.press("Tab")
    assert page.evaluate(FOCUSED) == "note-not_reached"


def test_a_shorter_answer_at_the_foot_of_the_page_moves_nothing(page, component_origin):
    """Changing to a shorter answer with the page scrolled to its foot
    leaves the radio buttons where they are on the screen: the slot keeps
    the height the page's foot needs, and gives it back at the next choice
    made higher up."""
    page.goto(component_origin + "/delivery")
    radio(page, "It was not sent").check()
    radio(page, "Yes").check()
    tall = page.evaluate("document.documentElement.scrollHeight")
    # A window a little shorter than the page: its foot and the question
    # are both in view.
    page.set_viewport_size({"width": 1280, "height": tall - 60})
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    scrolled = page.evaluate("window.scrollY")
    assert scrolled > 0
    sent = radio(page, "It was sent")
    place = sent.bounding_box()
    sent.check()
    visible(page.locator("#answer-sent"))
    assert same_place(page.evaluate("window.scrollY"), scrolled)
    assert same_place(sent.bounding_box(), place)
    page.set_viewport_size({"width": 1280, "height": 400})
    page.evaluate("window.scrollTo(0, 0)")
    radio(page, "I can't tell yet").check()
    shown = page.evaluate(SLOT)
    assert same_place(shown["height"], shown["part"])


# Each slot's room above its upload form: its height and one line's.
ROOMS = """() => [...document.querySelectorAll('.artwork-current')].map((node) => [
  node.getBoundingClientRect().height,
  parseFloat(getComputedStyle(node).lineHeight)])"""
# The places in the document of every slot and each of its controls.
CONTROLS = """() => [...document.querySelectorAll(
    '.artwork-slot, .artwork-slot input[type=file], .artwork-slot button, '
    + '.artwork-slot .review-outcome')].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.left + scrollX, box.top + scrollY, box.width, box.height];
})"""
# The places on the screen of every control from ``slot``'s file field on.
BELOW = """(slot) => {
  const all = [...document.querySelectorAll('.artwork-slot input[type=file], '
    + '.artwork-upload button, .artwork-slot .review-outcome')];
  return all.slice(all.findIndex((node) => node.id === `id_${slot}_image`))
    .map((node) => {
      const box = node.getBoundingClientRect();
      return [box.left, box.top, box.width, box.height];
    });
}"""


@pytest.mark.parametrize("width", WINDOWS)
def test_an_empty_slot_is_one_line_and_choosing_a_file_moves_nothing(
    page, component_origin, axe_source, width
):
    """With no image set, every slot holds one line above its upload, so the
    first file field is on the first screen. Choosing a file, a refused file
    and a file too large for the field each leave every slot and control in
    its place."""
    page.set_viewport_size({"width": width, "height": WINDOWS[width]})
    page.goto(component_origin + EMPTY)
    visible(page.get_by_role("heading", level=1))
    rooms = page.evaluate(ROOMS)
    assert len(rooms) == 5
    for height, line in rooms:
        assert height <= line + 1, rooms
    field = page.locator("#id_banner_image").bounding_box()
    assert field["y"] + field["height"] < WINDOWS[width]
    assert page.evaluate(FITS)
    assert axe_violations(page, axe_source) == []
    before = page.evaluate(CONTROLS)
    page.locator("#id_banner_image").set_input_files(png())
    upload = slot(page, BANNER).get_by_role("button", name="Upload and review")
    eventually(
        page, "!document.querySelector('#artwork-upload-banner button').disabled"
    )
    assert same_place(page.evaluate(CONTROLS), before)
    # The preview opens in the dialog, over the page; Cancel leaves the
    # slot as it was.
    upload.click()
    dialog = dialog_of(page)
    assert dialog.locator("img.branding-preview").count() == 1
    assert same_place(page.evaluate(CONTROLS), before)
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    assert same_place(page.evaluate(CONTROLS), before)
    # Refused by the server, then at the field.
    member = page.locator("#id_member_image")
    member.set_input_files(png())
    slot(page, "Member pages icon").get_by_role(
        "button", name="Upload and review"
    ).click()
    eventually(page, said("member"))
    assert same_place(page.evaluate(CONTROLS), before)
    big = png()
    big["buffer"] += b"\0" * (5 * 1024 * 1024)
    page.locator("#id_closing_image").set_input_files(big)
    eventually(
        page,
        "document.getElementById('id_closing_image')"
        ".getAttribute('aria-invalid') === 'true'",
    )
    assert same_place(page.evaluate(CONTROLS), before)
    assert page.evaluate(FITS)


@pytest.mark.parametrize(("width", "further"), [(1366, 0), (1366, 200), (320, 0)])
def test_a_first_image_opens_above_controls_that_stay_put(
    page, component_origin, axe_source, width, further
):
    """Once a slot's first image is applied it is drawn above the slot's
    file field, and the page scrolls by its height: the field, Upload, the
    status line (which takes focus) and every later slot stay where they
    were on the screen, from the top of the page and from ``further`` px down
    it, where Firefox's own scroll anchoring would scroll it again. The image
    arrives late, after the page is drawn, as on a slow connection: anchoring
    switched off only until then would scroll in that frame."""
    serve_images(page)
    page.set_viewport_size({"width": width, "height": WINDOWS[width]})
    page.goto(component_origin + EMPTY)
    page.locator("#id_banner_image").set_input_files(png())
    # The whole slot in view, as a reader sees the one they act in: a status
    # line below the fold would be scrolled into view as it takes focus. On
    # the desktop this scrolls nothing, so the page is still at its top.
    page.locator("#artwork-outcome-banner").scroll_into_view_if_needed()
    page.evaluate("(by) => window.scrollBy(0, by)", further)
    slot(page, BANNER).get_by_role("button", name="Upload and review").click()
    dialog = dialog_of(page)
    before = page.evaluate(BELOW, "banner")
    scrolled = page.evaluate("window.scrollY")
    held = []
    page.route(is_image, lambda route: held.append(route))
    dialog.get_by_role("button", name="Apply").click()
    hidden(dialog)
    eventually(page, said("banner"))
    assert page.evaluate(FOCUSED) == "artwork-outcome-banner"
    assert same_place(page.evaluate(BELOW, "banner"), before, tolerance=1)
    assert page.evaluate("window.scrollY") > scrolled
    image = slot(page, BANNER).locator(".artwork-frame").bounding_box()
    field = page.locator("#id_banner_image").bounding_box()
    assert image["y"] + image["height"] <= field["y"]
    # It stays so once the page has been drawn and the image has then arrived:
    # the browser's own scroll anchoring adds nothing.
    painted(page)
    recorded(page, held, 1)
    held[0].fallback()
    eventually(page, "() => [...document.images].every((img) => img.complete)")
    painted(page)
    assert same_place(page.evaluate(BELOW, "banner"), before, tolerance=1)
    assert page.evaluate(FITS)
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("width", WINDOWS)
def test_a_removed_image_leaves_its_room(page, component_origin, axe_source, width):
    """Once a slot's only image is removed, the slot says so on its one
    line and keeps the image's room until the page next loads, so every
    slot and control stays in its place in the document and on the screen."""
    answer_reviews(page, component_origin, REMOVAL, address=PAGE)
    serve_images(page)
    page.set_viewport_size({"width": width, "height": WINDOWS[width]})
    page.goto(component_origin + STEP)
    welcome = slot(page, "Welcome page icon")
    welcome.get_by_role("button", name="Remove this image").click()
    dialog = dialog_of(page, "Remove this image?")
    place = "() => [...document.querySelectorAll('.artwork-slot, input[type=file]')]"
    place += ".map((n) => n.getBoundingClientRect()).map((b) => [b.top, b.height])"
    before = page.evaluate(place)
    dialog.get_by_role("button", name="Apply").click()
    hidden(dialog)
    eventually(page, said("welcome"))
    visible(welcome.get_by_text("No image is set."))
    assert welcome.locator(".artwork-frame, .artwork-remove").count() == 0
    assert page.evaluate(FOCUSED) == "artwork-outcome-welcome"
    assert same_place(page.evaluate(place), before)
    assert axe_violations(page, axe_source) == []
