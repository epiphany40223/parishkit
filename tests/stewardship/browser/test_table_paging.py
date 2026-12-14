"""A table that fits one page shows only its count, and nothing moves when an
in-place change takes a table from long to short or back (#3147; UX
conventions, "Admin tables").

Two pages stand for them all: Ministries, on the converted Admin base, and
Background work, on the classic one. Each test answers the page's own reads
with another length of the same table, as a filter's or a re-read's answer
would be.
"""

import pytest

from .in_place_components import (
    BACKGROUND,
    BACKGROUND_LONG,
    BACKGROUND_SHORT,
)
from .test_admin_notices import open_page
from .test_auto_refresh import TICK, opened
from .test_live_status_in_place import answer_reads

# Autouse: answers the header's Background work poll (see test_auto_refresh.py).
from .test_system_health import background_counts  # noqa: F401
from .waits import eventually, has_count, has_text, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

CONVERTED, CONVERTED_LONG = "/ministries", "/ministries-long"
# Each base's page with its short and its long table, and the button that
# applies its filter.
BASES = {
    "converted": (CONVERTED, CONVERTED_LONG),
    "classic": (BACKGROUND_SHORT, BACKGROUND_LONG),
}
CONTROLS = "#table .table-nav-controls"
IDLE = "() => !document.querySelector('[aria-busy=true]')"
# Where the table's headings start, and how tall the line above them is.
PLACE = """() => {
  const top = (node) => node.getBoundingClientRect().top + scrollY;
  return {
    headings: top(document.querySelector('#table thead')),
    line: document.querySelector('#table .table-nav').getBoundingClientRect().height,
  };
}"""
# How many lines the words "Rows per page" take, and whether the select is
# beside them.
LABEL = """() => {
  const label = document.querySelector('#table .table-nav label');
  const range = document.createRange();
  range.selectNodeContents(label.firstChild);
  const words = range.getBoundingClientRect();
  const box = label.querySelector('select').getBoundingClientRect();
  return [new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size,
    box.left >= words.right - 1 && box.top < words.bottom && box.bottom > words.top];
}"""


def answer(page, origin, path, shown):
    """Answer every later read of ``path`` with the page ``shown`` names."""

    def handle(route):
        route.fulfill(response=route.fetch(url=origin + shown[0]))

    page.route(f"**{path}?*", handle)


@pytest.mark.parametrize("width", [1366, 390, 320])
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("base", BASES)
def test_a_table_that_fits_shows_only_its_count(
    page, component_origin, axe_source, base, scheme, width
):
    """One line, above the table, with no page number, no control and no
    navigation landmark; a long table has its controls above and below, with
    "Rows per page" on one line beside its box. Neither widens the page, and
    axe finds nothing in either."""
    from .test_components import axe_violations

    short, long = BASES[base]
    problems = open_page(page, component_origin, short, width=width, scheme=scheme)
    line = page.locator("#table .table-nav")
    has_count(line, 1)
    rows = page.locator("#table tbody tr").count()
    has_text(line, f"Showing 1–{rows} of {rows}")
    assert page.locator("#table [data-page-position], #table select").count() == 0
    assert page.locator("#table nav").count() == 0
    assert line.evaluate(
        "line => line.compareDocumentPosition("
        "document.querySelector('#table table')) & 4"
    )
    sideways = "document.documentElement.scrollWidth - innerWidth"
    assert page.evaluate(sideways) <= 0
    assert axe_violations(page, axe_source) == []
    page.goto(component_origin + long)
    has_count(page.locator(CONTROLS), 2)
    assert page.locator("#table nav.table-nav[aria-label]").count() == 2
    assert page.evaluate(LABEL) == [1, True]
    assert page.evaluate(sideways) <= 0
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [1366, 760, 641, 390, 320])
def test_a_filter_moves_no_heading_between_long_and_short(
    page, component_origin, width
):
    """A filter takes the table from 60 rows to 2 and back: the headings stay
    exactly where they are, the line above them as tall, at every width,
    phones included, where the controls wrap under the count."""
    open_page(page, component_origin, CONVERTED_LONG, width=width)
    shown = [f"{CONVERTED}?q=Lectors&size=50&sort=name"]
    answer(page, component_origin, CONVERTED_LONG, shown)
    before = page.evaluate(PLACE)
    page.get_by_label("Search by name").fill("Lectors")
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator(CONTROLS), 0)
    eventually(page, IDLE)
    after = page.evaluate(PLACE)
    assert after["headings"] == pytest.approx(before["headings"], abs=0.6)
    assert after["line"] == pytest.approx(before["line"], abs=0.6)
    has_text(page.get_by_role("status").filter(has_text="Showing"), "Showing 1–1 of 1")
    shown[0] = CONVERTED_LONG
    page.get_by_role("button", name="Clear filters").click()
    has_count(page.locator(CONTROLS), 2)
    eventually(page, IDLE)
    back = page.evaluate(PLACE)
    assert back["headings"] == pytest.approx(before["headings"], abs=0.6)


@pytest.mark.parametrize("width", [1366, 1280])
@pytest.mark.parametrize("base", BASES)
def test_the_line_is_as_tall_with_and_without_controls(
    page, component_origin, base, width
):
    """On a desktop the controls share the count's line, and a page that opens
    short has the same line, so a filter that makes the table long moves
    nothing either."""
    short, long = BASES[base]
    open_page(page, component_origin, short, width=width)
    one = page.evaluate(PLACE)
    page.goto(component_origin + long)
    visible(page.locator(CONTROLS).first)
    assert page.evaluate(PLACE) == pytest.approx(one, abs=0.6)


@pytest.mark.parametrize("which", ["first", "last"])
def test_focus_goes_to_the_table_when_its_controls_go(page, component_origin, which):
    """Next answers with a table that now fits one page: the controls are
    gone, so focus goes to the table's own scroll region, the page is not
    scrolled, and the rows now shown are announced."""
    page.set_viewport_size({"width": 1280, "height": 500})
    page.goto(component_origin + BACKGROUND_LONG)
    answer(page, component_origin, BACKGROUND_LONG, [BACKGROUND_SHORT])
    following = page.get_by_role("link", name="Next")
    following = following.first if which == "first" else following.last
    following.scroll_into_view_if_needed()
    page.evaluate("scrollBy(0, 5)")
    offset = page.evaluate("scrollY")
    following.click()
    has_count(page.locator(CONTROLS), 0)
    eventually(page, "() => document.activeElement.matches('#table .table-scroll')")
    # A shorter page cannot be scrolled as far as a longer one.
    furthest = page.evaluate("document.documentElement.scrollHeight - innerHeight")
    assert page.evaluate("scrollY") == pytest.approx(min(offset, furthest), abs=1)
    has_text(page.get_by_role("status").filter(has_text="Showing"), "Showing 1–3 of 3")


def test_a_reread_that_takes_the_controls_keeps_focus_on_the_table(
    page, component_origin
):
    """A periodic re-read finds the table short: focus that was on Next goes
    to the table, not to the top of the page, and nothing scrolls."""
    opened(page, component_origin, BACKGROUND)
    answer_reads(page, component_origin, BACKGROUND, BACKGROUND_SHORT)
    page.locator("#table [data-table-next]").last.focus()
    offset = page.evaluate("scrollY")
    page.clock.fast_forward(TICK)
    has_count(page.locator(CONTROLS), 0)
    eventually(page, "() => document.activeElement.matches('#table .table-scroll')")
    assert page.evaluate("scrollY") == pytest.approx(offset, abs=1)
