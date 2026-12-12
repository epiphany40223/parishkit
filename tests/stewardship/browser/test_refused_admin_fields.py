"""A refused field on a converted Admin page is marked without colour alone
(#2944, #3048).

stewardship-parts.css marks four kinds of control a partial draws: a bare
input, select or textarea (the report editor's Time), the money field's
"$" joined to its box (Financial stewardship's At most), a binary choice
(the report editor's As of) and the HTML content editor's pane (Pages and
emails). Each doubles its error edge with an inset shadow, the "$" on its
three outer sides; in forced colours, which drop shadows and repaint
borders, an outline inside the border marks the field instead (UI-A-006,
UI-R-022). None of it changes a control's size, so a refusal coming or
going moves nothing (UI-R-011).

A refused checkbox or radio draws no border colour, so its group carries the
mark (#3048): the schedule entry's series scope, which has its own edge, as
a binary choice does; a require-one group of checkboxes, which has none, by
the outline the repeat rule's days take, 1 px outside a box's focus ring,
which forced colours repaint rather than drop. The report editor's Charts
is checked in full; Create the campaign's leader roles and Family groups
and the pledge editor's share methods (in a dialog) for the outline, its
room and the size it never changes.

Forced colours are checked where the engine emulates them. Chromium and
WebKit must, so the check cannot be skipped quietly there; Playwright's
Firefox does not, and runs the rest (as test_family_field_errors.py does).
"""

import json

import pytest

from .campaign_create_components import FAMILIES_GROUPS_REFUSED, ROLES_REFUSED
from .pledges_components import PATH as PLEDGES
from .report_email_editor_components import (
    NEW_AS_OF_REFUSED,
    NEW_GROUPS_REFUSED,
    NEW_REFUSED,
)
from .schedule_list_components import EDIT_SERIES_REFUSED
from .test_pledges_to_enter import ACTION as PLEDGES_ACTION
from .test_pledges_to_enter import ONLINE, share_editor
from .waits import focused, same_place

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
    outlineColor: style.outlineColor, colour: style.color,
    focused: node.matches(":focus-visible"),
    box: [box.x + scrollX, box.y + scrollY, box.width, box.height]};
}"""

# Sets or clears the refusal on every control ``selector`` names, in place.
MARK = """([selector, value]) => document.querySelectorAll(selector)
  .forEach((node) => node.setAttribute("aria-invalid", value))"""


# Sets or clears the refusal on every checkbox in a group, in place.
BOXES = """(group, value) => group.querySelectorAll("input[type=checkbox]")
  .forEach((box) => box.setAttribute("aria-invalid", value))"""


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


# A refused group's outline: 2 px in the error colour, 1 px outside a box's
# focus ring (2 px wide, 2 px out), so it reaches 7 px outside the group.
OUTLINE = ["solid", "2px", "5px"]
REACH = 7

# Each ancestor of a node that clips its overflow (a scrolling dialog, a
# table's scroller) and would cut off a mark ``reach`` pixels outside the
# node: the mark must lie inside the ancestor's scrollable area.
CLIPPED_BY = """(node, reach) => {
  const box = node.getBoundingClientRect();
  const found = [];
  for (let up = node.parentElement; up; up = up.parentElement) {
    const style = getComputedStyle(up);
    if (style.overflowX === "visible" && style.overflowY === "visible") continue;
    const edge = up.getBoundingClientRect();
    const left = edge.left + up.clientLeft - up.scrollLeft;
    const top = edge.top + up.clientTop - up.scrollTop;
    if (box.left - reach < left || box.top - reach < top
        || box.right + reach > left + up.scrollWidth
        || box.bottom + reach > top + up.scrollHeight) {
      found.push(`${up.tagName.toLowerCase()}.${up.className}`);
    }
  }
  return found;
}"""


def clipped_by(locator):
    """The ancestors of ``locator`` that would cut off its outline."""
    return locator.evaluate(CLIPPED_BY, REACH)


def within(inner, outer):
    """``inner``'s look's place relative to ``outer``'s, with its size: what
    stays put inside a group even when something above the group (an error
    summary leaving) moves the whole group."""
    x, y, width, height = inner["box"]
    return [x - outer["box"][0], y - outer["box"][1], width, height]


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


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_require_one_group_is_outlined(page, component_origin, scheme):
    """The report editor's Charts, refused with none ticked: its native
    boxes draw no border colour, so the group (data-require-one, which has
    no edge of its own) takes the repeat rule's days' outline: 2 px in the
    error colour, 1 px outside a box's focus ring, taking no room, and
    kept, repainted, in forced colours. The days' own group is left to the
    days' outline, so it is marked once. The error summary's link takes
    focus into it, the ring and the outline staying apart; the first tick
    clears every mark, and the live check (sayRequireOne) marks it again
    the same way."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + NEW_GROUPS_REFUSED)
    group = page.locator("#report-charts")
    box = group.locator("input[type=checkbox]").first
    expect(box).to_have_attribute("aria-invalid", "true")
    expect(group).to_have_attribute("aria-describedby", "report-charts_error")
    rest(page)
    refused, placed = look(group), look(box)
    assert refused["outline"] == OUTLINE
    assert (
        refused["outlineColor"] == look(page.locator("#report-charts_error"))["colour"]
    )
    assert refused["shadow"] == "none"
    assert clipped_by(group) == []
    # Marked once: the days are outlined, not the group around them.
    assert look(page.locator("#report-weekdays"))["outline"][0] == "none"
    days = look(page.locator("#report-weekdays > .repeat-days"))
    assert days["outline"] == refused["outline"]

    if forced(page, scheme):
        mark = look(group)
        assert mark["outline"] == OUTLINE
        assert same_place(
            [mark["box"], look(box)["box"]], [refused["box"], placed["box"]]
        )
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    # The summary's link for the group, followed from the keyboard (so the
    # box's ring shows), takes focus to its first box. Its ring (2 px, 2 px
    # out) and the group's outline (from 5 px out) stay apart by at least
    # 1 px where the box sits flush with the group.
    page.locator("[data-error-summary]").get_by_role(
        "link", name="Choose at least one chart."
    ).focus()
    page.keyboard.press("Enter")
    focused(box)
    ring, mark = look(box), look(group)
    assert ring["focused"]
    assert ring["outline"] == ["solid", "2px", "2px"]
    assert mark["outline"] == refused["outline"]
    assert (ring["box"][0] - 4) - (mark["box"][0] - 5) >= 1 - 0.01
    assert (ring["box"][1] - 4) - (mark["box"][1] - 5) >= 1 - 0.01
    rest(page)

    # The mark itself changes no size or place.
    plain, plain_box = unrefused(
        page, "#report-charts input[type=checkbox]", group, box
    )
    assert plain["outline"][0] == "none"
    assert same_place([plain["box"], plain_box["box"]], [refused["box"], placed["box"]])
    page.evaluate(MARK, ["#report-charts input[type=checkbox]", "true"])

    # The first tick clears the server's refusal from every box, and the
    # outline with it (clearFieldError); unticked again, the live check
    # refuses it the same way (the tick took the server's summary item
    # away, so the group may move up, but never changes size).
    box.check()
    expect(group.locator('input[aria-invalid="true"]')).to_have_count(0)
    rest(page)
    assert look(group)["outline"][0] == "none"
    box.uncheck()
    expect(box).to_have_attribute("aria-invalid", "true")
    rest(page)
    live = look(group)
    assert (live["outline"], live["outlineColor"]) == (
        refused["outline"],
        refused["outlineColor"],
    )
    assert same_place(live["box"][2:], refused["box"][2:])


