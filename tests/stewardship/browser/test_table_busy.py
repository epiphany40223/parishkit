"""A long table says at once that it is working (#4464; ui-conventions,
"Working spinner").

Each choice's answer is held back, so what shows meanwhile can be looked at:
the spinner beside the table's controls, in room that is always kept, and
"Working…" said once however often the reader presses.
"""

import json

import pytest

from .census_components import PATH
from .test_table_sorting import MARK, MARKED, sort_heading
from .waits import eventually, has_count, hidden, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SPINNER = "#table .table-nav-controls > .spinner"
IDLE = "() => !document.querySelector('[aria-busy=true]')"
# Everything the page's own status region says, in order.
LISTEN = """() => {
  window.__said = [];
  const lines = [...document.querySelectorAll('.visually-hidden[role=status]')];
  lines.forEach((line) => new MutationObserver(() => {
    if (line.textContent) window.__said.push(line.textContent);
  }).observe(line, {childList: true, characterData: true, subtree: true}));
}"""
SAID = "() => window.__said.filter((text) => text.includes('Working…')).length"
# Where the navigators' parts and the headings are.
PLACES = """() => [...document.querySelectorAll(
    '#table .table-nav, #table .table-nav *, #table thead th, #table-filters *')]
  .map((node) => JSON.stringify(node.getBoundingClientRect()))"""
# Longer than the wait before "Working…" is said.
LATER = "() => new Promise((done) => setTimeout(done, 700))"


def size(page):
    """Another number of rows, in the navigator above the table."""
    page.locator("select[data-page-size]").first.select_option("100")


def go(page):
    """A page number, then Go, in the navigator below the table."""
    page.locator("[data-page-number]").last.fill("2")
    page.get_by_role("button", name="Go", exact=True).last.click()


CHOICES = {
    "rows per page": (size, 0),
    "Next": (lambda page: page.locator("[data-table-next]").first.click(), 0),
    "Go": (go, 1),
    "Apply filters": (
        lambda page: page.get_by_role("button", name="Apply filters").click(),
        0,
    ),
    "Enter in the search": (
        lambda page: page.locator("#table-filters input[name=search]").press("Enter"),
        0,
    ),
    "a heading": (
        lambda page: sort_heading(page, "who").locator("button").first.click(),
        0,
    ),
}


def opened(page, origin, address=PATH):
    """The list, and the requests it sends from now on, each held back."""
    page.set_viewport_size({"width": 1366, "height": 768})
    page.goto(origin + address)
    page.evaluate(LISTEN)
    page.evaluate(MARK)
    held = []

    def hold(route):
        """Keep a POST waiting; anything else goes on."""
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    page.route(f"**{PATH}", hold)
    return held


def answer(route, origin, shown=PATH):
    """Let a held request have its page."""
    route.fulfill(response=route.fetch(url=origin + shown, method="GET"))


@pytest.mark.parametrize("choice", CHOICES)
def test_every_choice_shows_the_spinner_and_moves_nothing(
    page, component_origin, choice
):
    """At once, beside the controls used (the upper ones for the filters and
    a heading), until the answer is in."""
    act, which = CHOICES[choice]
    held = opened(page, component_origin)
    spinners = page.locator(SPINNER)
    has_count(spinners, 2)
    hidden(spinners.nth(0))
    if choice == "Go":
        page.locator("[data-page-number]").last.fill("2")
    before = page.evaluate(PLACES)
    top = page.evaluate("scrollY")
    act(page)
    recorded(page, held, 1)
    visible(spinners.nth(which))
    hidden(spinners.nth(1 - which))
    if page.evaluate("scrollY") == top:
        assert page.evaluate(PLACES) == before
    eventually(page, SAID, 1)
    answer(held[0], component_origin)
    eventually(page, IDLE)
    hidden(page.locator(SPINNER).nth(which))
    assert page.evaluate(MARKED) == "kept"
    page.evaluate(LATER)
    assert page.evaluate(SAID) == 1


def test_pressing_again_does_no_harm_and_is_said_once(page, component_origin):
    """The same button again sends nothing more; another choice takes the
    first one's place; "Working…" is said once for the whole wait."""
    held = opened(page, component_origin)
    following = page.locator("[data-table-next]").first
    following.click()
    recorded(page, held, 1)
    eventually(page, SAID, 1)
    # Its button may say that it is unavailable meanwhile: press it anyway.
    following.click(force=True)
    page.evaluate(LATER)
    recorded(page, held, 1)
    size(page)
    recorded(page, held, 2)
    visible(page.locator(SPINNER).first)
    page.evaluate(LATER)
    assert page.evaluate(SAID) == 1
    answer(held[1], component_origin)
    eventually(page, IDLE)
    hidden(page.locator(SPINNER).first)
    assert page.evaluate(MARKED) == "kept"
    # The next wait is a new one.
    size_back = page.locator("select[data-page-size]").first
    size_back.select_option("50")
    recorded(page, held, 3)
    eventually(page, SAID, 2)
    answer(held[2], component_origin)
    eventually(page, IDLE)


def test_a_refused_choice_ends_the_spinner(page, component_origin):
    """The reason shows in place, the spinner goes, "Working…" is not said
    afterwards, and the same choice can be made again."""
    held = opened(page, component_origin)
    following = page.locator("[data-table-next]").first
    following.click()
    recorded(page, held, 1)
    visible(page.locator(SPINNER).first)
    refusal = {
        "errors": [],
        "refusal": {"message": "Not now.", "fix": "Try again.", "link": None},
    }
    held[0].fulfill(
        status=409, content_type="application/json", body=json.dumps(refusal)
    )
    eventually(page, IDLE)
    visible(page.get_by_text("Not now.").first)
    hidden(page.locator(SPINNER).first)
    has_count(page.locator("[data-busy-working]"), 0)
    said = page.evaluate(SAID)
    page.evaluate(LATER)
    assert page.evaluate(SAID) == said
    page.locator("[data-table-next]").first.click()
    recorded(page, held, 2)
    visible(page.locator(SPINNER).first)
    answer(held[1], component_origin)
    eventually(page, IDLE)


def test_a_table_that_fits_shows_it_beside_the_count(page, component_origin):
    """With no controls, the filters' spinner follows the count."""
    held = opened(page, component_origin, "/census-changes-none")
    spinner = page.locator("#table .table-nav > .spinner")
    has_count(spinner, 1)
    hidden(spinner)
    page.get_by_role("button", name="Apply filters").click()
    recorded(page, held, 1)
    visible(spinner)
    answer(held[0], component_origin, "/census-changes-none")
    eventually(page, IDLE)
    hidden(page.locator("#table .table-nav > .spinner"))
