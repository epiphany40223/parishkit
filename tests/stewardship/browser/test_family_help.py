"""Action-first Family pages: sticky actions, toggletips and full intro text (#225)."""

import pytest

from .test_family_ministry import begin
from .test_family_pages import next_page, paged_form
from .test_family_response import expect, review, show
from .waits import same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

LONG_WELCOME = (
    "<h2>Welcome to the renewal</h2>"
    "<p>Thank you for taking a few minutes to renew your commitment.</p>"
    + "".join(
        f"<p>Paragraph {n} explains the campaign in more detail than most "
        "Families need before they start answering questions.</p>"
        for n in range(1, 5)
    )
)

# An element's box in page coordinates, so that scrolling does not count as
# the element moving.
PAGE_BOX = """e => { const r = e.getBoundingClientRect();
    return [r.x + scrollX, r.y + scrollY, r.width, r.height]; }"""


def phone_tip(page):
    """The first phone field's toggletip line (label, "i" and its note), with
    its page opened: the shared ParishKit toggletip (#2610, #2648)."""
    tip = page.locator(".tip-line:has(+ input[id$='_phone'])").first
    show(page, tip)
    return tip


def in_viewport(page, locator):
    """Whether the element's box lies fully inside the window."""
    return locator.evaluate(
        """e => { const r = e.getBoundingClientRect();
        return r.top >= 0 && r.left >= 0 && r.bottom <= innerHeight
          && r.right <= document.documentElement.clientWidth; }"""
    )


def test_phone_sticky_bar_stays_in_reach(page, component_origin):
    """On a phone the Back/Next bar stays on screen however long the page is."""
    page.set_viewport_size({"width": 390, "height": 640})
    begin(page, component_origin, paged_form(), None)
    next_page(page)
    next_page(page)
    page.evaluate("window.scrollTo(0, 400)")
    bar = page.locator(".family-nav")
    expect(page.get_by_role("button", name="Next", exact=True)).to_be_visible()
    assert in_viewport(page, bar)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_review_submit_sits_in_the_sticky_bar(page, component_origin):
    """The Review page's Submit button is in the same sticky bar."""
    page.set_viewport_size({"width": 390, "height": 640})
    begin(page, component_origin, paged_form(), None)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    review(page)
    bar = page.locator(".family-nav")
    expect(bar.get_by_role("button", name="Back to edit")).to_be_visible()
    expect(bar.get_by_role("button", name="Submit to Sample Parish")).to_be_visible()
    page.evaluate("window.scrollTo(0, 0)")
    assert in_viewport(page, bar)


@pytest.mark.parametrize("width", [390, 1280])
def test_toggletip_opens_by_click_and_keyboard_and_closes(
    page, component_origin, width
):
    """Click, tap, Enter and Space open it; Escape and outside clicks close it.

    The bubble floats over the page, so its phone field never moves (#1289).
    """
    page.set_viewport_size({"width": width, "height": 800})
    begin(page, component_origin, paged_form(), None)
    tip = phone_tip(page)
    button, bubble = tip.locator(".tip-toggle"), tip.locator(".tip-note")
    assert button.get_attribute("aria-label") == "More information"
    label_id = button.get_attribute("aria-describedby")
    assert page.locator(f"#{label_id}").inner_text().endswith("(optional)")
    expect(bubble).to_be_hidden()
    expect(bubble).to_contain_text("country code")
    field = page.locator(".tip-line + input[id$='_phone']").first
    before = field.evaluate(PAGE_BOX)
    button.click()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(bubble).to_be_visible()
    assert same_place(field.evaluate(PAGE_BOX), before)
    assert in_viewport(page, bubble)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    button.click()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(bubble).to_be_hidden()
    button.focus()
    page.keyboard.press("Enter")
    expect(bubble).to_be_visible()
    page.keyboard.press("Escape")
    expect(bubble).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()
    page.keyboard.press(" ")
    expect(bubble).to_be_visible()
    page.locator("[data-page]:not([hidden]) h1").click()
    expect(bubble).to_be_hidden()


def test_only_one_toggletip_is_open_at_a_time(page, component_origin):
    """Opening a second bubble closes the first, by pointer alone."""
    begin(page, component_origin, paged_form(), None)
    tip = phone_tip(page)
    tips = tip.locator("xpath=ancestor::section[@data-page]").locator(".tip-line")
    assert tips.count() >= 2
    first, second = (tips.nth(n).locator(".tip-note") for n in (0, 1))
    button = tips.nth(1).locator(".tip-toggle")
    button.scroll_into_view_if_needed()
    tips.nth(0).locator(".tip-toggle").click()
    visible(first)
    box = button.bounding_box()
    middle = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    # The first note floats and, depending on the engine's line breaks, may
    # cover the next "i" (#1289). A press on a note closes it without
    # reaching what is under it, so a press elsewhere closes it first then.
    covered = page.evaluate(
        "([x, y]) => Boolean(document.elementFromPoint(x, y)?.closest('.tip-note'))",
        list(middle),
    )
    if covered:
        page.locator("[data-page]:not([hidden]) h1").click()
        expect(first).to_be_hidden()
    page.mouse.click(*middle)
    expect(first).to_be_hidden()
    expect(second).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")


