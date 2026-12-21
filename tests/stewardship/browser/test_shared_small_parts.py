"""The small shared parts look the same on every Admin page (#2804, step 6).

The "i" button and its note, plain badges, the Edited chip, a money field's
"$", a field's reserved error line and the export row's status line were
each drawn by more than one page group's sheet, with differences. Each is
drawn once now, so the pages of different groups give the same readings,
and those are the family's own (UI-R-005, UI-R-022).
"""

import pytest

from .pledges_components import PATH as PLEDGES
from .pledges_components import SHARES_EVERY
from .test_components import axe_violations
from .test_pledges_to_enter import icon
from .waits import eventually, painted, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

REPORT = "/financial-report"

# An element's computed values for the named properties.
STYLE = """(node, names) => {
  const style = getComputedStyle(node);
  return Object.fromEntries(names.map((name) => [name, style[name]]));
}"""

# The same properties of a fresh element with these classes, as the family's
# sheets draw it, and then taken away.
FAMILY = """([classes, names]) => {
  const node = document.createElement('span');
  node.className = classes;
  document.querySelector('main .page').append(node);
  const style = getComputedStyle(node);
  const found = Object.fromEntries(names.map((name) => [name, style[name]]));
  node.remove();
  return found;
}"""

# A colour token as the browser computes it.
TOKEN = """(name) => {
  const node = document.createElement('span');
  node.style.color = `var(${name})`;
  document.querySelector('main .page').append(node);
  const colour = getComputedStyle(node).color;
  node.remove();
  return colour;
}"""

CHIP = ["color", "backgroundColor", "borderTopColor", "fontSize", "fontWeight"]


