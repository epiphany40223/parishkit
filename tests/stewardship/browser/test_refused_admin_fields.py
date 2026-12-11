"""A refused field on a converted Admin page is marked without colour alone
(#2944).

stewardship-parts.css marks four kinds of control a partial draws: a bare
input, select or textarea (the report editor's Time), the money field's
"$" joined to its box (Financial stewardship's At most), a binary choice
(the report editor's As of) and the HTML content editor's pane (Pages and
emails). Each doubles its error edge with an inset shadow, the "$" on its
three outer sides; in forced colours, which drop shadows and repaint
borders, an outline inside the border marks the field instead (UI-A-006,
UI-R-022). None of it changes a control's size, so a refusal coming or
going moves nothing (UI-R-011).

Forced colours are checked where the engine emulates them. Chromium and
WebKit must, so the check cannot be skipped quietly there; Playwright's
Firefox does not, and runs the rest (as test_family_field_errors.py does).
"""

import pytest

from .report_email_editor_components import NEW_AS_OF_REFUSED, NEW_REFUSED

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def expect(locator):
    """Return Playwright's expect for a locator, imported here so collection
    never needs Playwright (the fast CI contract job has none)."""
    from playwright.sync_api import expect as playwright_expect

    return playwright_expect(locator)


# A node's computed look: what marks it refused, and its box on the page
# (so a scroll between two looks changes nothing).
LOOK = """(node) => {
  const style = getComputedStyle(node);
  const box = node.getBoundingClientRect();
  return {border: style.borderTopColor, shadow: style.boxShadow,
    outline: [style.outlineStyle, style.outlineWidth, style.outlineOffset],
    focused: node.matches(":focus-visible"),
    box: [box.x + scrollX, box.y + scrollY, box.width, box.height]};
}"""

# Sets or clears the refusal on every control ``selector`` names, in place.
MARK = """([selector, value]) => document.querySelectorAll(selector)
  .forEach((node) => node.setAttribute("aria-invalid", value))"""


def look(locator):
    """The computed look of ``locator`` (see LOOK)."""
    return locator.evaluate(LOOK)


def rest(page):
    """Take the pointer and focus off every control, so only the refusal
    marks what is measured."""
    page.mouse.move(0, 0)
    page.evaluate("document.activeElement?.blur()")


def forced(page, scheme):
    """Emulate forced colours; True when the engine applies them. Chromium
    and WebKit must; Firefox's Playwright build cannot emulate them."""
    page.emulate_media(color_scheme=scheme, forced_colors="active")
    applied = page.evaluate("matchMedia('(forced-colors: active)').matches")
    assert applied or page.context.browser.browser_type.name == "firefox"
    return applied


