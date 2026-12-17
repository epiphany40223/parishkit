"""A button in the parish's own text, as a Family sees it on a page (#3357).

The Thank You page, with the text the server renders, in real browsers: the
portal's primary button, in light, dark and forced colours, that wraps a long
label. Which paragraphs are buttons is ``tests/stewardship/test_text_buttons.py``.
"""

import pytest

from parishkit.stewardship.web.buttons import page_buttons
from parishkit.stewardship.web.content import prepare_content

from .content_page_components import HISTORY_EMAIL
from .test_components import axe_violations
from .test_family_response import form_payload
from .test_family_thank_you import submit
from .waits import focused, has_text, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

GIVE = '<p><strong><a href="https://example.org/give">Give online</a></strong></p>'
LONG = "Give online with our Pneumonoultramicroscopicsilicovolcanoconiosis page"
TEXT = (
    "<p>Thank you for helping our parish.</p>"
    + GIVE
    + GIVE.replace("Give online", LONG)
    + '<p>Or <strong><a href="https://example.org/plain">read more</a></strong>.</p>'
)
# How the page's own primary button looks: one is drawn beside the text.
LOOK = """(node) => { const style = getComputedStyle(node);
  return ["backgroundColor", "color", "borderTopColor", "borderTopWidth",
    "borderTopLeftRadius", "fontSize", "fontWeight", "fontFamily",
    "textDecorationLine", "minHeight", "paddingLeft"].map((name) => style[name]); }"""
PRIMARY = """(block) => { const own = document.createElement("button");
  own.type = "button"; own.className = "button btn btn-primary";
  own.id = "own-primary"; own.textContent = "Give online"; block.after(own); }"""


def thank_you(page, origin, width, scheme="light"):
    """The Thank You page with a short button, a long one and a bold link."""
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    form = form_payload()
    form["content"]["thank_you"] = page_buttons(prepare_content(TEXT).html)
    submit(page, origin, form=form, reply={"accepted": True})
    styled(page)
    return page.locator(".content-block")


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1280])
def test_a_button_is_the_portal_s_primary(
    page, component_origin, axe_source, width, scheme
):
    """The same look and height as the page's own; a long label wraps inside its
    button and nothing scrolls sideways (UI-R-030); a bold link in a sentence
    stays a link."""
    block = thank_you(page, component_origin, width, scheme)
    assert axe_violations(page, axe_source) == []
    short = block.get_by_role("link", name="Give online", exact=True)
    long = block.get_by_role("link", name=LONG)
    block.evaluate(PRIMARY)
    own = page.locator("#own-primary")
    assert short.evaluate(LOOK) == own.evaluate(LOOK) == long.evaluate(LOOK)
    # Firefox's boxes carry sub-pixel noise.
    heights = [node.bounding_box()["height"] for node in (short, own)]
    assert heights == pytest.approx([44, 44], abs=0.05)
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth"
    )
    frame, wide = block.bounding_box(), long.bounding_box()
    assert wide["x"] >= frame["x"] - 0.5
    assert wide["x"] + wide["width"] <= frame["x"] + frame["width"] + 0.5
    inside = long.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1")
    assert inside
    if width == 320:
        assert wide["height"] > heights[0] + 1
    plain = block.get_by_role("link", name="read more")
    assert plain.evaluate(LOOK)[0] == "rgba(0, 0, 0, 0)"


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_admin_sample_shows_the_button(page, component_origin, axe_source, scheme):
    """In the light scheme, as the sample is, with a filled-in value marked in its
    words."""
    page.set_viewport_size({"width": 320, "height": 844})
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.goto(component_origin + HISTORY_EMAIL)
    styled(page)
    link = page.locator(".content-sample a.btn-primary")
    has_text(link, "Open the form of Sample Family")
    assert link.evaluate(LOOK)[:2] == ["rgb(17, 94, 86)", "rgb(255, 255, 255)"]
    assert axe_violations(page, axe_source) == []


def test_its_focus_ring_and_forced_colours(page, component_origin):
    """By the keyboard it has the portal's focus ring, and in forced colours an
    edge of its own."""
    block = thank_you(page, component_origin, 390)
    block.evaluate(PRIMARY)
    ring = """(node) => { const style = getComputedStyle(node);
      return [style.outlineStyle, style.outlineWidth, style.outlineColor,
        style.outlineOffset, style.boxShadow]; }"""
    short = block.get_by_role("link", name="Give online", exact=True)
    page.keyboard.press("Tab")
    short.focus()
    focused(short)
    found = short.evaluate(ring)
    page.locator("#own-primary").focus()
    assert found == page.locator("#own-primary").evaluate(ring)
    assert found[0] != "none" or found[4] != "none"
    page.emulate_media(forced_colors="active")
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")
    border = short.evaluate(
        "(node) => [getComputedStyle(node).borderTopStyle,"
        " getComputedStyle(node).borderTopWidth]"
    )
    assert border == ["solid", "2px"]
