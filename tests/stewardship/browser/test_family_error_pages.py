"""The Family error pages in a real browser (#3083; F-01 of #3079).

A failed page load on a Family address is the Family card
(``family-error.html``; the Stewardship UI spec, "Family error pages"), not
the Admin portal's classic error page. At a 320 px phone and a 1366 px
laptop, with the device asking for light and for dark, each page loads
only the family sheets (no ``ui-v1.css``), follows the device's scheme,
never scrolls sideways and passes axe's WCAG 2.2 AA rules (UI-A-002). Its
one notice is at #3100's level, with its icon beside the text at 320 px,
its one way on is a full-width "Go to the sign-in page" button, and in
forced colours the notice keeps a full border on every side (no side
stripe) and the button keeps a visible edge. The pages are
``family_error_components``; the words and levels are checked server-side
in ``tests/stewardship/test_web_error_pages.py``.
"""

import pytest
from shared_ui.components import notice_problems

from .family_error_components import FORMS, INTERNAL, NEUTRAL, PAGES
from .keyboard import tab_to_next
from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of
from .test_family_phone_density import larger_text
from .test_family_shell import LOADED_SHEETS, SHEETS
from .waits import painted, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HEADINGS = {path: title for path, (_code, _status, title) in PAGES.items()}
HEADINGS[NEUTRAL] = "Page not found"
HEADINGS[INTERNAL] = "Something went wrong"
HEADINGS |= {path: title for path, (_cause, title) in FORMS.items()}
# A notice's four border widths and styles, as drawn.
BORDERS = """(el) => { const style = getComputedStyle(el);
  return ["top", "right", "bottom", "left"].map((side) => [
    style.getPropertyValue(`border-${side}-style`),
    style.getPropertyValue(`border-${side}-width`)]); }"""


def open_page(page, origin, path, width, scheme="light"):
    """``path`` at ``width``, with the device asking for ``scheme``."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 768})
    page.goto(origin + path)
    visible(page.get_by_role("heading", name=HEADINGS[path], level=1, exact=True))
    styled(page)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", list(HEADINGS))
def test_each_page_is_the_family_card_accessible_and_fits(
    page, component_origin, axe_source, path, width, scheme
):
    """Only the family sheets, each loaded (so never ui-v1.css); the
    device's scheme; no sideways scroll; the card inside the window; no
    axe violation; no script error."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    open_page(page, component_origin, path, width, scheme)
    assert page.evaluate(LOADED_SHEETS) == [[f"/static/{s}", True] for s in SHEETS]
    assert family_colours(page) == family_colours_of(scheme)
    overflow = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 0, overflow
    frame = page.locator(".fam-frame").bounding_box()
    assert frame["x"] >= 0 and frame["x"] + frame["width"] <= width, frame
    assert axe_violations(page, axe_source) == []
    assert not failures


@pytest.mark.parametrize("path", list(HEADINGS))
def test_the_parish_leads_and_the_page_has_one_way_on(page, component_origin, path):
    """The header names the parish (or says "Parish campaign" without one),
    the notice is at #3100's level, and the page's one link, besides the
    number to call on a denial, is the full-width sign-in button, a
    comfortable target at 320 px."""
    open_page(page, component_origin, path, 320)
    brand = page.locator("header.site-header .brand")
    expected = "Parish campaign" if path in {NEUTRAL, INTERNAL} else "Sample Parish"
    assert brand.inner_text().strip() == expected
    notices = page.locator("main .notice")
    assert notices.count() == 1
    warning = path == "/family-error-unavailable"
    assert notices.get_attribute("role") == ("status" if warning else "alert")
    level = "notice-warning" if warning else "notice-danger"
    assert level in notices.get_attribute("class")
    links = page.locator("main a:not(.call-link)")
    assert links.count() == 1
    button = page.get_by_role("link", name="Go to the sign-in page", exact=True)
    assert button.get_attribute("href") == "/"
    box = button.bounding_box()
    main = page.locator("main").evaluate(
        """(el) => { const style = getComputedStyle(el);
          const box = el.getBoundingClientRect();
          return [box.left + parseFloat(style.paddingLeft),
                  box.right - parseFloat(style.paddingRight)]; }"""
    )
    assert abs(box["x"] - main[0]) <= 1 and abs(box["x"] + box["width"] - main[1]) <= 1
    assert box["height"] >= 44, box
    # The line with the parish's number, on the denial alone (#4293).
    contact = page.get_by_text("call the parish office at +1 (202) 555-0100.").count()
    assert contact == (1 if path == "/family-error-denied" else 0)
    assert page.locator("main a.call-link").count() == contact