def unrefused(page, selector, *nodes):
    """Clear the refusal from ``selector``'s controls in place and return
    the plain look of each of ``nodes``."""
    page.evaluate(MARK, [selector, "false"])
    rest(page)
    return [look(node) for node in nodes]


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_bare_field_is_marked_without_colour_alone(
    page, component_origin, scheme
):
    """The report editor's Time, refused as a passed send: a bare input with
    no family class, which only stewardship-parts.css marks. A doubled edge,
    a focus ring outside it, an outline inside the border in forced colours,
    and no size change."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + NEW_REFUSED)
    field = page.locator("#report-time")
    expect(field).to_have_attribute("aria-invalid", "true")
    assert not field.evaluate("(node) => node.matches('.input, .select, .textarea')")
    rest(page)
    refused = look(field)
    assert refused["shadow"] == f"{refused['border']} 0px 0px 0px 1px inset"
    assert refused["outline"][0] == "none"

    if forced(page, scheme):
        mark = look(field)
        assert mark["outline"] == ["solid", "1px", "-2px"]
        assert mark["box"] == refused["box"]
        field.focus()
        mark = look(field)
        assert mark["focused"]
        assert mark["outline"] == ["solid", "2px", "2px"]
        rest(page)
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    # Focused, the edge stays and the ring stands outside it.
    field.focus()
    mark = look(field)
    assert mark["focused"]
    assert mark["outline"] == ["solid", "2px", "2px"]
    assert (mark["shadow"], mark["border"]) == (refused["shadow"], refused["border"])
    rest(page)

    (plain,) = unrefused(page, "#report-time", field)
    assert plain["shadow"] == "none"
    assert plain["border"] != refused["border"]
    assert plain["box"] == refused["box"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_money_field_marks_its_dollar_box_too(page, component_origin, scheme):
    """Financial stewardship's refused At most: its "$" takes the box's
    error edge, doubled on its three outer sides, and keeps it while the box
    is hovered or focused (stewardship-reports.css colours the "$" for
    both, after the shared sheet). In forced colours the box's own outline
    marks the field. Neither the box nor the "$" changes size."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + "/financial-refused")
    field = page.locator("#pledge-max")
    prefix = page.locator(".money-input:has(> #pledge-max) > .money-prefix")
    expect(field).to_have_attribute("aria-invalid", "true")
    rest(page)
    box, dollar = look(field), look(prefix)
    edge = box["border"]
    doubled = (
        f"{edge} 0px 1px 0px 0px inset, {edge} 0px -1px 0px 0px inset,"
        f" {edge} 1px 0px 0px 0px inset"
    )
    assert (dollar["border"], dollar["shadow"]) == (edge, doubled)
    # Hovered, then focused, the "$" keeps the mark.
    field.hover()
    assert (look(prefix)["border"], look(prefix)["shadow"]) == (edge, doubled)
    field.focus()
    assert look(field)["focused"]
    assert (look(prefix)["border"], look(prefix)["shadow"]) == (edge, doubled)
    rest(page)

    if forced(page, scheme):
        mark = look(field)
        assert mark["outline"] == ["solid", "1px", "-2px"]
        assert (mark["box"], look(prefix)["box"]) == (box["box"], dollar["box"])
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    plain, plain_dollar = unrefused(page, "#pledge-min, #pledge-max", field, prefix)
    assert plain_dollar["shadow"] == "none"
    assert plain_dollar["border"] != edge
    assert (plain["box"], plain_dollar["box"]) == (box["box"], dollar["box"])


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_choice_pair_is_marked_without_colour_alone(
    page, component_origin, scheme
):
    """The report editor's As of, refused with neither chosen: its options
    take the doubled error edge, and in forced colours an outline inside
    their border, without moving a segment."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + NEW_AS_OF_REFUSED)
    radios = page.locator("#report-as_of input[type=radio]")
    options = page.locator("#report-as_of > .choice-pair-options")
    segment = options.locator("label").last
    expect(radios.first).to_have_attribute("aria-invalid", "true")
    rest(page)
    refused, placed = look(options), look(segment)
    assert refused["shadow"] == f"{refused['border']} 0px 0px 0px 1px inset"
    # The edge is the error colour, which its error line's words take.
    error = page.locator("#report-as_of_error")
    assert refused["border"] == error.evaluate("(node) => getComputedStyle(node).color")
    assert refused["outline"][0] == "none"

    if forced(page, scheme):
        mark = look(options)
        assert mark["outline"] == ["solid", "1px", "-2px"]
        assert (mark["box"], look(segment)["box"]) == (refused["box"], placed["box"])
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    plain, plain_segment = unrefused(
        page, "#report-as_of input[type=radio]", options, segment
    )
    assert plain["shadow"] == "none"
    assert plain["border"] != refused["border"]
    assert (plain["box"], plain_segment["box"]) == (refused["box"], placed["box"])


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_content_editor_pane_is_marked_without_colour_alone(
    page, component_origin, scheme
):
    """The Pages and emails editor's visual pane, refused as a Preview
    refused for its HTML leaves it (ui-v1.js sets aria-invalid in place): a
    doubled edge, a focus ring outside it, an outline inside the border in
    forced colours, and no size change."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + "/content-settings")
    pane = page.locator("[data-content-editor]")
    expect(pane).to_be_visible()
    expect(pane).not_to_have_attribute("aria-invalid", "true")
    rest(page)
    plain = look(pane)
    page.evaluate(MARK, ["[data-content-editor]", "true"])
    rest(page)
    refused = look(pane)
    assert refused["shadow"] == f"{refused['border']} 0px 0px 0px 1px inset"
    assert refused["border"] != plain["border"]
    assert refused["outline"][0] == "none"
    assert refused["box"] == plain["box"]

    if forced(page, scheme):
        mark = look(pane)
        assert mark["outline"] == ["solid", "1px", "-2px"]
        assert mark["box"] == refused["box"]
        pane.focus()
        mark = look(pane)
        assert mark["focused"]
        assert mark["outline"] == ["solid", "2px", "2px"]
        rest(page)
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    # Focused, the edge stays and the ring stands outside it.
    pane.focus()
    mark = look(pane)
    assert mark["focused"]
    assert mark["outline"] == ["solid", "2px", "2px"]
    assert (mark["shadow"], mark["border"]) == (refused["shadow"], refused["border"])
    rest(page)

    (cleared,) = unrefused(page, "[data-content-editor]", pane)
    assert cleared["shadow"] == "none"
    assert (cleared["border"], cleared["box"]) == (plain["border"], plain["box"])
