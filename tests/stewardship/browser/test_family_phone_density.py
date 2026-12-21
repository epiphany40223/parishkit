"""The Family form takes no more room on a phone than it needs (#3097).

A reserved line is as tall as the longest message it can show, the parish's
headings step by 1.25, a card's facts stand under their names where the two
do not fit side by side, an "i" has a 44 px target, and a page with several
errors says how many are left. With text twice the size too, nothing moves
when a message comes or goes and nothing runs off the page.
"""

import re

import pytest

from .test_components import axe_violations
from .test_family_field_errors import PLACES, assert_unmoved, field
from .test_family_ministry import ministry_form
from .test_family_ministry_card import card, open_form, option
from .test_family_pages import next_page, paged_form
from .test_family_remaining_pages import at_end
from .test_family_response import (
    expect,
    form_payload,
    household,
    member_field,
    prepare,
    review,
    show,
    unseen,
    visit_every_page,
)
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


# How each of a card's facts stands: whether its value is under its name, the
# value's share of the card's width, and how many lines the name's words take
# (not its box, which is as tall as the value beside it).
FACTS = """(card) => [...card.querySelectorAll("dt")].map((term) => {
  const name = term.getBoundingClientRect();
  const value = term.nextElementSibling.getBoundingClientRect();
  const words = document.createRange();
  words.selectNodeContents(term);
  return {under: value.top >= name.bottom - 1,
    share: value.width / card.getBoundingClientRect().width,
    lines: new Set([...words.getClientRects()].map((r) => Math.round(r.top))).size};
})"""


@pytest.mark.parametrize(
    ("width", "size", "under"),
    [
        (320, "100%", True),
        (360, "100%", False),
        (390, "100%", False),
        (1366, "100%", False),
        (320, "200%", True),
        (390, "200%", True),
        (1366, "200%", False),
    ],
)
def test_a_fact_stands_under_its_name_where_the_card_is_narrow(
    page, component_origin, width, size, under
):
    """The value always has at least half the card, and no name in a Member's
    two cards wraps at the usual text size. ``width`` is the page's, as on a
    phone, whose scrollbar takes no room: where one does, the window is wider."""
    errors = open_form(page, component_origin, ministry_form(), width=width)
    bar = page.evaluate("innerWidth - document.documentElement.clientWidth")
    page.set_viewport_size({"width": width + bar, "height": 844})
    assert page.evaluate("document.documentElement.clientWidth") == width
    larger_text(page, size)
    for key in ("3", "3-ministry"):
        found = card(page, key).evaluate(FACTS)
        assert found and {fact["under"] for fact in found} == {under}, found
        assert min(fact["share"] for fact in found) >= 0.5, found
        if size == "100%":
            assert {fact["lines"] for fact in found} == {1}, found
    assert errors == []


# Each word shown in the named rows: the row's whole text, the word, how many
# lines it takes, its own width on one line, and the width of the row.
WORDS = """(rows) => rows.filter((row) => row.checkVisibility()).flatMap((row) => {
  const style = getComputedStyle(row), found = [];
  const room = row.clientWidth - parseFloat(style.paddingLeft)
    - parseFloat(style.paddingRight);
  const texts = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) {
    const text = texts.currentNode, parent = text.parentElement;
    if (parent.closest(".visually-hidden") || !parent.checkVisibility()) continue;
    for (const match of text.data.matchAll(/\\S+/g)) {
      const range = document.createRange();
      range.setStart(text, match.index);
      range.setEnd(text, match.index + match[0].length);
      const tops = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
      found.push({row: row.textContent, word: match[0], lines: tops.size,
        parent, room});
    }
  }
  return found;
}).map(({parent, ...word}) => {
  const probe = document.createElement("span");
  Object.assign(probe.style, {position: "absolute", whiteSpace: "nowrap"});
  probe.textContent = word.word;
  parent.append(probe);
  const width = probe.getBoundingClientRect().width;
  probe.remove();
  return {...word, width};
})"""
# Each Review heading and its Edit button, in page order.
EDITS = """(rows) => rows.map((row) => {
  const [name, edit] = [...row.children].map((node) => node.getBoundingClientRect());
  return {under: edit.top >= name.bottom - 1, beside: edit.left >= name.right,
    height: edit.height, width: edit.width, end: edit.right,
    edge: row.getBoundingClientRect().right};
})"""