# Whether the page fits its width, and whether the character after the link
# (a full stop, or the space before the next word) is on the link's last line.
ENDS_TOGETHER = """(link) => {
  const root = document.documentElement, next = document.createRange();
  next.setStart(link.nextSibling, 0);
  next.setEnd(link.nextSibling, 1);
  const last = [...link.getClientRects()].pop(), after = next.getClientRects()[0];
  return [root.scrollWidth <= root.clientWidth,
    !after || (after.top < last.bottom && after.left >= last.right - 1)]; }"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("size", ["100%", "200%"])
@pytest.mark.parametrize(
    ("path", "heading"),
    [
        ("/family-error-denied", "Access unavailable"),
        ("/denied-unchecked-link", "Sign-in temporarily unavailable"),
        ("/hosted-file-unavailable", "This file isn't available"),
    ],
)
def test_the_parishs_number_starts_a_call(
    page, component_origin, axe_source, path, heading, size, scheme
):
    """#4388: a link like the page's others, heard as the number, at least
    24 px tall (UI-A-004) and clear of the button below. At every width of a
    phone, at 320 px with twice the text size too, the words after it start on
    the line it ends on, and nothing runs past the side."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 320, "height": 844})
    page.goto(component_origin + path)
    visible(page.get_by_role("heading", name=heading, level=1, exact=True))
    styled(page)
    larger_text(page, size)
    call = page.get_by_role("link", name="+1 (202) 555-0100", exact=True)
    assert call.get_attribute("href") == "tel:+12025550100"
    assert call.get_attribute("translate") == "no"
    box = call.bounding_box()
    assert box["height"] >= 24, box
    look = (
        "(el) => [getComputedStyle(el).color, getComputedStyle(el).textDecorationLine]"
    )
    plain = page.locator("main").evaluate_handle(
        """(main) => { const link = document.createElement("a");
          link.href = "/"; link.textContent = "x"; main.append(link); return link; }"""
    )
    assert call.evaluate(look) == plain.evaluate(look)
    plain.evaluate("(link) => link.remove()")
    button = page.locator("main .btn")
    if button.count():
        assert box["y"] + box["height"] <= button.bounding_box()["y"]
    assert axe_violations(page, axe_source) == []
    apart = []
    for width in range(320, 440, 5):
        page.set_viewport_size({"width": width, "height": 844})
        painted(page)
        fits, together = call.evaluate(ENDS_TOGETHER)
        if not (fits and together):
            apart.append((width, fits, together))
    assert apart == []


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", list(FORMS))
def test_a_refused_forms_way_on_works_by_keyboard(page, component_origin, path, width):
    """#3456: from the page's content, one Tab reaches the one button, whose
    focus shows, and Enter opens the sign-in page."""
    from playwright.sync_api import expect

    open_page(page, component_origin, path, width)
    page.locator("#main").focus()
    tab_to_next(page)
    button = page.get_by_role("link", name="Go to the sign-in page", exact=True)
    expect(button).to_be_focused()
    assert button.evaluate("(el) => getComputedStyle(el).outlineStyle") != "none"
    page.keyboard.press("Enter")
    page.wait_for_url(component_origin + "/")


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [304, 320])
@pytest.mark.parametrize("path", ["/family-error-denied", "/family-error-unavailable"])
def test_the_notice_keeps_its_icon_beside_its_text(
    page, component_origin, path, width, scheme
):
    """The family notice rule (#2643) at a phone's width, and at 304 px
    where a classic scrollbar keeps 16 px of 320."""
    open_page(page, component_origin, path, width, scheme)
    assert notice_problems(page) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", ["/family-error-denied", "/family-error-unavailable"])
def test_forced_colours_keep_the_notice_and_button_edges(
    page, component_origin, path, scheme
):
    """In forced colours the notice keeps a full, even border, never a
    side stripe, and the button keeps a visible edge. All three engines
    emulate forced colours at the pinned Playwright (1.65.3), so the check
    asserts the emulation is on and cannot pass without it (#3239)."""
    open_page(page, component_origin, path, 390, scheme)
    page.emulate_media(color_scheme=scheme, forced_colors="active")
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")
    sides = page.locator("main .notice").evaluate(BORDERS)
    assert len(set(map(tuple, sides))) == 1, sides
    assert sides[0][0] != "none" and float(sides[0][1].removesuffix("px")) > 0
    button = page.get_by_role("link", name="Go to the sign-in page", exact=True)
    edges = button.evaluate(BORDERS)
    assert all(style != "none" and width != "0px" for style, width in edges), edges
