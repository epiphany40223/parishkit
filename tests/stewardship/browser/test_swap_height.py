"""A swapped region's height hold always comes off (#3212, #3220).

The shared swapRegion (ui-v1.js) gives a region's fresh copy the old
region's height while it goes in and is enhanced, so WebKit's early layout
of a size container cannot pull the reader up, and then gives the copy its
own height back. These tests pin that release in every engine, Chromium
included (pull request runs test Stewardship pages in Chromium only, and
the WebKit scroll tests are the only other guard): a region keeps no inline
height afterwards, a data-keep-height region gets its own hold back, a
parishkit:swap listener's height survives, and an enhancement error still
releases the hold. They use the small in-place form page
(in_place_components.py), whose Save swaps the #saved region.
"""

import pytest

from .in_place_components import FORM
from .waits import has_text

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

VIEWPORT = {"width": 1280, "height": 500}
REGION = "#saved"
# Marks the region the page opened with, so a test can tell the fresh copy
# from it: only a swap replaces the element.
MARK_OLD = "document.querySelector('#saved').dataset.old = 'yes'"
# The fresh copy's inline min-height ("" when it has none).
MIN_HEIGHT = "e => e.style.minHeight"


def _save(page):
    """Save without Playwright scrolling the button into view (a test may
    have placed the reader below it), and wait for the swapped region."""
    page.evaluate(MARK_OLD)
    page.evaluate("document.getElementById('save').click()")
    has_text(page.locator("#saved-count"), "Saved 1 times")
    assert page.locator(REGION).evaluate("e => e.dataset.old") is None


def test_a_swapped_region_keeps_no_inline_height(page, component_origin):
    """After a swap the fresh copy carries no min-height: the old region's
    height held while it went in is gone, so a shorter copy can shorten
    the page."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FORM)
    _save(page)
    assert page.locator(REGION).evaluate(MIN_HEIGHT) == ""


def test_a_keep_height_region_gets_its_own_hold_back(page, component_origin):
    """A data-keep-height region keeps only what the reader's place needs
    (heldHeight), not the full old height the swap held it at. With the
    reader 50 px above the page's foot that is the region's height less 50
    px."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FORM)
    page.evaluate(
        "document.querySelector('#saved').setAttribute('data-keep-height', '')"
    )
    page.evaluate(
        "window.scrollTo(0, document.documentElement.scrollHeight"
        " - document.documentElement.clientHeight - 50)"
    )
    # heldHeight's own sum: the height that keeps the page's foot at the
    # viewport's bottom edge, however short the region's content gets.
    height, expected = page.locator(REGION).evaluate(
        """(region) => {
            const root = document.documentElement;
            const height = region.getBoundingClientRect().height;
            const rest = root.scrollHeight - height;
            return [height, window.scrollY + root.clientHeight - rest];
        }"""
    )
    assert 0 < expected < height - 25, "the hold must differ from the full height"
    _save(page)
    kept = page.locator(REGION).evaluate(MIN_HEIGHT)
    assert kept.endswith("px")
    # The region's height can change by a pixel or so while the save is in
    # flight (it is measured again at the swap); the full old height would
    # be about 50 px more.
    assert abs(float(kept[:-2]) - expected) < 3


def test_a_swap_listener_keeps_the_height_it_set(page, component_origin):
    """A parishkit:swap listener that sets the region's min-height while the
    copy is enhanced (as withdraw's keep-height hold can) keeps it: the
    swap's own hold comes off only while it is still in place."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FORM)
    page.evaluate(
        """() => document.addEventListener('parishkit:swap', (event) => {
            if (event.target.id === 'saved') event.target.style.minHeight = '123px';
        })"""
    )
    _save(page)
    assert page.locator(REGION).evaluate(MIN_HEIGHT) == "123px"


def test_an_enhancement_error_still_releases_the_hold(page, component_origin):
    """When enhancing the fresh copy throws (here the date localizer that
    enhanceTable calls), the copy is already in place and the swap's hold
    still comes off, so no blank gap stays below it until the next swap."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + FORM)
    page.evaluate(
        """() => {
            const dates = window.ParishDates;
            window.ParishDates = {
                ...dates,
                localize(root) {
                    if (root.id !== 'saved') return dates.localize(root);
                    window.enhanceFailed = true;
                    throw new Error('enhancement failed (test)');
                },
            };
        }"""
    )
    # The error must still surface (an unhandled rejection in the page):
    # swallowing it would let callers carry on as if the swap had worked.
    with page.expect_event("pageerror") as caught:
        _save(page)
    assert "enhancement failed (test)" in str(caught.value)
    assert page.evaluate("window.enhanceFailed") is True
    assert page.locator(REGION).evaluate(MIN_HEIGHT) == ""