@pytest.mark.parametrize("width", [320, 390])
def test_a_review_heading_keeps_its_words_whole_with_large_text(
    page, component_origin, width
):
    """With text twice the size Edit goes under the heading, which has the
    card's width: a word of it, or of Show unchanged details, breaks only
    where it is wider than the card (#3097)."""
    errors = open_form(page, component_origin, paged_form(), width=width)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    assert review(page)
    larger_text(page, "200%")
    edits = page.locator(".review-header").evaluate_all(EDITS)
    assert len(edits) > 2
    for edit in edits:
        assert edit["under"], edits
        assert edit["height"] >= 44 and edit["width"] >= 44, edit
        # Still at the row's end, its words in line with the card's edge.
        assert edit["end"] >= edit["edge"], edit
    words = page.locator(".review-header, .review-details > summary").evaluate_all(
        WORDS
    )
    for word in words:
        assert word["lines"] == 1 or word["width"] > word["room"], word
    whole = {word["word"] for word in words if word["lines"] == 1}
    assert {"Family", "Alex", "Sample", "Edit", "Show", "details"} <= whole, words
    assert errors == []


def test_an_answer_keeps_its_words_whole_with_large_text(page, component_origin):
    """They go under its radio button on a 320 px phone, as "correct" and
    "Change" do not fit beside it."""
    errors = open_form(page, component_origin, ministry_form(), width=320)
    larger_text(page, "200%")
    words = page.locator(".card-option").evaluate_all(WORDS)
    assert {word["word"] for word in words} == {"All", "correct", "Change", "details"}
    assert {word["lines"] for word in words} == {1}, words
    assert errors == []


# Where everything on the page is drawn.
DRAWN = """() => [...document.querySelectorAll("main *")].map((node) => {
  const box = node.getBoundingClientRect();
  return [node.tagName, node.className.baseVal ?? node.className,
    ...[box.left, box.top + scrollY, box.width, box.height].map(
      (edge) => Math.round(edge * 10) / 10)];
})"""
# The same rows held on one line whatever the room, their words taking what is
# left beside a button, a chevron or a radio button.
ONE_LINE = """() => {
  const set = (selector, style) => document.querySelectorAll(selector).forEach(
    (node) => Object.assign(node.style, style));
  const name = "main :is(.more-names, .review-details) > summary";
  set(`${name}, .review-header, .card-option`, {flexWrap: "nowrap"});
  set(".review-header > h2", {flex: "1 1 0", overflowWrap: "anywhere"});
  set(`${name} > span`, {width: "auto", overflowWrap: "anywhere"});
}"""


@pytest.mark.parametrize("width", [320, 390, 768, 1366])
def test_no_row_wraps_at_the_usual_text_size(page, component_origin, width):
    """Everything is where it is with those rows held on one line. On a 320 px
    phone that includes a name of two lines beside its Edit."""
    form = paged_form()
    member_field(form, "first_name")["value"] = "Christopher Alexander"
    member_field(form, "last_name")["value"] = "Montgomery"
    errors = open_form(page, component_origin, form, width=width)
    option(page, "edit", "3").check()
    painted(page)
    drawn = page.evaluate(DRAWN)
    page.evaluate(ONE_LINE)
    painted(page)
    assert page.evaluate(DRAWN) == drawn
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    assert review(page)
    painted(page)
    edits = page.locator(".review-header").evaluate_all(EDITS)
    assert len(edits) > 2 and all(edit["beside"] for edit in edits), edits
    drawn = page.evaluate(DRAWN)
    page.evaluate(ONE_LINE)
    painted(page)
    assert page.evaluate(DRAWN) == drawn
    assert errors == []


# What a visitor can see that passes the window's right or left edge.
OUTSIDE = """() => { const edge = document.documentElement.clientWidth;
  return [...document.querySelectorAll("main *, header *")].filter((node) => {
    const box = node.getBoundingClientRect();
    return box.width > 1 && node.checkVisibility() && !node.closest(".visually-hidden")
      && getComputedStyle(node).visibility === "visible"
      && (box.right > edge + 0.75 || box.left < -0.75);
  }).map((node) => [node.tagName, node.id, node.className,
    node.textContent.slice(0, 40)]);
}"""
# The button row's buttons: name, box and height of the row.
ROW = """() => { const row = document.querySelector(".family-nav");
  return [...row.querySelectorAll("button")].filter((b) => b.checkVisibility())
    .map((button) => { const box = button.getBoundingClientRect();
      return {slot: button.dataset.navSlot, left: box.left, right: box.right,
        top: box.top, bottom: box.bottom, row: row.getBoundingClientRect().height,
        cut: button.scrollWidth > button.clientWidth}; }); }"""


def assert_row(page):
    """No button of the row is cut or touches another; returns them by slot."""
    buttons = page.evaluate(ROW)
    for at, one in enumerate(buttons):
        assert not one["cut"], buttons
        for other in buttons[at + 1 :]:
            assert (
                one["right"] < other["left"]
                or other["right"] < one["left"]
                or one["bottom"] < other["top"]
                or other["bottom"] < one["top"]
            ), buttons
    return {button["slot"]: button for button in buttons}


