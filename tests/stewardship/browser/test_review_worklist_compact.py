"""The review worklist's compact top (#1653), on every page built on it.

Its filters sit on one row at laptop width, so with the Testing banner
shown the first table row starts inside a 1366×768 window on Census
changes, Additional information, Pledges, Limitations and Ministry
requests (where it started about 1,037 px down). Ministry requests' By
Ministry counts are a closed disclosure under the page header, remembered
open per browser (remember-open-v1.js) without moving the page after it
shows; the page has no About panel beside it since its help topic took
its place (#3196, batch 1). At phone widths the fields stack with no
sideways scroll, and the dark scheme passes axe's contrast checks. In
Chromium and WebKit.
"""

import pytest

from .census_components import PATH as CENSUS
from .followup_components import ENTRY, REQUESTS
from .information_components import PATH as INFORMATION
from .limitations_components import PATH as LIMITATIONS
from .pledges_components import PATH as PLEDGES
from .test_charts import assert_clean, watch
from .waits import eventually

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
PAGES = (CENSUS, INFORMATION, PLEDGES, LIMITATIONS, REQUESTS, ENTRY)
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
# Each field cell of the filter form (not the buttons' pair), with its box.
CELLS = """() => [...document.querySelectorAll(
  '#table-filters > div:not(.filter-actions)')].map((cell) => {
  const box = cell.getBoundingClientRect();
  return {left: box.left, right: box.right, bottom: box.bottom};
})"""
FIRST_ROW = "#table tbody tr"
SUMMARY = "details.by-ministry > summary"
KEY = "pk-remember-open:ministry-requests-by-ministry"


def top(page, selector):
    """The first match's top edge on the page, scroll included."""
    return page.locator(selector).first.evaluate(
        "node => node.getBoundingClientRect().top + scrollY"
    )


def no_sideways_scroll(page):
    """The page is no wider than the window."""
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_first_row_starts_on_a_laptop_screen(page, component_origin):
    """At 1366×768, with the Testing banner and every About and By Ministry
    disclosure closed, each worklist's filter fields share one row with
    Apply filters and Clear filters, and its first row starts inside the
    window."""
    page.set_viewport_size({"width": 1366, "height": 768})
    for path in PAGES:
        page.goto(component_origin + path)
        page.evaluate("document.fonts.ready")
        bottoms = {round(cell["bottom"]) for cell in page.evaluate(CELLS)}
        assert max(bottoms) - min(bottoms) <= 1, (path, bottoms)
        pair = page.locator("#table-filters .filter-actions")
        assert pair.get_attribute("data-filter-place") in ("beside", "stacked"), path
        assert top(page, FIRST_ROW) < 768, (path, top(page, FIRST_ROW))
        assert no_sideways_scroll(page), path


@pytest.mark.parametrize("width", [390, 320])
def test_narrow_windows_stack_the_fields(page, component_origin, width):
    """On a phone each filter field takes the form's whole width, one
    under another, and nothing scrolls sideways."""
    page.set_viewport_size({"width": width, "height": 768})
    for path in PAGES:
        page.goto(component_origin + path)
        cells = page.evaluate(CELLS)
        lefts = {round(cell["left"]) for cell in cells}
        rights = {round(cell["right"]) for cell in cells}
        assert len(lefts) == 1 and len(rights) == 1, (path, cells)
        assert len({round(cell["bottom"]) for cell in cells}) == len(cells), path
        assert no_sideways_scroll(page), path