def refused_leader_roles(page, origin):
    """Create the campaign, refused for Ministry stewardship with no leader
    role ticked: the roles' require-one group inside Ministry selections."""
    page.goto(origin + ROLES_REFUSED)
    box = page.locator('input[name="ministry_leader_roles"]').first
    group = page.locator("[data-require-one]").filter(has=box)
    return group, box, page.locator("#id_ministry_leader_roles_error")


def refused_family_groups(page, origin):
    """Create the campaign's Families in Advanced, refused for no Family
    group ticked: the require-one fieldset components/choice-group.html
    draws, its refusal in the reserved line after its boxes (#3066)."""
    page.goto(origin + FAMILIES_GROUPS_REFUSED)
    box = page.locator('input[name="families_groups"]').first
    group = page.locator("[data-require-one]").filter(has=box)
    return group, box, page.locator("#id_families_groups_error")


def refused_share_methods(page, origin):
    """The pledge editor's share methods, refused in place by the server
    (refuseAtFields marks the first method's box), inside the editor's
    scrolling dialog."""
    page.goto(origin + PLEDGES)

    def refuse(route):
        """The view's refusal of the share methods (_share_refusal)."""
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps(
                {
                    "errors": [
                        {
                            "code": "invalid",
                            "field_id": f"value_share_{ONLINE}",
                            "message": "Check this value.",
                        }
                    ],
                    "refusal": {
                        "message": "Choose at least one share method: a pledge "
                        "above zero needs one.",
                        "fix": "Correct the value, then save it again.",
                    },
                }
            ),
        )

    page.route(PLEDGES_ACTION, refuse)
    editor, group = share_editor(page, 3)
    group.get_by_label("Other", exact=True).uncheck()
    editor.get_by_role("button", name="Save").click()
    box = group.get_by_label("Online giving")
    expect(box).to_have_attribute("aria-invalid", "true")
    return group, box, editor.locator(".errorlist[id]")


