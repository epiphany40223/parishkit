"""System logs on the converted base (#3074).

A8 of #2420, slice 3: System logs and its error page stand on
admin-page.html in the family look. Each state here loads no ui-v1.css, fits
1366 and 320 px with no sideways page scroll (the UI conventions' "Product
facts"; the table scrolls inside its own region, UI-R-030), passes axe in
light and dark (UI-A-002), and keeps the heading the base draws with its
About panel first after it. A Critical row is marked by more than its tint
(UI-R-022), and the filters' hint row keeps its height (UI-R-011). The page's
behaviour is test_system_logs.py's, test_logs_in_place.py's,
test_log_filter_refusals.py's and test_log_row_icons.py's, unchanged.
"""

import pytest

from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each state of the page, and words only that state says, so a fixture that
# stops drawing its state fails here rather than passing without it.
PAGES = {
    "/logs": "Showing 1–6 of 30",
    "/logs-names": "File fingerprint",
    "/logs-default": "Showing 1–2 of 2",
    "/logs-empty": "No matching entries.",
    "/logs-detail": "ParishSoft answered with an error.",
    "/logs-depth": "Paging reaches only the first 10,000 entries",
    "/logs-linked-tokyo": "Asia/Tokyo",
    "/logs-refused-dates": "Enter a whole Through date",
    "/logs-refused-none": "Tick at least one kind of entry to show.",
    "/logs-refused-subject": "Paste a whole identifier",
}
# The error page's states, all under its own heading.
ERRORS = {
    "/logs-error-400": "Identifiers must be complete lowercase values",
    "/logs-error-query": "Search text, identifier filters and page positions",
    "/logs-error-503": "This information is temporarily unavailable.",
    "/logs-error-zone": "The dates came without your computer's time zone.",
    "/logs-error-bare": "This information is temporarily unavailable.",
}
# The outages among them, a warning (#3100).
OUTAGES = {"/logs-error-503", "/logs-error-bare"}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside the table's own scroll region) or, in the filters, their panel's
# room, the heading, whether the About panel follows the page header, each
# notice whose icon is not beside its words, and each text or notice part
# that sits against the control or part above it.
LAYOUT = """() => {
  const shown = (selector) => [...document.querySelectorAll(selector)]
    .filter((el) => el.checkVisibility());
  const box = (el) => el.getBoundingClientRect();
  const name = (el) => `${el.tagName}.${el.className}`;
  const column = box(document.querySelector('main .page'));
  const past = shown('main .page *')
    .filter((el) => !el.closest('.table-scroll, .visually-hidden'))
    .filter((el) => box(el).right > column.right + 0.5).map(name);
  const panel = document.querySelector('.log-filter-panel');  // Not on an error.
  const over = shown('.log-filters *')
    .filter((el) => !el.closest('.visually-hidden'))
    .filter((el) => box(el).right > box(panel).right - 8).map(name);
  const header = document.querySelector('main .page-header');
  const notices = shown('#log-table-notices > .notice');
  const apart = shown('main .page .notice-info, main .page .log-refusal')
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon');
      const body = n.querySelector(':scope > .notice-body');
      return !icon || !body || box(icon).right > box(body).left
        || box(icon).top >= box(body).bottom;
    }).map(name);
  const pairs = [
    ...shown('.log-refusal .notice-body > * + *')
      .map((el) => [el.previousElementSibling, el]),
    ...shown('#log-zone-help')
      .map((el) => [document.querySelector('.log-fields [type=submit]'), el]),
    // The paging limit's and the other zone's notices sit under the upper
    // navigator (#3134), each clear of the part above it and of the table.
    ...notices.map((el, i) => [
      i ? notices[i - 1] : document.querySelector('#table .table-nav'), el,
    ]),
    ...notices.slice(-1)
      .map((el) => [el, document.querySelector('#table .table-scroll')]),
  ];
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    over: over.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: header.parentElement.querySelector('details[data-about-page]') !== null,
    apart,
    tight: pairs.filter(([a, b]) => box(b).top - box(a).bottom < 7.5)
      .map(([, b]) => name(b)),
  };
}"""


