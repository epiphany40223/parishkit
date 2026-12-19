"""The Family form takes no more room on a phone than it needs (#3097).

A reserved line is as tall as the longest message it can show, the parish's
headings step by 1.25, a card's facts stand under their names where the two
do not fit side by side, an "i" has a 44 px target, and a page with several
errors says how many are left. With text twice the size too, nothing moves
when a message comes or goes and nothing runs off the page.
"""

import pytest

from .test_family_field_errors import PLACES, assert_unmoved, field
from .test_family_ministry_card import open_form, option
from .test_family_pages import next_page
from .test_family_response import expect, form_payload, member_field, prepare
from .waits import painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each reserved line shown on the page: its height, the height its longest
# wording needs (the lines its words take, times their line height; an error
# line keeps 1.5rem at least), how many lines that is, its wordings' text
# sizes, and the space before the next field's label, if one follows.
ROOM = """(selector) => [...document.querySelectorAll(
  "[data-page]:not([hidden]) " + selector)]
  .filter((line) => line.getClientRects().length).map((line) => {
    const copies = [...line.querySelectorAll(
      ".field-error-size, .card-status-size")].map((copy) => {
        const words = document.createRange();
        words.selectNodeContents(copy.querySelector("span") || copy);
        const rows = new Set([...words.getClientRects()].map((r) => Math.round(r.top)));
        const style = getComputedStyle(copy);
        return [rows.size, rows.size * parseFloat(style.lineHeight),
          parseFloat(style.fontSize)];
      });
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const least = line.matches(".family-error-line") ? 1.5 * rem : 0;
    const next = line.nextElementSibling, box = line.getBoundingClientRect();
    return {height: box.height, needs: Math.max(least, ...copies.map((c) => c[1])),
      rows: Math.max(...copies.map((c) => c[0])),
      sizes: [...new Set(copies.map((c) => c[2]))],
      gap: next?.matches(".label, .tip-line") ?
        (next.getBoundingClientRect().top - box.bottom) / rem : null};
  })"""


def larger_text(page, size):
    """Set the root's text size: ``rem`` and ``em`` follow it, container
    queries included. A browser's own setting also changes a media query's
    ``rem``, which this does not."""
    page.evaluate("(s) => { document.documentElement.style.fontSize = s; }", size)
    painted(page)


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_each_reserved_line_is_as_tall_as_its_longest_wording(
    page, component_origin, width
):
    """No taller and no shorter, with a small space before the next label."""
    errors = open_form(page, component_origin, form_payload(), width=width)
    option(page, "edit", "3").check()
    page.locator("#member-3-more-names > summary").click()
    lines = page.evaluate(ROOM, ".family-error-line")
    assert len(lines) > 10
    for line in lines:
        assert line["height"] == pytest.approx(line["needs"], abs=0.75), line
        assert line["gap"] in (None, pytest.approx(0.5, abs=0.05)), line
    rows = {line["rows"] for line in lines}
    # One line for most fields; a phone's longest messages take more.
    assert 1 in rows and (width > 400 or max(rows) > 1), rows
    (status,) = page.evaluate(ROOM, ".card-status-line")
    assert status["height"] == pytest.approx(status["needs"], abs=0.75), status
    # Its wordings are as small as the message that shares their room (15 px),
    # so no wording keeps more lines than its words need at that size.
    assert status["sizes"] == [15], status
    assert errors == []


@pytest.mark.parametrize("width", [320, 1366])
def test_messages_move_nothing_with_text_twice_the_size(page, component_origin, width):
    """Three errors come and go on a Member's page; every control stays."""
    form = form_payload()
    member_field(form, "home_phone")["value"] = ""
    errors = open_form(page, component_origin, form, width=width)
    option(page, "edit", "3").check()
    larger_text(page, "200%")
    before = page.evaluate(PLACES)
    wrong = {"first_name": "", "email": "wrong", "home_phone": "12"}
    for name, value in wrong.items():
        field(page, name).fill(value)
    next_page(page)
    for name in wrong:
        expect(page.locator(f"#member-3-{name}-inline-error")).to_be_visible()
    assert_unmoved(page, before)
    for name, value in zip(wrong, ("Alex", "alex@example.org", ""), strict=True):
        field(page, name).fill(value)
        field(page, name).blur()
        expect(page.locator(f"#member-3-{name}-inline-error")).to_be_hidden()
    assert_unmoved(page, before)
    assert errors == []


def test_parish_headings_step_by_a_quarter(page, component_origin):
    """Text, the parish's h2 and the page's h1 are 1.25 apart; what is under
    an h2 is the text's size, its fourth level told by its colour too."""
    form = form_payload()
    form["content"]["welcome"] = (
        "<p>Hello.</p><h2>Our year</h2><h3>Worship</h3><h4>At home</h4><h5>More</h5>"
    )
    prepare(page, component_origin, form=form)
    intro = page.locator('[data-page="intro"]')
    expect(intro.get_by_role("heading", name="Our year")).to_be_visible()
    look = """(e) => { const style = getComputedStyle(e);
      return [parseFloat(style.fontSize), style.color]; }"""
    (title, _), (text, ink), (second, _), (third, _), (fourth, quiet), (fifth, _) = [
        intro.locator(tag).first.evaluate(look)
        for tag in ("h1", ".content-block p", "h2", "h3", "h4", "h5")
    ]
    assert second / text == pytest.approx(1.25, abs=0.01)
    assert title / second == pytest.approx(1.25, abs=0.05)
    assert third == fourth == fifth == text
    assert quiet != ink
