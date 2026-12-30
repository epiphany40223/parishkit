"""Naming many leaders and seeing a slip, in the browser (#4054).

The status line of the step after Campaign settings names the Ministries the
save removed and added, within the lines it always keeps; New user's dialog says
that an address leads nothing and still applies; Leaders by Ministry counts the
Ministries without a leader; and Leaders to add says when no campaign asks about
Ministries. Each in the light and the dark scheme, with axe.
"""

import pytest

from .ministry_leaders_components import PAGE
from .stepper_components import CONTENT, DIRECT_MINISTRIES, MINISTRIES_LINE
from .test_components import axe_violations
from .user_components import LEADERS_TAB, NEW_LEADS_NONE, NO_CAMPAIGN_LIST
from .waits import available, focused, has_attribute, has_text, hidden, visible

pytestmark = [
    pytest.mark.parametrize("browser_engine", ["chromium", "webkit"], indirect=True),
    pytest.mark.parametrize("scheme", ["light", "dark"]),
]

LINE = "#campaign-step-outcome"
TIP = ".admin-tip[aria-hidden=true]"
# Whether nothing covers the element's middle.
ON_TOP = """(node) => {
  const box = node.getBoundingClientRect();
  const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
  return node.contains(document.elementFromPoint(x, y));
}"""
PLACES = """() => ['#campaign-step-outcome', 'main h1', '#campaign-step-actions']
  .map(name => document.querySelector(name).getBoundingClientRect())
  .map(box => [Math.round(box.top + window.scrollY), Math.round(box.height)])"""


def opened(page, address, scheme, width=1366):
    """Open ``address`` in ``scheme`` at ``width``."""
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(address)


def saved(page, origin):
    """Save Campaign settings; the next step's status line and its words."""
    page.goto(origin + DIRECT_MINISTRIES)
    page.get_by_label("Campaign name").fill("Renamed")
    save = page.locator("[data-campaign-save]")
    available(save)
    save.click()
    page.wait_for_url(origin + CONTENT)
    line = page.locator(LINE)
    visible(line)
    return line, line.evaluate("node => node.textContent")


@pytest.mark.parametrize("width", [320, 1366])
def test_the_saved_line_names_the_ministries_and_moves_nothing(
    page, component_origin, axe_source, scheme, width
):
    """The longest usual line, seven names removed: the next step's page is laid
    out as it is with an empty line, and the names are text."""
    opened(page, component_origin + CONTENT, scheme, width)
    visible(page.locator("#campaign-step-actions"))
    before = page.evaluate(PLACES)
    line, words = saved(page, component_origin)
    assert words.startswith("Campaign settings saved. Applied at ")
    assert words.endswith(". " + str(MINISTRIES_LINE))
    assert "and 2 more" in words and "<b>meals</b>" in words
    assert line.locator("b").count() == 0
    assert line.get_attribute("title") is None
    assert page.evaluate(PLACES) == before
    if width == 1366:
        # Nothing is cut short on a desktop, so there is no tip.
        assert line.evaluate("node => node.scrollHeight <= node.clientHeight")
        assert line.get_attribute("tabindex") == "-1"
        assert page.locator(TIP).count() == 0
    else:
        has_text(page.locator(TIP), words)
        visible(page.locator(TIP))
    assert axe_violations(page, axe_source) == []


def test_the_keyboard_reads_a_cut_line_whole(page, component_origin, scheme):
    """The tip opens with the step, Escape and moving on hide it, and the cut
    line is a tab stop, so that the keyboard gets back to it. The line says it
    once: the tip is hidden from screen readers."""
    opened(page, component_origin + CONTENT, scheme, 320)
    line, words = saved(page, component_origin)
    tip = page.locator(TIP)
    visible(tip)
    focused(line)
    has_attribute(line, "tabindex", "0")
    assert line.get_attribute("aria-describedby") is None
    page.keyboard.press("Escape")
    hidden(tip)
    focused(line)
    line.evaluate("node => node.blur()")
    line.focus()
    visible(tip)
    has_text(tip, words)
    # Scrolled out of view, the line takes its tip along.
    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    hidden(tip)


def test_a_tap_reads_a_cut_line_whole_and_the_next_one_hides_it(
    browser_engine, component_origin, scheme
):
    """On a touch screen the tip gives the step's heading free at the next tap,
    also one on the heading under it, and a tap on the line shows it again."""
    context = browser_engine.new_context(
        has_touch=True,
        viewport={"width": 320, "height": 800},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    try:
        page = context.new_page()
        page.goto(component_origin + CONTENT)
        line, words = saved(page, component_origin)
        tip, heading = page.locator(TIP), page.locator("main h1")
        visible(tip)
        heading.tap(force=True)
        hidden(tip)
        assert heading.evaluate(ON_TOP)
        line.tap()
        visible(tip)
        has_text(tip, words)
        heading.tap(force=True)
        hidden(tip)
    finally:
        context.close()


def test_the_dialog_says_that_the_address_leads_nothing(
    page, component_origin, axe_source, scheme
):
    """A plain note, heard with the summary; Apply stays available."""
    opened(page, component_origin + NEW_LEADS_NONE, scheme)
    page.locator("#id_email").fill("n@example.org")
    page.locator("#id_name").fill("Smith, Ann")
    button = page.get_by_role("button", name="Add the user")
    available(button)
    button.click()
    dialog = page.get_by_role("dialog", name="Add this user?")
    visible(dialog)
    note = dialog.locator("#user-review-leads-none")
    visible(note)
    assert "this address leads none of this campaign's Ministries" in note.inner_text()
    assert "choose Cancel, then Staff." in note.inner_text()
    assert "user-review-leads-none" in dialog.get_attribute("aria-describedby")
    available(dialog.get_by_role("button", name="Apply"))
    assert axe_violations(page, axe_source) == []


def test_leaders_by_ministry_counts_those_without_a_leader(
    page, component_origin, axe_source, scheme
):
    """The line stands above the table and matches its rows."""
    opened(page, component_origin + PAGE + "?tab=by-ministry", scheme)
    has_text(
        page.locator("#ministry-coverage-unled"),
        "Ministries without a leader in ParishSoft: 1 of 12.",
    )
    rows = page.locator(".ministry-coverage-table tbody tr")
    assert rows.count() == 12
    assert rows.get_by_text("No leader in ParishSoft", exact=True).count() == 1
    assert axe_violations(page, axe_source) == []


def test_leaders_to_add_says_that_no_campaign_asks(
    page, component_origin, axe_source, scheme
):
    """Not that every leader is a user already."""
    opened(page, component_origin + NO_CAMPAIGN_LIST + LEADERS_TAB, scheme)
    has_text(
        page.locator("#leaders-import-reason"),
        "Nothing to import yet: no current campaign asks about Ministries.",
    )
    visible(page.get_by_text("Nobody leads a Ministry yet, because there is no"))
    assert page.get_by_role("button", name="Import all").is_disabled()
    assert axe_violations(page, axe_source) == []