def test_the_row_takes_two_lines_before_its_buttons_touch(page, component_origin):
    """On a 320 px phone as the text grows: one line, then two, never with one
    button on another, and one line at the usual size (#3097)."""
    errors = open_form(page, component_origin, form_payload(), width=320)
    seen = {}
    for size in range(94, 126, 2):
        larger_text(page, f"{size}%")
        buttons = assert_row(page)
        assert set(buttons) == {"back", "action", "next"}
        seen[size] = len({round(button["top"]) for button in buttons.values()})
    assert seen[100] == 1 and seen[124] == 2, seen
    assert list(seen.values()) == sorted(seen.values()), seen
    assert errors == []


# Scroll so that a control's foot is ``below`` px under the button row's top.
PLACE = """(control, below) => scrollBy(0, control.getBoundingClientRect().bottom
  - document.querySelector(".family-nav").getBoundingClientRect().top - below)"""
# A control's top and foot, its error line's foot, and the button row's top.
FOOT = """(control) => {
  const box = (node) => node.getBoundingClientRect();
  return {top: box(control).top, foot: box(control).bottom,
    error: box(document.getElementById(control.id + "-inline-error")).bottom,
    row: box(document.querySelector(".family-nav")).top}; }"""


@pytest.mark.parametrize(
    ("width", "size"), [(320, "100%"), (320, "200%"), (390, "200%")]
)
def test_the_button_row_never_covers_a_focused_field_or_its_error(
    page, component_origin, width, size
):
    """Focus brings a field half under the row above it, with room for a line
    of its error; where Next stops, the whole error is above it too. The
    window scrolls by whole pixels, so a field's top edge may be a part of one
    past the window's."""
    errors = open_form(page, component_origin, form_payload(), width=width)
    option(page, "edit", "3").check()
    larger_text(page, size)
    right = {"first_name": "Alex", "last_name": "Sample", "email": "alex@example.org"}
    for name, value in zip(right, ("", "", "wrong"), strict=True):
        field(page, name).fill(value)
    line = 1.5 * page.evaluate(
        "parseFloat(getComputedStyle(document.documentElement).fontSize)"
    )
    for name, value in right.items():
        control = field(page, name)
        control.blur()
        painted(page)
        half = control.evaluate("(e) => e.getBoundingClientRect().height / 2")
        control.evaluate(PLACE, half)
        painted(page)
        found = control.evaluate(FOOT)
        assert found["top"] < found["row"] < found["foot"], (name, found)
        control.focus()
        painted(page)
        found = control.evaluate(FOOT)
        assert found["top"] > -1 and found["foot"] + line <= found["row"], (name, found)
        # In view, with its error under the row: focus alone scrolls nothing.
        control.evaluate(PLACE, -4)
        painted(page)
        button = page.get_by_role("button", name="Next", exact=True).bounding_box()
        page.mouse.click(
            button["x"] + button["width"] / 2, button["y"] + button["height"] / 2
        )
        expect(control).to_be_focused()
        expect(page.locator(f"#member-3-{name}-inline-error")).to_be_visible()
        painted(page)
        found = control.evaluate(FOOT)
        assert found["top"] > -1 and found["error"] <= found["row"], (name, found)
        control.fill(value)
    assert errors == []


@pytest.mark.parametrize("width", [320, 390, 700, 1366])
def test_nothing_runs_off_the_page_with_text_twice_the_size(
    page, component_origin, axe_source, width
):
    """Every page with its details open, then Review and its Cancel and sign
    out. Next keeps its place from step to step, in a row that keeps its
    height."""
    form = paged_form()
    member_field(form, "nickname").update(value="Al", available=True, added=True)
    errors = open_form(page, component_origin, form, width=width)
    show(page, page.get_by_label("Annual pledge in dollars")).fill("0")
    visit_every_page(page)
    larger_text(page, "200%")
    places = set()
    for link in page.locator("[data-step-link]").all():
        link.dispatch_event("click")
        painted(page)
        details = page.locator("[data-page]:not([hidden]) [id$='-card-edit']")
        for answer in details.all():
            answer.check()
        assert page.evaluate(OUTSIDE) == []
        row = assert_row(page)
        shown = row["next"]
        places.add(tuple(round(shown[edge]) for edge in ("right", "top", "row")))
    assert len(places) == 1, places
    assert review(page)
    cancel = page.locator("#family-cancel button")
    expect(cancel).to_be_visible()
    assert page.evaluate(OUTSIDE) == []
    assert not cancel.evaluate("e => e.scrollWidth > e.clientWidth")
    assert_row(page)
    at_end(page)
    assert axe_violations(page, axe_source) == []
    assert errors == []


