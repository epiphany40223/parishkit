"""A parish's own pages in the Family form, and form parts within a text (#1063).

What the server sends is tested without a browser (``../test_own_pages.py``) and
through the installer (``../database/test_own_pages_postgresql.py``).
"""

import pytest

from .test_family_page_order import opened
from .test_family_pages import next_page, paged_form, step_text, step_titles
from .test_family_response import advance, expect, locked, show

# own_1 before own_10, so a page found by the start of a name would move.
ORDER = [
    "own_1",
    "people",
    "own_10",
    "financial",
    "closing",
    "additional",
    "own_2",
]
TITLES = {"own_1": "Our building", "own_2": "Volunteers", "own_10": "A new year"}
one_engine = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
every_engine = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def own_form():
    """Every page on, with three own pages in ``ORDER``."""
    form = paged_form()
    form["page_order"] = ORDER
    form["own_pages"] = [{"key": key, "title": TITLES[key]} for key in TITLES]
    form["content"] |= {
        "closing": "<p>Thank you for reading.</p>",
        **{key: f"<h1>Heading</h1><p>Text of {key}.</p>" for key in TITLES},
    }
    return form


@every_engine
def test_own_pages_are_walked_in_their_places_on_a_phone(page, component_origin):
    """Steps, Back, Next, focus and presence; Review waits until each was seen."""
    page.set_viewport_size({"width": 390, "height": 844})
    beats = []
    page.on(
        "request",
        lambda request: (
            beats.append(request.post_data or "")
            if request.url.endswith("/family/presence")
            else None
        ),
    )
    errors = opened(page, component_origin, own_form())
    titles = [
        "Welcome",
        "Our building",
        "Family information",
        "Alex Sample",
        "A new year",
        "Financial stewardship",
        "Closing",
        "Additional information",
        "Volunteers",
    ]
    assert step_titles(page) == titles
    review = page.locator("[data-step-review]")
    for number, title in enumerate(titles, 1):
        assert step_text(page) == f"Step {number} of {len(titles) + 1}: {title}"
        expect(page.locator(":focus")).to_have_text(title)
        # Open once every page was seen: here on the last one, an own page.
        assert locked(review) is (number < len(titles))
        if title == "Financial stewardship":
            page.get_by_label("Annual pledge in dollars").fill("0")
        if title == "A new year":
            shown = page.locator('[data-page="own_10"]')
            expect(shown.locator(".content-block p")).to_have_text("Text of own_10.")
            # The page's title is its one first-level heading.
            expect(shown.locator("h1")).to_have_count(1)
            page.clock.run_for(31_000)
        next_page(page)
    expect(page.get_by_role("heading", name="Review and submit")).to_be_focused()
    # An own page has no answers, so Review has no section for it.
    for title in TITLES.values():
        expect(page.locator(".review-panel h2", has_text=title)).to_have_count(0)
    page.get_by_role("button", name="Back to edit", exact=True).click()
    expect(page.locator(":focus")).to_have_text("Volunteers")
    assert any("own" in beat for beat in beats)
    assert not any("own_" in beat for beat in beats)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


# Each page that draws something within its text: the text's slot, the part, its
# page's key and an element of the part.
PLACED = [
    ("welcome", "mass", "intro", "#cannot-attend"),
    ("census", "system", "household", "#household-section"),
    ("financial", "system", "financial", "#financial-section"),
    ("additional", "system", "additional", "#additional-information"),
]


@one_engine
@pytest.mark.parametrize("placed", [True, False])
def test_a_part_stands_where_the_text_puts_it_or_after_it(
    page, component_origin, placed
):
    """Between its two pieces, or, for a text that names none, after the text."""
    form = own_form()
    for slot, part, _, _ in PLACED:
        above, below = f"<p>Above {slot}</p>", f"<p>Below {slot}</p>"
        form["content"][slot] = [above, part, below] if placed else above + below
    errors = opened(page, component_origin, form)
    for slot, _, key, element in PLACED:
        order = page.locator(f'[data-page="{key}"]').evaluate(
            """(root, [element, slot]) => {
              const text = (word) => [...root.querySelectorAll("p")]
                .find((p) => p.textContent === `${word} ${slot}`);
              const part = root.querySelector(element);
              const after = (a, b) => Boolean(
                a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
              return [after(text("Above"), part), after(part, text("Below"))];
            }""",
            [element, slot],
        )
        assert order == [True, placed], slot
        expect(page.locator(element)).to_have_count(1)
    # A placed part works as it did: its answer is kept and Next checks it.
    show(page, page.get_by_label("Annual pledge in dollars"))
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator('[data-page="financial"]')).to_be_visible()
    page.get_by_label("Annual pledge in dollars").fill("0")
    advance(page)
    expect(page.locator('[data-page="closing"]')).to_be_visible()
    assert not errors


@one_engine
def test_a_part_this_script_does_not_know_is_passed_over(page, component_origin):
    """A form open during an upgrade still draws whole."""
    form = own_form()
    form["content"]["financial"] = ["<p>Above</p>", "later", "<p>Below</p>"]
    errors = opened(page, component_origin, form)
    financial = page.locator('[data-page="financial"]')
    expect(financial.locator(".content-block")).to_have_text(["Above", "Below"])
    expect(financial.locator("#financial-section")).to_have_count(1)
    assert not errors
