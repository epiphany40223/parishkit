"""Review one at a time's header on a phone: the whole name (#3422).

The heading and the Family line under it keep fixed heights, so the
navigation rows never move between pages (UI-R-011), yet a long name is
whole on screen or whole in the shared clipped-name tip, which focus and a
tap reach as well as the pointer (UI-R-030). The Family DUID shows whole
at the usual text size; with larger text it too may be cut, once the name
is down to its minimum width, and is then whole in its tip, and nothing
scrolls the page sideways. Measured at a 320 px and a 390 px phone, a
768 px tablet and a 1366 px laptop, with text up to twice its size and
with WCAG 1.4.12's text spacing.
"""

import pytest

from .review_wizard_components import (
    LONG_FAMILY,
    LONG_HELP_PATH,
    LONG_LEADER_PATH,
    LONG_MEMBER,
    LONG_PATHS,
    NOT_LISTED_PATH,
    PAGE_PATHS,
)
from .waits import has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WIDTHS = [320, 390, 768, 1366]
LONG = (*LONG_PATHS, LONG_LEADER_PATH, LONG_HELP_PATH)
TIP = ".admin-tip.is-shown"
SLOTS = ("back", "action", "next")
PART = {"heading": "[data-review-heading]", "line": "[data-review-family]"}
# The header's names and DUIDs: for each line with a name, the name's and
# the DUID's whole text, whether each is cut short, how many lines of the
# name show and its width, the tops of both, and whether both lie inside
# the screen and their own line.
HEADER = """() => {
  const lines = (e) => e.clientHeight / parseFloat(getComputedStyle(e).lineHeight);
  const cut = (e) => e.scrollWidth > e.clientWidth + 1
    || e.scrollHeight > e.clientHeight + 1;
  const right = document.documentElement.clientWidth;
  const parts = [...document.querySelectorAll(
    '[data-review-heading], [data-review-family]')];
  return parts.flatMap((part) => {
    const name = part.querySelector('.review-wizard-name [data-clip-tip]');
    const id = part.querySelector('.review-wizard-id [data-clip-tip]');
    if (!name) return [];
    const edge = part.getBoundingClientRect();
    const boxes = [name, id].map((e) => e.getBoundingClientRect());
    return [{
      where: part.matches('h1') ? 'heading' : 'line',
      name: name.textContent,
      nameCut: cut(name),
      lines: Math.round(lines(name)),
      nameWidth: Math.round(boxes[0].width),
      nameTop: Math.round(boxes[0].top),
      id: id.textContent,
      idCut: cut(id),
      idTop: Math.round(boxes[1].top),
      inside: boxes.every((box) => box.right <= right + 1
        && box.top >= edge.top - 1 && box.bottom <= edge.bottom + 1),
    }];
  });
}"""
# Whether the page, and the page header alone, fit the screen's width.
PAGE_FITS = "document.documentElement.scrollWidth <= innerWidth"
HEADER_FITS = """(() => {
  const header = document.querySelector('.page-header-help');
  return header.scrollWidth <= header.clientWidth
    && header.getBoundingClientRect().right <= document.documentElement.clientWidth;
})()"""
# Where the navigation rows and their controls sit, and the header's
# height: the top row's slots' tops; each row's height; and each button
# drawn, by row and slot, its x, its top from its row's top, its width
# and its height (a slot's button is compared only on the pages that draw
# it). The bottom row's buttons are measured from its own top, which is
# pinned to the screen's bottom only where the page reaches it.
PLACES = """() => {
  const box = (e) => e.getBoundingClientRect();
  const rows = Object.fromEntries([...document.querySelectorAll('[data-review-nav]')]
    .map((row) => [row.dataset.reviewNav, Math.round(box(row).height)]));
  const buttons = Object.fromEntries([...document.querySelectorAll(
      '[data-review-nav] [data-nav-slot] [data-review-move]')].map((button) => {
    const row = button.closest('[data-review-nav]');
    const {x, y, width, height} = box(button);
    const slot = button.closest('[data-nav-slot]').dataset.navSlot;
    return [`${row.dataset.reviewNav}:${slot}`,
      [x, y - box(row).top, width, height].map(Math.round)];
  }));
  return {
    slots: [...document.querySelectorAll('[data-review-nav="top"] [data-nav-slot]')]
      .map((slot) => Math.round(box(slot).top)),
    rows,
    buttons,
    header: Math.round(box(document.querySelector('.page-header-help')).height),
  };
}"""
# Each header line's label, name and DUID boxes that overlap another: none
# should, whatever the line height and spacing.
OVERLAPS = """() => [...document.querySelectorAll(
    '[data-review-heading], [data-review-family]')].flatMap((part) => {
  const boxes = [...part.querySelectorAll(
    '.review-wizard-label, .review-wizard-name [data-clip-tip], '
    + '.review-wizard-id [data-clip-tip]')].map((e) => e.getBoundingClientRect());
  const edge = part.getBoundingClientRect();
  const out = boxes.filter((b) => b.top < edge.top - 1 || b.bottom > edge.bottom + 1);
  const crossed = boxes.flatMap((a, i) => boxes.slice(i + 1).filter((b) =>
    Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1
    && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1));
  return out.length || crossed.length
    ? [{part: part.matches('h1') ? 'heading' : 'line', out: out.length,
        crossed: crossed.length}] : [];
})"""
# WCAG 1.4.12's text spacing, as a reader's own style sheet sets it. A
# constructed sheet, since the page's CSP refuses an inline style element.
SPACING = """() => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync('* { line-height: 1.5 !important; '
    + 'letter-spacing: .12em !important; word-spacing: .16em !important; } '
    + 'p { margin-bottom: 2em !important; }');
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
}"""


