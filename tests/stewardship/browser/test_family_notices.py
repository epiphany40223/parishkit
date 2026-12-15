"""The Family form's standing notices, heard once (#3115).

The Testing banner and Open form's notice (#3096) sit above the form, and
focus starts at each page's heading, below them. Both are in one region
named "About this form", and the first heading focused after the page loads
is described by their words, so a screen reader hears them once; later
pages, and a return to the first, do not repeat them. No live region. The
real family.html and family-v1.js, with the form's boundary answered by
routes (the parishioner-portal spec, "Testing mode"; UI-A-001).
"""

import re

import pytest

from .test_family_assisted import MARK
from .test_family_pages import next_page, paged_form
from .test_family_response import expect, prepare
from .test_family_status_screens import failing

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

TESTING = "Testing mode: this is a disposable rehearsal, not a live Family response."
SUBMITTED = re.compile("You last submitted your renewal")


def welcome(page):
    """The Welcome page's heading."""
    return page.locator('[data-page="intro"] h1')


def heard(heading, words):
    """``heading`` has focus, and its description starts with ``words``: the
    notices' own words, top first, not the region's name."""
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(re.compile("^" + re.escape(words)))


def not_heard(heading):
    """``heading`` is not described by any notice."""
    expect(heading).not_to_have_accessible_description(
        re.compile(r"Testing mode|Open form")
    )


@pytest.mark.parametrize(
    ("testing", "assisted"),
    [(True, True), (True, False), (False, True), (False, False)],
)
def test_the_notices_are_in_one_region_and_heard_once(
    page, component_origin, testing, assisted
):
    """Each notice in the "About this form" region; Welcome, focused on load,
    described by them (and still by its own "last submitted" notice), and no
    heading after it, nor Welcome again, described by them."""
    form = paged_form()
    form["testing"] = testing
    form["last_submitted_at"] = "2026-09-28T11:15:00+00:00"
    form["last_submitted_display"] = "September 28, 2026 at 7:15 AM EDT"
    prepare(page, component_origin, testing=testing, assisted=assisted, form=form)
    region = page.get_by_role("region", name="About this form")
    heading = welcome(page)
    expect(heading).to_be_focused()
    if not (testing or assisted):
        # A Family's own live form: no region, and Welcome described only by
        # its own notice.
        expect(region).to_have_count(0)
        expect(heading).to_have_attribute("aria-describedby", "family-last-submitted")
        return
    expect(region).to_have_count(1)
    words = []
    if testing:
        expect(region.locator(".family-testing")).to_have_text(TESTING)
        words.append(TESTING)
    if assisted:
        expect(region.locator("[data-assisted]")).to_have_text(MARK)
        words.append(MARK)
    # The region holds the notices and nothing else.
    expect(region.locator(":scope > *")).to_have_count(len(words))
    heard(heading, " ".join(words))
    expect(heading).to_have_accessible_description(SUBMITTED)
    # The next page's heading takes focus without them; Welcome keeps only
    # its own description.
    next_page(page)
    second = page.locator("[data-page]:not([hidden]) h1")
    expect(second).to_be_focused()
    not_heard(second)
    expect(heading).to_have_attribute("aria-describedby", "family-last-submitted")
    # Back on Welcome they are not said again.
    page.get_by_role("button", name="Back", exact=True).click()
    expect(heading).to_be_focused()
    not_heard(heading)
    expect(heading).to_have_accessible_description(SUBMITTED)


def test_the_first_heading_is_the_one_described(page, component_origin):
    """When the form didn't load, its screen's title is the first heading,
    so it is described; once Try again loads the form, Welcome is not."""
    loads = []

    def load(route):
        """Fail the automatic load; answer Try again with the form."""
        loads.append(route)
        if len(loads) == 1:
            failing(route)
        else:
            route.fulfill(json={"form": paged_form() | {"testing": True}})

    prepare(page, component_origin, testing=True, assisted=True, load=load)
    title = page.locator("#family-title")
    expect(title).to_have_text("The form didn't load")
    heard(title, TESTING + " " + MARK)
    page.get_by_role("button", name="Try again").click()
    expect(welcome(page)).to_be_focused()
    not_heard(welcome(page))
    expect(title).to_be_hidden()
    expect(title).not_to_have_attribute("aria-describedby", re.compile("."))