def fits(page, axe_source, problems, heading, *, about):
    """The page's layout is whole, and axe and the console find nothing."""
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "over": [],
        "heading": heading,
        "about": about,
        "apart": [],
        "tight": [],
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_system_logs_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base: no classic sheet,
    nothing past the page column or the filter panel, each notice with its
    icon, 8 px (--s2) round it and the filters' zone note, and no axe
    violation."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    fits(page, axe_source, problems, "System logs", about=True)
    assert PAGES[path] in page.locator("main .page").inner_text()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(ERRORS))
def test_the_error_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The error page's one notice, with and without the Admin chrome: the
    same checks, and the one alert or status an export row's script reads,
    its first paragraph the message. An outage is the warning notice with
    role="status", any other refusal the danger notice with role="alert"
    (#3100)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    fits(page, axe_source, problems, "System logs unavailable", about=False)
    level = "warning[role=status]" if path in OUTAGES else "danger[role=alert]"
    # The session dialog's own alert is passed over, as the script does.
    notice = page.locator(f"main .notice-{level}:not(dialog *)")
    assert notice.count() == 1 and ERRORS[path] in notice.inner_text()
    assert notice.locator("p").first.inner_text().strip()


# The Show choices that pass the filter panel's room, and whether the page
# scrolls sideways.
CHOICES = """() => {
  const right = (el) => el.getBoundingClientRect().right;
  const room = right(document.querySelector('.log-filter-panel')) - 8;
  return {
    past: [...document.querySelectorAll('.log-level-choices *')]
      .filter((el) => right(el) > room).length,
    sideways: document.documentElement.scrollWidth > window.innerWidth,
  };
}"""


@pytest.mark.parametrize("width", [320, 375])
def test_larger_text_on_a_phone_wraps_the_show_choices(page, component_origin, width):
    """With text half as large again the Show choices go one to a line, so
    they never widen the page. At 320 px only the choices are checked: the
    shared filter bar's 12rem least field width (stewardship-parts.css) still
    widens the page there, on every converted page with a filter bar, which is
    an issue of its own."""
    open_page(page, component_origin, "/logs-default", width=width)
    styled(page)
    page.evaluate("document.documentElement.style.fontSize = '150%'")
    found = page.evaluate(CHOICES)
    assert found["past"] == 0
    assert width == 320 or not found["sideways"]


@pytest.mark.parametrize("width", [641, 700, 1000, 1366, 1920])
def test_the_dates_share_a_row_of_their_own(page, component_origin, width):
    """From and Through stay side by side, under the other fields."""
    open_page(page, component_origin, "/logs-default", width=width)
    styled(page)
    rows = [
        page.locator(box).bounding_box()["y"]
        for box in ("#log-ministry", "#log-start", "#log-end")
    ]
    assert rows[0] + 20 < rows[1] == pytest.approx(rows[2], abs=0.5)


# The parts no test above measures: the colour of the Debug and Audit icons
# and of a refused export's line, the disclosure's weight and drawn arrow, and
# that a campaign's icon keeps its place under the first one in an entry with
# no subject.
LOOKS = """() => {
  const probe = document.querySelector('main').appendChild(document.createElement('i'));
  const is = (selector, token) => {
    probe.style.color = `var(${token})`;
    return getComputedStyle(document.querySelector(selector)).color
      === getComputedStyle(probe).color;
  };
  const slots = document.querySelector('.log-link-campaign').parentElement;
  slots.querySelector('.log-link-subject').remove();
  const [first, campaign] = ['related', 'campaign'].map((kind) =>
    slots.querySelector(`.log-link-${kind}`).getBoundingClientRect());
  const summary = document.querySelector('.log-more-filters > summary');
  return {
    debug: is('.log-level-choices .level-icon-debug', '--text-muted'),
    audit: is('.log-level-choices .level-icon-audit', '--text'),
    refused: is('[data-export-status]', '--danger'),
    summary: getComputedStyle(summary).fontWeight,
    arrow: getComputedStyle(summary, '::before').borderRightWidth,
    campaign: campaign.left === first.left && campaign.top > first.bottom,
  };
}"""


def test_a_refused_export_and_the_pages_icons_have_their_look(page, component_origin):
    """A refused export's line is red, and the page's own icons and Filter by
    identifier keep the family look."""
    open_page(page, component_origin, "/logs", width=1366)
    styled(page)
    reason = "The service is temporarily unavailable."
    page.route(
        "**/admin/system/logs/export/",
        lambda route: route.fulfill(
            status=400,
            content_type="text/html",
            body=f"<main><h1>System logs</h1><p role=alert>{reason}</p></main>",
        ),
    )
    page.get_by_role("button", name="Export CSV").click()
    visible(page.locator("[data-export-status]", has_text=reason))
    assert page.evaluate(LOOKS) == {
        "debug": True,
        "audit": True,
        "refused": True,
        "summary": "600",
        "arrow": "2px",
        "campaign": True,
    }


# The weight of a row's type and of its explanation, and whether each of its
# cells differs in background from the next row's.
MARKS = """() => {
  const critical = document.querySelector('.log-row-critical');
  const other = critical.nextElementSibling;
  const weight = (row, selector) =>
    Number(getComputedStyle(row.querySelector(selector)).fontWeight);
  const ground = (el) => getComputedStyle(el).backgroundColor;
  return {
    type: weight(critical, '.log-type-cell') > weight(other, '.log-type-cell'),
    help: weight(critical, '.log-type-cell .help')
      === weight(other, '.log-type-cell .help'),
    tint: [...critical.children]
      .every((cell, n) => ground(cell) !== ground(other.children[n])),
    word: critical.querySelector('.log-level').title,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_critical_row_is_marked_by_more_than_its_tint(page, component_origin, scheme):
    """The row has its tint, its type in bold and its level's word; the bold
    type and the word stay where forced colours may drop the tint. Chromium
    and WebKit must emulate them, so the check cannot be skipped there."""
    open_page(page, component_origin, "/logs-older", width=1366, scheme=scheme)
    styled(page)
    marks = {"type": True, "help": True, "tint": True, "word": "Critical"}
    assert page.evaluate(MARKS) == marks
    page.emulate_media(forced_colors="active")
    forced = page.evaluate("matchMedia('(forced-colors: active)').matches")
    assert forced or page.context.browser.browser_type.name == "firefox"
    if forced:
        assert page.evaluate(MARKS) | {"tint": True} == marks


# The hint row's height with each of the gate's hints in it, other than the
# one for a browser that reports no time zone.
HINT_HEIGHTS = """() => {
  const row = document.querySelector('.log-filters > .hint-row-messages');
  const hint = document.getElementById('log-filter-hint');
  const height = () => row.getBoundingClientRect().height;
  const heights = {'': height()};
  for (const node of document.querySelectorAll('#table-filters [data-missing-hint]')) {
    hint.textContent = node.dataset.missingHint;
    heights[node.dataset.missingHint] = height();
  }
  return heights;
}"""


@pytest.mark.parametrize("width", [320, 390, 480, 700, 1024, 1366])
def test_the_filters_hint_row_keeps_its_room(page, component_origin, width):
    """Every hint fits the lines the row keeps while empty, so one that shows
    or goes moves nothing below it, on a phone too (UI-R-011)."""
    open_page(page, component_origin, "/logs-default", width=width)
    styled(page)
    heights = page.evaluate(HINT_HEIGHTS)
    assert len(heights) > 6
    empty = heights[""]
    assert heights == {hint: pytest.approx(empty, abs=0.5) for hint in heights}


def test_the_empty_tables_line_is_read_without_scrolling(page, component_origin):
    """At 320 px the headings scroll inside the table's box, but the whole
    line saying why no entry is listed shows in it (UI-R-030)."""
    open_page(page, component_origin, "/logs-empty", width=320)
    styled(page)
    assert page.evaluate("""() => {
      const right = (selector) =>
        document.querySelector(selector).getBoundingClientRect().right;
      return right('.log-empty') <= right('#table .table-scroll');
    }""")


@pytest.mark.parametrize("width", [1280, 1920])
def test_the_table_fits_its_box_on_a_desktop(page, component_origin, width):
    """No sideways scrolling inside the table's box from 1280 px, with names,
    a 64-character value and the longest event type (#2280)."""
    open_page(page, component_origin, "/logs-names", width=width)
    styled(page)
    assert page.locator("#table .table-scroll").evaluate(
        "(box) => box.scrollWidth <= box.clientWidth"
    )
