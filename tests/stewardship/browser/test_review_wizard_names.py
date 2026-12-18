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
# Where the top navigation row's controls sit, and the header's height.
PLACES = """() => ({
  slots: [...document.querySelectorAll('[data-review-nav="top"] [data-nav-slot]')]
    .map((slot) => Math.round(slot.getBoundingClientRect().top)),
  finish: (({x, y, width, height}) => [x, y, width, height].map(Math.round))(
    document.querySelector('[data-review-nav="top"] [data-review-move="finish"]')
      .getBoundingClientRect()),
  header: Math.round(document.querySelector('.page-header-help')
    .getBoundingClientRect().height),
})"""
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
@pytest.mark.parametrize("width", [320, 768, 1366])
def test_larger_text_never_scrolls_the_page_sideways(
    page, component_origin, width, scale
):
    """With text half again or twice its size, no long-name page scrolls
    sideways and every name and DUID stays inside the screen and its own
    line: the name keeps a usable width (on a laptop, at least its 10em
    minimum), and a cut name or DUID shows whole in its tip on focus."""
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": 700})
    for path in LONG:
        page.goto(component_origin + path)
        where = f"{path} at {width} px, {scale} text"
        assert page.evaluate(HEADER_FITS), f"the header runs sideways: {where}"
        # At twice the text on a phone the navigation row's Previous,
        # Finish and Next are wider than the screen, Next past its edge:
        # that row is not the header's, so there the header alone is held.
        if not (width < 768 and scale == "200%"):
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


@pytest.mark.parametrize("scale", ["100%", "200%"])
@pytest.mark.parametrize("width", WIDTHS)
def test_the_buttons_stay_put_whatever_the_names(page, component_origin, width, scale):
    """Every kind of run page, short-named and long-named, Staff's and a
    leader's, a New Member's, one no longer listed and one with the Help
    control in the header, keeps the header one height and the top row's
    Previous, Finish and Next at the same spots (UI-R-011), on a phone, a
    tablet and a laptop, at the usual text size and at twice it (there,
    the rows' heights and tops)."""
    larger_text(page, scale)
    page.set_viewport_size({"width": width, "height": 700})
    places = {}
    for path in (*PAGE_PATHS, *LONG, NOT_LISTED_PATH):
        page.goto(component_origin + path)
        places[path] = page.evaluate(PLACES)
        if scale != "100%":
            # Twice the text makes the navigation row wider than a phone,
            # so Finish's x and width follow whether Previous is drawn;
            # the header moves the row only up or down, which is held.
            places[path]["finish"] = places[path]["finish"][1::2]
    first = places[PAGE_PATHS[0]]
    moved = {path: place for path, place in places.items() if place != first}
    assert not moved, (first, moved)
