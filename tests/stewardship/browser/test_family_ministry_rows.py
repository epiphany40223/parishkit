"""Each current Ministry's Continue / Stop row (#3040).

A row is the Ministry's name and the summary cards' own two-answer control.
In a narrow row (a phone) the control always sits under the name, so that a
Member's rows look alike; in a wide one the two share a line when both fit at
their natural size. The control is never squashed: each answer keeps
one line of words and a full-size target. Choosing Stop changes only colours,
in place (UI-R-010, UI-R-011), and sends what it always sent. What the
panel's other parts do is in test_family_ministry_card.py (#2998).
"""

import pytest

from .test_family_ministry import SERVE, ministry_form
from .test_family_ministry_card import (
    card,
    choices,
    clean,
    every_size,
    open_form,
    option,
    recorder,
)
from .test_family_response import expect, review

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

SHORT = "Choir"
MIDDLE = "Adoration chapel volunteers"
LONG = (
    "Extraordinary Ministers of Holy Communion for the sick and "
    "homebound, weekdays and weekends"
)
NAMES = [SHORT, MIDDLE, LONG]
# A row with the control beside the name, and one with it under a one-line
# name; before #3040 a row was about 155 px on a phone.
SHARED, STACKED = 76, 108

# Each row as drawn, and the widths its name and its control would take with
# all the room they want, found by letting them have it for a moment.
ROWS = """() => [...document.querySelectorAll(".ministry-row")].map((row) => {
  const name = row.querySelector(".ministry-name");
  const control = row.querySelector(".card-options");
  const labels = [...control.querySelectorAll("label")];
  const box = (node) => node.getBoundingClientRect();
  const style = getComputedStyle(row), px = parseFloat;
  const drawn = {
    height: box(row).height,
    room: row.clientWidth - px(style.paddingLeft) - px(style.paddingRight),
    gap: px(style.columnGap),
    nameLines: Math.round(box(name).height / px(getComputedStyle(name).lineHeight)),
    shared: box(control).top < box(name).bottom,
    start: box(control).left, end: box(control).right, rowEnd: box(row).right,
    nameStart: box(name).left,
    width: box(control).width,
    labels: labels.map((label) => ({top: box(label).top, width: box(label).width,
      end: box(label).right,
      height: box(label).height, cut: label.scrollWidth > label.clientWidth})),
  };
  const natural = (node) => {
    const copy = node.cloneNode(true);
    copy.querySelectorAll("input").forEach((input) => input.removeAttribute("name"));
    Object.assign(copy.style, {position: "absolute", visibility: "hidden",
      width: "max-content", maxWidth: "none"});
    row.append(copy);
    const width = box(copy).width;
    copy.remove();
    return width;
  };
  return {...drawn, naturalName: natural(name), naturalControl: natural(control)};
})"""
# Where everything drawn on the page sits, in page coordinates.
PLACES = """() => [...document.querySelectorAll(
  "[data-page]:not([hidden]) :is(h2, dt, dd, span, label, input, section, summary)")]
  .filter((node) => node.getClientRects().length)
  .map((node) => node.getBoundingClientRect())
  .flatMap((box) => [box.left + scrollX, box.top + scrollY, box.width, box.height])"""
# What makes the two controls look alike.
LOOK = """label => { const s = getComputedStyle(label);
  const b = label.getBoundingClientRect();
  const i = getComputedStyle(label.querySelector("input"));
  return [b.height, s.fontSize, s.fontWeight, s.paddingLeft, s.paddingRight, s.gap,
    s.borderTopWidth, s.borderTopLeftRadius, s.borderTopColor, s.backgroundColor,
    s.color, s.boxShadow, i.width, i.height,
    getComputedStyle(label.parentElement).gap]; }"""


def rows_form(names=NAMES, leave=()):
    """A form whose Member is in each of ``names``, stopping those in ``leave``."""
    form = ministry_form()
    ids = list(range(4, 4 + len(names)))
    form["ministries"]["options"] = [
        {"id": number, "name": name} for number, name in zip(ids, names, strict=True)
    ] + [{"id": 90, "name": "Food pantry"}]
    form["ministries"]["members"]["3"] |= {
        "current": ids,
        "leave": [ids[names.index(name)] for name in leave],
    }
    return form