def test_a_press_on_the_note_closes_it_unless_selecting(page, component_origin):
    """A press on the open note closes it, as Stewardship's bubble always did
    (#1289) and the shared toggletip now does (#2727; ParishKit UI
    conventions, Family components); selecting its words keeps it open, and
    a press elsewhere closes it."""
    begin(page, component_origin, paged_form(), None)
    tip = phone_tip(page)
    button, bubble = tip.locator(".tip-toggle"), tip.locator(".tip-note")
    button.click()
    visible(bubble)
    bubble.click()
    expect(bubble).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    # Dragging across the text to copy it selects it, and the note stays.
    button.click()
    visible(bubble)
    box = bubble.bounding_box()
    middle = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + 12, middle)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 12, middle, steps=5)
    page.mouse.up()
    assert page.evaluate("!getSelection().isCollapsed")
    expect(bubble).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    # A press elsewhere closes it.
    page.locator("[data-page]:not([hidden]) h1").click()
    expect(bubble).to_be_hidden()


# Sends pointer events alone, as iPhone and iPad Safari send a tap on plain
# text (no click follows): each of ``types`` at ``target``, from the primary
# pointer's main button unless ``init`` says otherwise.
TAP = """([target, types, init]) => {
    const at = document.querySelector(target);
    for (const type of types) {
      at.dispatchEvent(new PointerEvent(type,
        {bubbles: true, isPrimary: true, button: 0, ...init}));
    }
}"""
PRESS = ["pointerdown", "pointerup"]
# Plain text outside every tip: the open page's heading. The Family form is
# on the family layer (#2648), whose pages each lead with an h1.
OUTSIDE = "[data-page]:not([hidden]) h1"


def tap(page, target, types, **init):
    """Dispatch the pointer events ``types`` at the ``target`` selector."""
    page.evaluate(TAP, [target, types, init])


def test_tap_outside_closes_it_without_a_click(page, component_origin):
    """A tap outside closes the bubble even when no click follows (#2706).

    iPhone and iPad Safari send no click to the document for a tap on plain
    text, only pointer events, so the test sends just those: the bubble
    closes as the press ends and focus stays where it was. A press the
    browser cancels (a finger scrolling the page) or a second finger's press
    keeps it open. A tap on the bubble, likewise with no click, closes it
    (#1289); selecting its text keeps it open, and its own button still
    toggles it.
    """
    begin(page, component_origin, paged_form(), None)
    tip = phone_tip(page)
    button, bubble = tip.locator(".tip-toggle"), tip.locator(".tip-note")
    button.click()
    visible(bubble)
    button.focus()
    # The pointerup after the cancel is what proves the cancel is heard:
    # without the pointercancel listener it would close the bubble.
    tap(page, OUTSIDE, ["pointerdown", "pointercancel", "pointerup"])
    expect(bubble).to_be_visible()
    tap(page, OUTSIDE, PRESS, isPrimary=False)
    expect(bubble).to_be_visible()
    tap(page, OUTSIDE, PRESS)
    expect(bubble).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()
    button.click()
    visible(bubble)
    tap(page, f"#{bubble.get_attribute('id')}", PRESS)
    expect(bubble).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    button.click()
    visible(bubble)
    box = bubble.bounding_box()
    middle = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + 12, middle)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 12, middle, steps=5)
    page.mouse.up()
    assert page.evaluate("!getSelection().isCollapsed")
    expect(bubble).to_be_visible()
    button.click()
    expect(bubble).to_be_hidden()
    # A real tap outside, on the page's plain text, closes it too.
    button.click()
    visible(bubble)
    page.locator(OUTSIDE).click()
    expect(bubble).to_be_hidden()


def test_presses_that_keep_it_open(page, component_origin):
    """Presses that are not a tap outside or on the bubble keep it open (#2706).

    A second finger lifting while the first is still down does not close
    it, nor does a right or middle mouse button, outside or on the bubble,
    whether sent as pointer events alone or as a real click. A press that
    begins on the bubble and ends outside it (a finger, so no click follows)
    is neither a tap on the bubble nor one outside.
    """
    begin(page, component_origin, paged_form(), None)
    tip = phone_tip(page)
    button, bubble = tip.locator(".tip-toggle"), tip.locator(".tip-note")
    on_bubble = f"#{bubble.get_attribute('id')}"
    button.click()
    visible(bubble)
    tap(page, OUTSIDE, ["pointerdown"])
    tap(page, OUTSIDE, PRESS, isPrimary=False)
    expect(bubble).to_be_visible()
    tap(page, OUTSIDE, ["pointercancel"])
    for number, name in ((1, "middle"), (2, "right")):
        for target in (OUTSIDE, on_bubble):
            tap(page, target, PRESS, button=number)
            expect(bubble).to_be_visible()
        # Real presses, by coordinates so nothing scrolls: on the page's
        # left margin, level with the button, then on the bubble.
        at, inside = button.bounding_box(), bubble.bounding_box()
        page.mouse.click(2, at["y"] + at["height"] / 2, button=name)
        middle = inside["y"] + inside["height"] / 2
        page.mouse.click(inside["x"] + 12, middle, button=name)
        expect(bubble).to_be_visible()
        expect(button).to_have_attribute("aria-expanded", "true")
    tap(page, on_bubble, ["pointerdown"])
    tap(page, OUTSIDE, ["pointerup"])
    expect(bubble).to_be_visible()
    # The main button, by contrast, closes it.
    tap(page, OUTSIDE, PRESS)
    expect(bubble).to_be_hidden()


@pytest.mark.parametrize("width", [390, 1280])
def test_long_intro_is_shown_in_full(page, component_origin, width):
    """Parish-written text always shows in full, with no "Read more" button."""
    page.set_viewport_size({"width": width, "height": 800})
    form = paged_form()
    form["content"]["welcome"] = LONG_WELCOME
    begin(page, component_origin, form, None)
    expect(page.get_by_text("Thank you for taking a few minutes")).to_be_visible()
    expect(page.get_by_text("Paragraph 4 explains")).to_be_visible()
    expect(page.get_by_role("button", name="Read more")).to_have_count(0)