# Each "i" shown: the size it is drawn and its target's, what is at the
# target's four corners, and every other target it overlaps.
TARGETS = """() => {
  const seen = (node) => node.getClientRects().length
    && getComputedStyle(node).visibility === "visible";
  const others = [...document.querySelector("[data-page]:not([hidden])")
    .querySelectorAll("a, button, input, select, textarea, summary, label")];
  return [...document.querySelectorAll("[data-page]:not([hidden]) .tip-toggle")]
    .filter(seen).map((button) => {
      button.scrollIntoView({block: "center"});
      const drawn = button.getBoundingClientRect();
      const border = parseFloat(getComputedStyle(button).borderTopWidth);
      const style = getComputedStyle(button, "::before");
      const [x, y, width, height] = ["left", "top", "width", "height"].map(
        (name) => parseFloat(style[name]));
      const left = drawn.left + border + x, top = drawn.top + border + y;
      const right = left + width, bottom = top + height;
      const corners = [[left + 2, top + 2], [right - 2, top + 2],
        [left + 2, bottom - 2], [right - 2, bottom - 2]];
      return {drawn: [drawn.width, drawn.height], size: [width, height],
        corner: corners[0],
        own: corners.every(([a, b]) => document.elementFromPoint(a, b) === button),
        meets: others.filter((node) => node !== button && seen(node)).filter((node) => {
          const box = node.getBoundingClientRect();
          return box.left < right - 0.5 && box.right > left + 0.5
            && box.top < bottom - 0.5 && box.bottom > top + 0.5;
        }).map((node) => node.id || node.textContent)};
    });
}"""


def assert_targets(page, count):
    """``count`` toggletips show, each with a 44 px target of its own."""
    found = page.evaluate(TARGETS)
    assert len(found) == count, found
    for tip in found:
        assert tip["drawn"] == pytest.approx([24, 24], abs=0.1), tip
        assert tip["size"] == pytest.approx([44, 44], abs=0.1), tip
        assert tip["own"] and tip["meets"] == [], tip
    return found


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_an_i_has_a_44_px_target_of_its_own(page, component_origin, width):
    """On each page that has one; a press at the target's corner opens it."""
    errors = open_form(page, component_origin, form_payload(), width=width)
    option(page, "edit", "3").check()
    found = assert_targets(page, 3)
    page.mouse.click(*found[-1]["corner"])
    last = page.locator("#member-3-details .tip-toggle").last
    expect(last).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Escape")
    # Under a household answer's button, waiting to be confirmed.
    household(page, "deceased_status")
    assert_targets(page, 1)
    household(page, "moved_household", confirm=False)
    expect(page.locator("#member-3-confirmed-confirm")).to_be_visible()
    assert_targets(page, 1)
    show(page, page.locator("#family-email_opt_out"))
    assert_targets(page, 1)
    assert errors == []


def test_a_screen_reader_hears_how_many_answers_are_left(page, component_origin):
    """Next stops on the first error; the note, unseen, counts the others. It
    goes with the next edit, here or in another field, so it is never stale."""
    errors = open_form(page, component_origin, form_payload())
    option(page, "edit", "3").check()
    right = {"first_name": "Alex", "last_name": "Sample", "email": "alex@example.org"}
    for name, value in zip(right, ("", "", "wrong"), strict=True):
        field(page, name).fill(value)
    note = page.locator("[data-nav-error]")
    counts = ["2 more answers on this page need checking."]
    counts += ["1 more answer on this page needs checking."]
    for (name, value), words in zip(list(right.items())[:2], counts, strict=True):
        next_page(page)
        control = field(page, name)
        expect(control).to_be_focused()
        expect(note).to_have_text(words)
        assert unseen(note)
        # The field's own error is read first, and only once.
        label = {"first_name": "first name", "last_name": "last name"}[name]
        expect(control).to_have_accessible_description(
            re.compile(f"^Enter a {label}\\.(?!.*{label}).*{re.escape(words)}$", re.I)
        )
        control.fill(value)
        expect(note).to_have_text("")
        expect(control).not_to_have_accessible_description(re.compile("more answer"))
    next_page(page)
    expect(field(page, "email")).to_be_focused()
    expect(note).to_have_text("")
    # Another field fixed first: the count on the focused one goes as well.
    field(page, "last_name").fill("")
    field(page, "first_name").fill("")
    next_page(page)
    expect(note).to_have_text(counts[0])
    field(page, "last_name").fill("Sample")
    expect(note).to_have_text("")
    expect(field(page, "first_name")).not_to_have_accessible_description(
        re.compile("more answer")
    )
    assert errors == []
