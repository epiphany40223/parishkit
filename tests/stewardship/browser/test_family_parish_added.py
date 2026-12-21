"""A census change the parish added, in its field on the reviewed form (#2008).

Staff may Add a census change no Family answer asked for (#1710). The
reviewed form draws the added value in its field, editable, with an "Added
by the parish" badge directly under the field (under the address fields for
a Family address; review pipeline spec, "What the reviewed form shows").
These tests give the browser such a payload (``added`` true), at a phone and
a desktop width, and check the badge's place, its description link, that
it stays put while the Family types, that the page does not scroll sideways
and passes axe, and that an unchanged submit sends the added values the
fields showed; without JavaScript the Family page only explains that it
needs it, as before.
"""

import pytest

from .test_components import axe_violations
from .test_family_ministry import begin, ministry_form
from .test_family_response import expect, show
from .test_family_reviewed import capture, field, send_unchanged
from .waits import same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

ADDED_NICKNAME = "Dave"
ADDED_HOME = {
    "line1": "5 New St",
    "line2": "",
    "city": "Louisville",
    "region": "KY",
    "postal_code": "40202",
    "country": "US",
}


def parish_added_form():
    """A census form whose nickname and home address are parish-added."""
    form = ministry_form()
    form["ministries"] = None
    form["modules"] = ["census"]
    nickname = field(form, "nickname")
    nickname.update(value=ADDED_NICKNAME, changed=True, added=True)
    for entry in form["household"]["fields"]:
        entry["added"] = entry["name"] == "home_address"
        if entry["added"]:
            entry.update(value=dict(ADDED_HOME), changed=True)
    return form


def box(locator):
    """A locator's page position and size, unrounded.

    Not rounded: a no-shift check that subtracts two separately rounded
    boxes can differ by 1 px when a fractional edge crosses a .5 boundary
    (Firefox at 320 px), though nothing moved.
    """
    found = locator.bounding_box()
    return tuple(found[key] for key in ("x", "y", "width", "height"))


@pytest.mark.parametrize("width", [320, 1280])
def test_a_parish_added_value_is_in_its_field_with_a_badge(
    page, component_origin, axe_source, width
):
    """The field holds the added value; the badge is directly under it,
    describes it, and neither moves nor goes while the Family types; an
    unchanged submit sends the added values."""
    page.set_viewport_size({"width": width, "height": 900})
    submissions, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, parish_added_form(), capture(submissions))
    nickname = show(page, page.get_by_label("Nickname (optional)"))
    expect(nickname).to_have_value(ADDED_NICKNAME)
    badge = page.locator("#" + nickname.get_attribute("id") + "-added")
    expect(badge).to_have_text("Added by the parish")
    expect(badge).to_be_visible()
    assert (
        badge.get_attribute("id") in nickname.get_attribute("aria-describedby").split()
    )
    # Directly under the field, with only its one line between them, which
    # holds its error or its status (#2668).
    assert box(badge)[1] >= box(nickname)[1] + box(nickname)[3]
    assert badge.evaluate(
        "(node, id) => node.previousElementSibling.contains("
        "document.getElementById(id + '-status'))",
        nickname.get_attribute("id"),
    )
    # Only fields drawn with an added value carry a badge.
    assert page.locator(".parish-added").count() == 2
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Scanned at the page's end, where the sticky button row covers no
    # control; elsewhere axe counts whatever field the window ends on, under
    # the row, as an obscured target (as test_family_field_errors does).
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    assert axe_violations(page, axe_source) == []

    # Typing changes nothing about the badge: same place under the field
    # (measured from the field, as typing may scroll the page), same words.
    def offset():
        """The badge's place and size relative to the field, both measured
        in one script run, so in the same frame.

        Two separate ``bounding_box`` calls are two round trips: Firefox
        scrolls the typed-in field's caret into view at its next refresh,
        and a scroll landing between them moved the field's box but not
        yet the badge's, so the offset was off by the scroll (#2509).
        """
        return badge.evaluate(
            """(node, field) => {
                const own = node.getBoundingClientRect();
                const from = document.getElementById(field).getBoundingClientRect();
                return [own.x - from.x, own.y - from.y, own.width, own.height];
            }""",
            nickname.get_attribute("id"),
        )

    before = offset()
    nickname.fill("Davey")
    expect(badge).to_have_text("Added by the parish")
    # Under half a pixel is sub-pixel layout noise; a real shift is >= 1 px.
    after = offset()
    assert same_place(after, before), (after, before)
    nickname.fill(ADDED_NICKNAME)
    after = offset()
    assert same_place(after, before), (after, before)
    home = page.locator("#family-home_address-added")
    show(page, home)
    expect(home).to_have_text("Added by the parish")
    expect(page.locator("#family-home_address-line1")).to_have_value("5 New St")
    group = home.locator("xpath=ancestor::fieldset[1]")
    assert group.get_attribute("aria-describedby") == "family-home_address-added"
    line1 = page.locator("#family-home_address-line1")
    assert (
        "family-home_address-added" in line1.get_attribute("aria-describedby").split()
    )
    # Under the address fields: after the last control of the fieldset.
    assert home.evaluate(
        "node => !node.nextElementSibling ||"
        " !node.nextElementSibling.matches('input, select, label')"
    )
    country = page.locator("#family-home_address-country")
    assert box(home)[1] >= box(country)[1] + box(country)[3]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # At the page's end, as above: choosing Change details may have scrolled it.
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    assert axe_violations(page, axe_source) == []
    send_unchanged(page)
    (sent,) = submissions
    assert sent["members"]["3"]["nickname"] == ADDED_NICKNAME
    assert sent["family"]["home_address"]["line1"] == "5 New St"
    assert not errors


def test_without_javascript_the_page_only_says_it_needs_it(
    browser_engine, component_origin
):
    """The Family form needs JavaScript (its noscript notice); with it off
    the page explains so and shows no form, and so no badge."""
    context = browser_engine.new_context(java_script_enabled=False)
    try:
        page = context.new_page()
        page.route(
            "**/family/form",
            lambda route: route.fulfill(json={"form": parish_added_form()}),
        )
        page.goto(component_origin + "/family")
        assert "enable JavaScript" in page.locator("noscript").inner_text()
        assert "Added by the parish" not in page.locator("body").inner_text()
    finally:
        context.close()