def test_by_ministry_opens_in_place_under_the_heading(page, component_origin):
    """By Ministry starts closed, its control the first thing under the page
    header (a converted page's heading line holds its Help slot, #2767).
    Opening it shows the counts below its control without moving the
    heading, the control or the filters' row, which only moves down by the
    counts' height; closing it puts everything back."""
    page.set_viewport_size({"width": 1366, "height": 768})
    errors = watch(page)
    page.goto(component_origin + REQUESTS)
    summary = page.locator(SUMMARY)
    section = page.locator("#by-ministry")
    assert not section.is_visible()
    heading = page.locator("h1").bounding_box()
    closed = summary.bounding_box()
    # Under the heading, and the first thing after the page header.
    assert closed["y"] >= heading["y"] + heading["height"] - 1
    assert page.evaluate(
        "document.querySelector('.page-header-help').nextElementSibling"
        ".matches('details.by-ministry')"
    )
    cells = page.evaluate(CELLS)
    filters = top(page, "#table-filters")
    summary.click()
    assert section.is_visible()
    assert summary.get_attribute("aria-expanded") in (None, "true")
    assert summary.bounding_box() == closed
    shifted = top(page, "#table-filters") - filters
    counts = section.bounding_box()
    # The counts sit below the control and above the filters, which
    # move down by the counts' room and keep their row as it was.
    assert counts["y"] >= heading["y"] + heading["height"] - 1
    assert counts["y"] + counts["height"] <= top(page, "#table-filters")
    moved = page.evaluate(CELLS)
    assert [cell["left"] for cell in moved] == [cell["left"] for cell in cells]
    assert all(
        abs(after["bottom"] - before["bottom"] - shifted) < 1
        for before, after in zip(cells, moved, strict=True)
    )
    summary.click()
    assert not section.is_visible()
    assert top(page, "#table-filters") == filters
    assert summary.bounding_box() == closed
    assert_clean(page, errors)


def test_by_ministry_is_remembered_open_before_the_page_shows(page, component_origin):
    """Opened once, By Ministry is open on the next visit, already when the
    filters that follow it are parsed, so nothing moves after the page
    shows. Closing it forgets it; the page stores nothing else."""
    page.set_viewport_size({"width": 1366, "height": 768})
    # Record whether By Ministry was open when the filter form was parsed.
    page.add_init_script(
        """new MutationObserver((records, observer) => {
          const form = document.getElementById('table-filters');
          if (!form) return;
          window.__openWhenParsed = document.querySelector('details.by-ministry').open;
          observer.disconnect();
        }).observe(document, {childList: true, subtree: true});"""
    )
    errors = watch(page)
    page.goto(component_origin + REQUESTS)
    assert page.evaluate("window.__openWhenParsed") is False
    page.locator(SUMMARY).click()
    # The toggle event that stores it is a task of its own.
    eventually(page, f"localStorage.getItem('{KEY}')", "open")
    page.reload()
    assert page.evaluate("window.__openWhenParsed") is True
    assert page.locator("#by-ministry").is_visible()
    page.locator(SUMMARY).click()
    eventually(page, f"localStorage.getItem('{KEY}')", None)
    page.reload()
    assert page.evaluate("window.__openWhenParsed") is False
    assert_clean(page, errors)


def test_by_ministry_without_storage_starts_closed(page, component_origin):
    """With browser storage refused (a private window, blocked site data),
    By Ministry starts closed and still opens and closes, with no error."""
    page.add_init_script(
        """Object.defineProperty(window, 'localStorage', {get() {
          throw new DOMException('blocked', 'SecurityError'); }});"""
    )
    errors = watch(page)
    page.goto(component_origin + REQUESTS)
    section = page.locator("#by-ministry")
    assert not section.is_visible()
    page.locator(SUMMARY).click()
    assert section.is_visible()
    page.locator(SUMMARY).click()
    assert not section.is_visible()
    assert_clean(page, errors)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_compact_top_passes_axe_in_both_schemes(
    page, component_origin, axe_source, scheme
):
    """Each page's compact top, with By Ministry open, has no WCAG
    violation (contrast included) in the light and the dark scheme, at a
    laptop and a phone width."""
    page.emulate_media(color_scheme=scheme)
    for width in (1366, 390):
        page.set_viewport_size({"width": width, "height": 768})
        for path in PAGES:
            page.goto(component_origin + path)
            assert page.evaluate("document.documentElement.dataset.theme") == scheme
            # Open (it may already be, remembered from the last visit).
            page.locator("details.by-ministry").evaluate_all(
                "panels => panels.forEach((panel) => { panel.open = true; })"
            )
            page.evaluate(axe_source)
            assert page.evaluate(AXE) == [], (width, path)