def larger_text(page, scale):
    """Draw every page ``page`` opens with its root text at ``scale`` (such
    as "200%") from the start, as a reader's larger text would, so the
    shared tip script marks the names and DUIDs cut at that size."""
    page.add_init_script(
        "(() => {"
        "  const size = () => {"
        f"    document.documentElement.style.fontSize = '{scale}';"
        "  };"
        "  if (document.documentElement) { size(); return; }"
        "  new MutationObserver((_, watcher) => {"
        "    if (!document.documentElement) return;"
        "    size();"
        "    watcher.disconnect();"
        "  }).observe(document, {childList: true});"
        "})();"
    )


def holder(page, where, kind):
    """The focusable element that shows ``where``'s clipped ``kind`` ("name"
    or "id"): its link, or, unlinked, the value itself, which joins the tab
    order once cut."""
    part = page.locator(PART[where])
    link = part.locator(f".review-wizard-{kind} a:has([data-clip-tip])")
    if link.count():
        return link
    value = part.locator(f".review-wizard-{kind} [data-clip-tip]")
    assert value.get_attribute("tabindex") == "0", (where, kind)
    return value


def cut_ones_show_whole(page, parts):
    """Each cut name or DUID in ``parts`` shows its whole text in the shared
    tip on keyboard focus, and Escape hides it. Returns how many were cut."""
    cut = 0
    for part in parts:
        for kind, text in (("name", part["name"]), ("id", part["id"])):
            if not part[f"{kind}Cut"]:
                continue
            cut += 1
            holder(page, part["where"], kind).focus()
            has_text(page.locator(TIP), text)
            page.keyboard.press("Escape")
            hidden(page.locator(TIP))
    return cut


@pytest.mark.parametrize("width", WIDTHS)
def test_a_long_name_is_whole_or_in_its_tip_and_the_duid_shows(
    page, component_origin, width
):
    """On Staff's and a leader's long-name pages each name in the header is
    either whole on screen or, cut short, whole in the shared tip on
    keyboard focus; the Family's DUID (and envelope) is whole and on
    screen. On a phone or tablet the heading's name has up to two lines,
    with the DUID on a line of its own under it, and a 768 px tablet shows
    the long names whole; on a laptop the name is one line with the DUID
    beside it, as before #3422."""
    page.set_viewport_size({"width": width, "height": 700})
    cut = 0
    for path in LONG:
        page.goto(component_origin + path)
        assert page.evaluate(PAGE_FITS)
        parts = page.evaluate(HEADER)
        assert [part["where"] for part in parts] == (
            ["heading"] if path == LONG_PATHS[0] else ["heading", "line"]
        ), path
        for part in parts:
            assert part["name"] in (LONG_FAMILY, LONG_MEMBER), part
            assert part["inside"] and not part["idCut"], (path, part)
        cut += cut_ones_show_whole(page, parts)
        heading, *line = parts
        # The Family's DUID: the Family page's heading, a Member page's line.
        family = line[0] if line else heading
        assert family["id"].startswith("(DUID 4123456"), family
        if width == 1366:
            assert heading["lines"] == 1, heading
            assert abs(heading["idTop"] - heading["nameTop"]) <= 8, heading
        else:
            # Both lines on a phone; a 768 px tablet needs one or two,
            # and shows the name whole (below).
            assert heading["lines"] in ((1, 2) if width == 768 else (2,)), heading
            assert heading["idTop"] > heading["nameTop"], heading
    if width == 320:
        # The 30-letter surname does not fit even two lines at 320 px, so
        # the tip path above was taken.
        assert cut, "no name was cut short at 320 px"
    if width == 768:
        assert not cut, "a long name was cut short at 768 px"


@pytest.mark.parametrize("scale", ["150%", "200%"])
@pytest.mark.parametrize("width", [320, 390, 768, 1366])
def test_larger_text_never_scrolls_the_page_sideways(
    page, component_origin, width, scale
):
    """With text half again or twice its size, no long-name page scrolls
    sideways, its navigation rows wrapped on a phone included (#3433), and
    every name and DUID stays inside the screen and its own line: the name
    keeps a usable width (on a laptop, at least its 10em minimum), and a
    cut name or DUID shows whole in its tip on focus."""
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": 700})
    for path in LONG:
        page.goto(component_origin + path)
        where = f"{path} at {width} px, {scale} text"
        assert page.evaluate(HEADER_FITS), f"the header runs sideways: {where}"
        assert page.evaluate(PAGE_FITS), f"the page scrolls sideways: {where}"
        parts = page.evaluate(HEADER)
        for part in parts:
            assert part["inside"] and part["nameWidth"] >= 80, (path, part)
        cut_ones_show_whole(page, parts)