def opened(page, origin, path, scheme="light", width=1366):
    """Open one component page with the pointer off every control."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    page.mouse.move(0, 0)
    painted(page)


# A Reports page's filters and headings, a figure's unknown value, a
# settings form and System health: one page of each group that drew the "i"
# its own way, and two that drew the shared sheet's.
TIPS = {
    REPORT: "th .tip-toggle",
    "/participation-unknown": ".stat-value .tip-toggle",
    "/campaign-settings-live": ".label-row .tip-toggle",
    "/system-health": ".tip-toggle",
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_i_button_and_its_note_are_the_familys(page, component_origin, scheme):
    """On each page the button is the family's plain info icon in a 24 px
    box, tinted while hovered or open, and its note has the family's text
    size, edge and layer."""
    failures = []
    for path, selector in TIPS.items():
        opened(page, component_origin, path, scheme)
        muted, text, edge, hover, sunken = (
            page.evaluate(TOKEN, name)
            for name in (
                "--text-muted",
                "--text",
                "--border-control",
                "--surface-hover",
                "--surface-sunken",
            )
        )
        clear = "rgba(0, 0, 0, 0)"
        button = page.locator(selector + ":visible").first
        button.scroll_into_view_if_needed()
        painted(page)
        look = ["color", "backgroundColor", "borderTopColor"]
        size = button.bounding_box()
        mark = button.locator("svg.icon").count()
        href = mark and button.locator("use").get_attribute("href")
        found = {
            "icon": bool(href) and href.endswith("icons.svg#i-info"),
            "letter": button.inner_text().strip(),
            "size": [round(size["width"]), round(size["height"])],
            "rest": button.evaluate(STYLE, look),
        }
        button.hover()
        found["hover"] = button.evaluate(STYLE, look)["backgroundColor"]
        button.click()
        note = page.locator("#" + button.get_attribute("aria-controls"))
        visible(note)
        page.mouse.move(0, 0)
        page.evaluate("document.activeElement.blur()")
        found["open"] = button.evaluate(STYLE, look)
        found["note"] = note.evaluate(
            STYLE, ["fontSize", "borderTopColor", "zIndex", "color"]
        )
        wanted = {
            "icon": True,
            "letter": "",
            "size": [24, 24],
            # No ring and no fill until it is hovered or open.
            "rest": {
                "color": muted,
                "backgroundColor": clear,
                "borderTopColor": clear,
            },
            "hover": hover,
            "open": {
                "color": text,
                "backgroundColor": sunken,
                "borderTopColor": edge,
            },
            "note": {
                "fontSize": "13px",
                "borderTopColor": edge,
                "zIndex": "60",
                "color": text,
            },
        }
        failures += [
            (path, key, found[key], wanted[key])
            for key in wanted
            if found[key] != wanted[key]
        ]
    assert failures == []


# Pages of the groups whose plain badges differed: the report's share
# methods, the worklists' stages and a Member's New Member mark.
BADGES = {
    REPORT: ".status-badge:not(.edited-chip, .status-badge-on)",
    SHARES_EVERY: ".stage-chip:not([class*=status-])",
    "/census-changes-new-member": ".status-badge:not(.edited-chip)",
}
# And those that draw the Edited chip.
EDITED = ("/financial-wide", SHARES_EVERY, "/followup-edited-item")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_plain_badge_is_the_familys_neutral_one(page, component_origin, scheme):
    """A stage chip and a status badge read as .badge-neutral does."""
    failures = []
    for path, selector in BADGES.items():
        opened(page, component_origin, path, scheme)
        wanted = page.evaluate(FAMILY, ["badge badge-neutral", CHIP])
        found = page.locator(selector + ":visible").first.evaluate(STYLE, CHIP)
        if found != wanted:
            failures.append((path, found, wanted))
    assert failures == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_edited_chip_has_the_accent_on_every_page(page, component_origin, scheme):
    """The Edited chip reads as .badge-info does, on a report, a worklist
    and Ministry follow-up alike."""
    failures = []
    for path in EDITED:
        opened(page, component_origin, path, scheme)
        wanted = page.evaluate(FAMILY, ["badge badge-info", CHIP])
        found = page.locator(".edited-chip:visible").first.evaluate(STYLE, CHIP)
        if found != wanted:
            failures.append((path, found, wanted))
    assert failures == []


def borders(page, field):
    """The edge of a money field and of the "$" before it, at rest, hovered
    and focused, with the "$" box's own colour."""
    read = """(input) => [input, input.previousElementSibling]
      .map((node) => getComputedStyle(node).borderTopColor)"""
    prefix = field.locator("xpath=preceding-sibling::*[1]")
    field.scroll_into_view_if_needed()
    page.mouse.move(0, 0)
    page.evaluate("document.activeElement?.blur()")
    painted(page)
    box = field.bounding_box()
    found = {"rest": field.evaluate(read)}
    field.hover()
    found["hover"] = field.evaluate(read)
    page.mouse.move(0, 0)
    field.focus()
    found["focus"] = field.evaluate(read)
    assert field.bounding_box() == box
    return found, prefix.evaluate(STYLE, ["backgroundColor"])["backgroundColor"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_money_fields_dollar_box_follows_its_field(page, component_origin, scheme):
    """Financial stewardship's filter and Pledges' editor: the "$" has the
    family's sunken box and takes the field's edge at rest, hovered and
    focused, while neither changes size."""
    failures = []
    for path in (REPORT, PLEDGES):
        opened(page, component_origin, path, scheme)
        if path == PLEDGES:
            icon(page, 3, "Edit").click()
            field = page.locator("dialog[open]").get_by_label("Annual pledge in")
        else:
            field = page.get_by_label("At least in dollars")
        visible(field)
        found, fill = borders(page, field)
        failures += [
            (path, state, pair) for state, pair in found.items() if pair[0] != pair[1]
        ]
        # The three states differ, so a field that never changed cannot pass.
        assert len({pair[0] for pair in found.values()}) == 3, found
        sunken = page.evaluate(TOKEN, "--surface-sunken")
        if fill != sunken:
            failures.append((path, "fill", fill, sunken))
    assert failures == []


def test_a_reserved_error_line_is_one_line_of_its_text(page, component_origin):
    """The least height of a field's error line is its own line height, on
    the Reports pages and on a settings form."""
    failures = []
    for path in (REPORT, "/campaign-settings-editor-refused"):
        opened(page, component_origin, path)
        line = page.locator(".field-error-line").first
        found = line.evaluate(STYLE, ["minHeight", "lineHeight"])
        if abs(float(found["minHeight"][:-2]) - float(found["lineHeight"][:-2])) > 0.1:
            failures.append((path, found))
    assert failures == []


@pytest.mark.parametrize("width,lines", [(320, 3), (1366, 2)])
def test_the_export_status_line_keeps_its_room(page, component_origin, width, lines):
    """The empty status line under a report's export row holds two lines,
    three on a phone, from the shared sheet alone."""
    opened(page, component_origin, REPORT, width=width)
    status = page.locator("#financial-export-status")
    assert status.inner_text() == ""
    line = float(status.evaluate(STYLE, ["lineHeight"])["lineHeight"][:-2])
    assert abs(status.bounding_box()["height"] - lines * line) < 1


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", [SHARES_EVERY, "/financial-wide"])
def test_the_parts_are_accessible_with_a_note_open(
    page, component_origin, axe_source, path, scheme
):
    """Axe finds nothing on a page with badges, the Edited chip, a money
    field and an "i", with a note open."""
    opened(page, component_origin, path, scheme)
    button = page.locator("main .tip-toggle:visible").first
    button.click()
    eventually(
        page,
        "document.querySelectorAll('main .tip-toggle[aria-expanded=true]').length",
        1,
    )
    assert axe_violations(page, axe_source) == []
