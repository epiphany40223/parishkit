"""The Family form with a "cannot" box off, or "cannot attend" elsewhere (#1063).

What the server sends is tested without a browser (``../test_family_boxes.py``) and
in real Submits (``../database/test_family_design_postgresql.py``).
"""

import re

import pytest

from .test_family_own_pages import ORDER, own_form
from .test_family_page_order import opened
from .test_family_response import expect, review, show
from .test_family_service import ATTEND, GIVE, SERVE

one_engine = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
every_engine = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
BOX = "#cannot-attend"
SECTIONS = [
    "Family information",
    "Alex Sample",
    "Financial stewardship",
    "Additional information",
]
# The slot of the page that holds the box, the page's key, the part of its own that
# stands before the box, and how many of Review's sections do.
PAGES = [
    ("own_1", "own_1", None, 0),
    ("census", "household", "#household-section", 1),
    ("own_10", "own_10", None, 2),
    ("financial", "financial", "#financial-section", 3),
    ("closing", "closing", None, 3),
    ("additional", "additional", "#additional-information", 4),
]


def boxes_form(**design):
    """Every page on, three own ones, and the server's part of the three boxes."""
    form = own_form() | {"cannot_attend": False} | design
    form["service"] = {
        "talent_options": [],
        "members": {"3": {"cannot_serve": False}},
        "proposed_members": {},
    }
    return form


def recorder(sent):
    """Keep the answers of a Submit and accept it."""

    def submit(route):
        """One Submit."""
        sent.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    return submit


def follows(page, first, second):
    """Whether the element ``second`` stands after ``first`` in the page."""
    return page.locator(first).evaluate(
        "(a, other) => Boolean(a.compareDocumentPosition("
        "document.querySelector(other)) & Node.DOCUMENT_POSITION_FOLLOWING)",
        second,
    )


@one_engine
@pytest.mark.parametrize(("slot", "key", "before", "place"), PAGES)
def test_the_box_stands_on_its_page_and_so_does_its_line_in_review(
    page, component_origin, slot, key, before, place
):
    """Once, after the page's own part; Edit goes there, and its Yes is sent."""
    # The places in PAGES count on the own pages' order.
    own = [name for name, *_ in PAGES if name.startswith("own")]
    assert [name for name in ORDER if name in own] == own
    page.set_viewport_size({"width": 390, "height": 844})
    sent = []
    errors = opened(
        page, component_origin, boxes_form(attend_page=slot), recorder(sent)
    )
    expect(page.locator(BOX)).to_have_count(1)
    expect(page.locator(f'[data-page="{key}"] {BOX}')).to_have_count(1)
    if before:
        assert follows(page, before, BOX)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    show(page, page.get_by_label(ATTEND)).check()
    assert review(page)
    titles = [*SECTIONS[:place], "Attending Mass", *SECTIONS[place:]]
    expect(page.locator(".review-panel h2")).to_have_text(titles)
    page.get_by_role("button", name="Edit Attending Mass", exact=True).click()
    expect(page.locator(BOX)).to_be_focused()
    page.locator("[data-step-review]").click()
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sent[0]["cannot_attend"] is True
    assert not errors


@every_engine
def test_a_text_puts_the_box_among_its_words(page, component_origin):
    """Between its two pieces, on another page than Welcome, by the keyboard too."""
    page.set_viewport_size({"width": 320, "height": 844})
    form = boxes_form(attend_page="own_1")
    form["content"]["own_1"] = ["<p>Above</p>", "mass", "<p>Below</p>"]
    # Welcome's text still names the part in a tab that has an older form's text.
    form["content"]["welcome"] = ["<p>Hello</p>", "mass", ""]
    errors = opened(page, component_origin, form)
    own = page.locator('[data-page="own_1"]')
    expect(own.locator(".content-block")).to_have_text(["Above", "Below"])
    parts = own.locator(f".content-block, {BOX}")
    assert parts.evaluate_all("all => all.map((one) => one.id)") == [
        "",
        "cannot-attend",
        "",
    ]
    show(page, page.get_by_label(ATTEND)).focus()
    page.keyboard.press("Space")
    expect(page.locator(BOX)).to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors


@every_engine
def test_boxes_that_are_off_are_nowhere_and_sent_as_no(page, component_origin):
    """Welcome keeps its words, and the pledge and the Ministries are asked for."""
    page.set_viewport_size({"width": 390, "height": 844})
    form = boxes_form(boxes_off=["cannot_attend", "cannot_give", "cannot_serve"])
    form["content"]["welcome"] = ["<p>Hello</p>", "mass", "<p>Welcome</p>"]
    sent = []
    errors = opened(page, component_origin, form, recorder(sent))
    welcome = page.locator('[data-page="intro"]')
    expect(welcome.locator(".content-block")).to_have_text(["Hello", "Welcome"])
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    assert review(page)
    expect(page.locator(".limitation")).to_have_count(0)
    for words in (ATTEND, GIVE, SERVE):
        expect(page.get_by_label(words)).to_have_count(0)
    expect(page.locator(".review-panel h2")).to_have_text(SECTIONS)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sent[0]["cannot_attend"] is False
    assert sent[0]["financial"]["cannot_give"] is False
    assert sent[0]["financial"]["annual_pledge"] == "0"
    assert sent[0]["service"]["members"]["3"] == {"cannot_serve": False}
    assert not errors


@one_engine
@pytest.mark.parametrize(
    ("off", "gone"),
    [("cannot_attend", ATTEND), ("cannot_give", GIVE), ("cannot_serve", SERVE)],
)
def test_one_box_off_leaves_the_other_two(page, component_origin, off, gone):
    """Each switch is its own."""
    errors = opened(page, component_origin, boxes_form(boxes_off=[off]))
    expect(page.locator("[data-page] .limitation")).to_have_count(2)
    for words in (ATTEND, GIVE, SERVE):
        expect(page.get_by_label(words)).to_have_count(0 if words == gone else 1)
    assert not errors


HEADED = "<h2>Protect the earth</h2><p>Walk.</p>"
TITLES = {"welcome": ("intro", "Welcome"), "closing": ("closing", "Closing")}


@one_engine
@pytest.mark.parametrize("slot", TITLES)
@pytest.mark.parametrize("empty_line", [False, True])
@pytest.mark.parametrize("drawn", [True, False])
def test_a_page_has_one_title_with_the_box_first_in_its_text(
    page, component_origin, slot, empty_line, drawn
):
    """The page's own above the box, else the heading that the text opens with. The
    page's own takes focus either way."""
    design = {"attend_page": slot} if slot != "welcome" else {}
    if not drawn:
        design = {"boxes_off": ["cannot_attend"]}
    form = boxes_form(**design)
    form["content"][slot] = ["<p><br></p>" if empty_line else "", "mass", HEADED]
    errors = opened(page, component_origin, form)
    key, title = TITLES[slot]
    # The way to Closing leads over the pledge.
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    show(page, page.locator(f'[data-page="{key}"] .content-block').last)
    heading = page.locator(f'[data-page="{key}"] h1')
    expect(heading).to_have_text(title)
    expect(page.get_by_role("heading", name="Protect the earth")).to_be_visible()
    hidden = re.compile(r"\bvisually-hidden\b")
    if drawn:
        expect(heading).not_to_have_class(hidden)
        assert follows(page, BOX, f'[data-page="{key}"] .content-block h2')
    else:
        expect(heading).to_have_class(hidden)
    assert not errors