@pytest.mark.parametrize("width", [320, 1366])
def test_text_spacing_never_overlaps_the_header(page, component_origin, width):
    """With WCAG 1.4.12's text spacing (line height 1.5, wider letters and
    words), the header's label, name and DUID stay inside their own lines
    and never overlap one another: the rows are sized in lines (lh), which
    follow the reader's line height."""
    page.set_viewport_size({"width": width, "height": 700})
    for path in (*PAGE_PATHS[:2], *LONG):
        page.goto(component_origin + path)
        page.evaluate(SPACING)
        assert page.evaluate(OVERLAPS) == [], path


def test_a_tap_shows_a_cut_name_whole_on_a_phone(browser_engine, component_origin):
    """A phone has no hover: a tap on a leader's cut-short Member name (plain
    text, no link) shows it whole in the tip without leaving the page, and
    a tap elsewhere hides it."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 320, "height": 700}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + LONG_LEADER_PATH)
        name = page.locator("[data-review-heading] .review-wizard-name [data-clip-tip]")
        assert name.evaluate("e => e.scrollHeight > e.clientHeight + 1")
        name.tap()
        tip = page.locator(TIP)
        visible(tip)
        has_text(tip, LONG_MEMBER)
        assert page.url.endswith(LONG_LEADER_PATH)
        page.locator("#review-section").tap()
        hidden(tip)
    finally:
        context.close()


@pytest.mark.parametrize("scale", ["100%", "150%", "200%"])
@pytest.mark.parametrize("width", WIDTHS)
def test_the_buttons_stay_put_whatever_the_names(page, component_origin, width, scale):
    """Every kind of run page, short-named and long-named, Staff's and a
    leader's, a New Member's, one no longer listed and one with the Help
    control in the header, keeps the header one height, both navigation
    rows one height, and Previous, Finish and Next at the same spots in
    each row (UI-R-011), on a phone, a tablet and a laptop, at the usual
    text size and with half again and twice it, where a phone's rows wrap
    onto two or three lines (#3433): which lines they take follows the
    row's width and text size, never which buttons a page draws."""
    assert_buttons_stay_put(page, component_origin, width, scale)


@pytest.mark.parametrize(
    ("width", "scale", "spacing"),
    [
        # Rows of about 18.0 and 18.3em, where one line with the full
        # padding and gap (about 19em) no longer fits.
        (544, "175%", False),
        (628, "200%", False),
        # WCAG 1.4.12's text spacing widens every label: at the usual text
        # size on a phone, and in rows of about 20.6, 15.9 and 9.8em, too
        # narrow with it for one line with the full padding (about 21.4em),
        # one line with the small padding (17.1em) and two lines (10.1em).
        (320, "100%", True),
        (612, "175%", True),
        (320, "112.5%", True),
        (372, "200%", True),
    ],
)
def test_the_buttons_stay_put_near_each_step(
    page, component_origin, width, scale, spacing
):
    """Just above each of the rows' steps, the size where a row still fits
    one layout with plain text but not with WCAG 1.4.12's text spacing or
    with the full padding, every run page keeps the header and both rows
    one height and each button at one spot (UI-R-011), so a step never
    comes too late for the pages that draw Previous (#3433)."""
    assert_buttons_stay_put(page, component_origin, width, scale, spacing=spacing)


def assert_buttons_stay_put(page, component_origin, width, scale, spacing=False):
    """Every kind of run page, drawn ``width`` px wide with its root text at
    ``scale`` and, if ``spacing``, WCAG 1.4.12's text spacing, keeps the
    header and both navigation rows one height and each slot's button at
    one spot in its row, on every page that draws it."""
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": 700})
    places = {}
    for path in (*PAGE_PATHS, *LONG, NOT_LISTED_PATH):
        page.goto(component_origin + path)
        if spacing:
            page.evaluate(SPACING)
        places[path] = page.evaluate(PLACES)
    # Each slot's button where a page draws it: one box on every such page.
    # Page 1 has no Previous and the last page no Next; Finish is on all.
    buttons = {}
    for place in places.values():
        for slot, box in place.pop("buttons").items():
            buttons.setdefault(slot, set()).add(tuple(box))
    slots = [f"{row}:{slot}" for row in ("top", "bottom") for slot in SLOTS]
    assert sorted(buttons) == sorted(slots), buttons
    assert all(len(boxes) == 1 for boxes in buttons.values()), buttons
    first = places[PAGE_PATHS[0]]
    moved = {path: place for path, place in places.items() if place != first}
    assert not moved, (first, moved)