def row(page, name):
    """The Ministry's row, found by the group's accessible name."""
    return choices(page).get_by_role("group", name=name, exact=True)


def answer(page, name, words):
    """One of a row's two answers, by its whole accessible name."""
    return row(page, name).get_by_role("radio", name=words, exact=True)


@every_size
def test_rows_are_compact_and_never_squashed(
    page, component_origin, axe_source, width, scheme
):
    """On a phone the control takes the line under every name; in a wide row
    the two share a line exactly when both fit.

    Either way its two answers stand side by side, each on one line, uncut,
    at least as wide as its words ask for and a full-size target (UI-A-004).
    """
    form = rows_form(leave=[MIDDLE])
    errors = open_form(page, component_origin, form, width=width, scheme=scheme)
    option(page, "edit").check()
    expect(choices(page).locator(".ministry-row")).to_have_count(len(NAMES))
    rows = dict(zip(NAMES, page.evaluate(ROWS), strict=True))
    for name, drawn in rows.items():
        needed = drawn["naturalName"] + drawn["gap"] + drawn["naturalControl"]
        # Half a pixel either way is the engine's own rounding.
        if width == 1366 and abs(needed - drawn["room"]) > 0.5:
            assert drawn["shared"] == (needed < drawn["room"]), (name, drawn)
        assert drawn["width"] >= drawn["naturalControl"] - 0.5, (name, drawn)
        first, second = drawn["labels"]
        assert first["top"] == pytest.approx(second["top"], abs=0.5), (name, drawn)
        for label in drawn["labels"]:
            assert 44 <= label["height"] <= 50 and label["width"] >= 44, (name, drawn)
            assert not label["cut"], (name, drawn)
        if drawn["shared"]:
            assert drawn["height"] <= SHARED, (name, drawn)
        elif drawn["nameLines"] == 1:
            assert drawn["height"] <= STACKED, (name, drawn)
        if width != 1366:
            # Under its name on a phone, the control starts where it does.
            assert not drawn["shared"], (name, drawn)
            assert drawn["start"] == pytest.approx(drawn["nameStart"], abs=0.5)
    if width == 1366:
        # A laptop: one line each, but for the name that is too long; every
        # control is the same size, in one column at the end.
        assert [rows[name]["shared"] for name in NAMES] == [True, True, False]
        assert rows[LONG]["nameLines"] <= 2
        for edge in ("start", "end"):
            places = [rows[name][edge] for name in NAMES]
            assert places == pytest.approx([places[0]] * len(NAMES), abs=0.5)
    else:
        assert rows[LONG]["nameLines"] >= 2
    clean(page, axe_source, scheme)
    assert errors == []


def test_a_short_name_never_shares_a_narrow_rows_line(page, component_origin):
    """Not even with room to spare: a Member's rows look alike on a phone."""
    errors = open_form(page, component_origin, rows_form(), width=480)
    option(page, "edit").check()
    short, *others = page.evaluate(ROWS)
    needed = short["naturalName"] + short["gap"] + short["naturalControl"]
    assert needed < short["room"], "Choir must fit beside the control here"
    for drawn in [short, *others]:
        assert not drawn["shared"], drawn
        assert drawn["start"] == pytest.approx(short["start"], abs=0.5)
        assert drawn["end"] == pytest.approx(short["end"], abs=0.5)
    assert errors == []