@pytest.mark.parametrize(
    "refused_group",
    [refused_leader_roles, refused_family_groups, refused_share_methods],
    ids=["leader-roles", "family-groups", "share-methods"],
)
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_kind_of_require_one_group_is_outlined(
    page, component_origin, scheme, refused_group
):
    """The other require-one groups the shared rule reaches, each in its own
    setting: Create the campaign's leader roles (inside Ministry
    selections) and Family groups (each the require-one fieldset
    components/choice-group.html draws, with its legend, boxes and reserved
    refusal line, #3066), and the pledge editor's share methods refused in
    place inside its scrolling dialog. Each takes the same outline, in the
    error colour and uncut by any clipping ancestor, kept in forced
    colours, and the mark itself changes no size or place."""
    page.emulate_media(color_scheme=scheme)
    group, box, message = refused_group(page, component_origin)
    expect(message).to_be_visible()
    rest(page)
    refused, placed = look(group), look(box)
    assert refused["outline"] == OUTLINE
    assert refused["outlineColor"] == look(message)["colour"]
    assert refused["shadow"] == "none"
    assert clipped_by(group) == []

    if forced(page, scheme):
        mark = look(group)
        assert mark["outline"] == OUTLINE
        assert same_place(
            [mark["box"], look(box)["box"]], [refused["box"], placed["box"]]
        )
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    # The mark itself changes no size or place.
    group.evaluate(BOXES, "false")
    rest(page)
    plain, plain_box = look(group), look(box)
    assert plain["outline"][0] == "none"
    assert same_place([plain["box"], plain_box["box"]], [refused["box"], placed["box"]])


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_refused_series_scope_is_marked_without_colour_alone(
    page, component_origin, scheme
):
    """The schedule entry's Apply this edit to, refused for This and
    following: its radios draw no border colour, so the group, which has
    its own edge, is marked as a binary choice is: the error edge doubled
    inside its padding and, in forced colours, an outline inside its
    border, kept while a radio has focus. Each radio is described by the
    refusal and the error summary's link takes focus to the first. The
    mark itself changes no size or place, and when the Admin chooses This
    reminder only the refusal clears with its mark while its room stays,
    so the radios under the pointer do not move (UI-R-011; the summary
    above leaves too, as every cleared refusal's does, so the group itself
    may move up)."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + EDIT_SERIES_REFUSED)
    group = page.locator("fieldset.schedule-series")
    first = group.locator("input[type=radio]").first
    chosen = group.get_by_role("radio", name="This and following")
    for radio in (first, chosen):
        expect(radio).to_have_attribute("aria-invalid", "true")
        described = radio.get_attribute("aria-describedby").split()
        assert "id_series-scope_error" in described
    rest(page)
    refused, placed = look(group), look(chosen)
    assert refused["shadow"] == f"{refused['border']} 0px 0px 0px 1px inset"
    assert refused["border"] == look(page.locator("#id_series-scope_error"))["colour"]
    assert refused["outline"][0] == "none"

    if forced(page, scheme):
        mark = look(group)
        assert mark["outline"] == ["solid", "1px", "-2px"]
        assert same_place(
            [mark["box"], look(chosen)["box"]], [refused["box"], placed["box"]]
        )
        chosen.focus()
        assert look(group)["outline"] == ["solid", "1px", "-2px"]
        rest(page)
    page.emulate_media(color_scheme=scheme, forced_colors="none")

    summary = page.locator("[data-error-summary]")
    summary.get_by_role("link").first.click()
    focused(first)
    assert look(group)["shadow"] == refused["shadow"]
    rest(page)

    # The mark itself changes no size or place.
    plain, plain_radio = unrefused(
        page, "fieldset.schedule-series input[type=radio]", group, chosen
    )
    assert plain["shadow"] == "none"
    assert plain["border"] != refused["border"]
    assert same_place(
        [plain["box"], plain_radio["box"]], [refused["box"], placed["box"]]
    )
    page.evaluate(MARK, ["fieldset.schedule-series input[type=radio]", "true"])
    rest(page)

    # A real choice clears the refusal: every radio's mark, the words and
    # the group's mark go, and the radios keep their place in the group,
    # which keeps its size.
    radios = group.locator("input[type=radio]")
    start = look(group)
    before = [within(look(radios.nth(index)), start) for index in range(3)]
    group.get_by_role("radio", name="This reminder only").check()
    expect(group.locator('input[aria-invalid="true"]')).to_have_count(0)
    expect(page.locator("#id_series-scope_error")).to_be_hidden()
    rest(page)
    cleared = look(group)
    assert cleared["shadow"] == "none"
    assert cleared["border"] == plain["border"]
    assert same_place(cleared["box"][2:], refused["box"][2:])
    after = [within(look(radios.nth(index)), cleared) for index in range(3)]
    assert same_place(after, before)