@every_size
def test_choosing_moves_nothing_and_keeps_focus(
    page, component_origin, axe_source, width, scheme
):
    """Stop and Continue act in place, by pointer and by keyboard alike."""
    sent = []
    errors = open_form(
        page, component_origin, rows_form(), recorder(sent), width=width, scheme=scheme
    )
    option(page, "ok", "3").check()
    option(page, "edit").check()
    for name in (SHORT, LONG):
        keep, stop = answer(page, name, "Continue"), answer(page, name, "Stop")
        expect(keep).to_be_checked()
        # Well clear of the button row, so focus itself scrolls nothing.
        stop.evaluate("input => input.scrollIntoView({block: 'center'})")
        before, scrolled = page.evaluate(PLACES), page.evaluate("scrollY")
        # On the words, as a finger would: the whole box is the target.
        row(page, name).get_by_text("Stop", exact=True).click()
        expect(stop).to_be_checked()
        expect(row(page, name)).to_have_class("ministry-row stopping")
        expect(row(page, name).locator(".is-chosen")).to_have_text("Stop")
        assert page.evaluate(PLACES) == pytest.approx(before, abs=0.5)
        assert page.evaluate("scrollY") == scrolled
        stop.focus()
        page.keyboard.press("ArrowLeft")
        expect(keep).to_be_focused()
        expect(keep).to_be_checked()
        expect(row(page, name)).to_have_class("ministry-row")
        assert page.evaluate(PLACES) == pytest.approx(before, abs=0.5)
        page.keyboard.press("ArrowRight")
        expect(stop).to_be_focused()
        expect(stop).to_be_checked()
        assert page.evaluate(PLACES) == pytest.approx(before, abs=0.5)
    expect(answer(page, MIDDLE, "Continue")).to_be_checked()
    clean(page, axe_source, scheme)
    # The words are shorter; what is sent is not changed (#3040).
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!")).to_be_visible()
    assert sent[0]["ministries"]["members"]["3"] == {"join": [], "leave": [4, 6]}
    assert errors == []


def test_the_rows_draw_the_cards_own_control(page, component_origin):
    """A row's answers match the card's in size, shape and chosen look; a
    chosen Stop alone differs, in the attention colour."""
    errors = open_form(page, component_origin, rows_form())
    option(page, "edit").check()
    boxes = card(page).locator(".card-option")
    mine = row(page, SHORT).locator(".card-option")
    chosen, plain = boxes.last.evaluate(LOOK), boxes.first.evaluate(LOOK)
    assert mine.first.evaluate(LOOK) == chosen != plain
    assert mine.last.evaluate(LOOK) == plain
    answer(page, SHORT, "Stop").check()
    page.mouse.move(0, 0)
    assert mine.first.evaluate(LOOK) == plain
    amber = page.evaluate(
        """() => { const probe = document.createElement("i");
          probe.style.color = "var(--warning)";
          document.body.append(probe);
          const color = getComputedStyle(probe).color;
          probe.remove();
          return color; }"""
    )
    stopping = mine.last.evaluate(LOOK)
    differs = [at for at, value in enumerate(stopping) if value != chosen[at]]
    # Its edge (doubled by the inner line), its tint and its words.
    assert differs == [8, 9, 10, 11]
    assert stopping[8] == stopping[10] == amber
    assert errors == []


def test_locked_rows_look_unavailable_and_keep_their_size(
    page, component_origin, axe_source
):
    """ "Cannot participate" stops every Ministry without moving a row."""
    form = rows_form()
    form["service"] = {
        "talent_options": [],
        "members": {"3": {"cannot_serve": False}},
        "proposed_members": {},
    }
    errors = open_form(page, component_origin, form)
    option(page, "edit").check()
    sizes = [drawn["height"] for drawn in page.evaluate(ROWS)]
    open_look = row(page, SHORT).locator(".card-option").first.evaluate(LOOK)
    page.get_by_role("checkbox", name=SERVE).check()
    for name in NAMES:
        expect(answer(page, name, "Stop")).to_be_checked()
        expect(answer(page, name, "Stop")).to_be_disabled()
        expect(answer(page, name, "Continue")).to_be_disabled()
        expect(row(page, name).locator(".is-chosen")).to_have_text("Stop")
    assert [drawn["height"] for drawn in page.evaluate(ROWS)] == pytest.approx(
        sizes, abs=0.5
    )
    # One sunken fill for both answers, unlike an available one's.
    fills = [box.evaluate(LOOK)[9] for box in row(page, SHORT).locator("label").all()]
    assert fills[0] == fills[1] != open_look[9]
    clean(page, axe_source)
    assert errors == []


def test_large_text_stacks_the_answers_instead_of_squashing_them(
    page, component_origin
):
    """With text twice the size on a small phone, as the card's answers do."""
    errors = open_form(page, component_origin, rows_form(), width=320)
    option(page, "edit").check()
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    for drawn in page.evaluate(ROWS):
        assert not drawn["shared"]
        first, second = drawn["labels"]
        assert second["top"] >= first["top"] + first["height"]
        assert not first["cut"] and not second["cut"]
        assert max(first["end"], second["end"]) <= drawn["rowEnd"]
    assert errors == []
