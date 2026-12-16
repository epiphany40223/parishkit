"""The converted Reports pages in the family look.

Part 2 of the Reports group (#2760, step A5 of #2420) moves Financial
stewardship and the Campaign Family directory, with their refusal pages, onto
the converted base, ``admin-page.html``; part 1's Response dashboard and
Campaign comparison (#2759) are here too, since part 2 changes their notices
(the Reports sheet's notice grid and spacing). On each page, at 1366 and
320 px and in the light and dark schemes: no classic body, nothing past the
window's edge (a wide table scrolls in its own box), every family notice's
icon beside its words, and no axe violation. What each page does is held by
its own tests (``test_financial_report.py``, ``test_directories.py``,
``test_response_dashboard.py``, ``test_campaign_comparison.py``); that every
visible colour follows the scheme is ``test_dark_scheme.py``'s.

Part 3 (#2761) adds a Family's Timeline, on its Timeline tab and its hub
tabs, and the report export pages (``PART_3``), whose notices are checked
where they have one; and the parts of them a stray rule would break: the
tab row and its panels in the family look, the hub's panels as Review one
at a time draws them, and the summary's labels beside their values.
"""

import pytest

from . import campaign_test_components as mail_test
from . import family_test_components as family_test
from .directory_components import TESTING_DIRECTORY_ALL
from .send_progress_components import TESTING as MAIL_QUEUE_TESTING
from .test_components import axe_violations
from .timeline_components import ADMIN, HUB_ACTIONS, HUB_PLEDGE, TAB
from .waits import has_attribute, same_place, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGES = (
    # Part 1's pages in a state that shows a notice: a Testing rehearsal,
    # and a comparison with no past campaigns imported.
    "/response-dashboard-rehearsal",
    "/campaign-comparison-empty",
    "/financial-report",
    "/financial-error-400",
    "/family-directory",
    # The directory in Testing mode, with its Testing-responses warning.
    TESTING_DIRECTORY_ALL,
    "/directory-error-400",
)
# Part 3 (#2761): the Timeline tab, the Family tab with its review actions,
# the Additional tab, the Financial tab with its pledge, and the export
# page in each of its states, its refusal and its "no longer available"
# page. Not every one shows a notice (PART_3_NOTICES, below, must).
PART_3 = (
    ADMIN,
    HUB_ACTIONS,
    TAB["other"],
    HUB_PLEDGE,
    "/report-export",
    "/report-export-pending",
    "/report-export-failed",
    "/report-export-busy",
    "/report-export-expired",
)
# The part 3 pages that must show a family notice: the failed export's, the
# refusal and the "no longer available" sentence.
PART_3_NOTICES = {
    "/report-export-failed",
    "/report-export-busy",
    "/report-export-expired",
}
# Each family notice in the page's content: whether its icon sits before its
# words on the same line, and whether it ends inside the window.
NOTICES = """() => [...document.querySelectorAll('main .notice')]
  .filter((notice) => notice.checkVisibility()
      && notice.querySelector(':scope > .icon'))
  .map((notice) => {
    const icon = notice.querySelector(':scope > .icon').getBoundingClientRect();
    const body = notice.querySelector(':scope > .notice-body').getBoundingClientRect();
    const box = notice.getBoundingClientRect();
    return {
      text: notice.textContent.trim().slice(0, 30),
      beside: icon.right <= body.left
        && icon.top < body.bottom && body.top < icon.bottom,
      inside: box.left >= 0 && box.right <= document.documentElement.clientWidth,
    };
  })"""


def converted(page, origin, path, width, scheme="light"):
    """Open ``path`` at ``width`` in ``scheme``, styled, with its errors
    collected in the list returned; it must stand on the converted base."""
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    styled(page)
    visible(page.locator("main h1"))
    assert page.locator(".classic-body").count() == 0
    return problems


def fits_and_is_clean(page, axe_source, problems, *, notices_required=True):
    """No page-level sideways scroll, every notice's icon beside its words,
    no axe violation and no script error."""
    # The page never scrolls sideways; a wide table may still scroll in its
    # own box (UI-R-030). Financial stewardship's typical rows (long names,
    # every share method's chip, Edited and Staff chips, all on one line,
    # #1544) are wider than its box even at 1366 px, as on the classic page.
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    notices = page.evaluate(NOTICES)
    if notices_required:
        # Each page shows at least one notice: the refusal, or a report's own.
        assert notices
    assert [n for n in notices if not (n["beside"] and n["inside"])] == []
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1366, 320])
@pytest.mark.parametrize("path", PAGES)
def test_each_page_fits_and_is_accessible(
    page, component_origin, axe_source, path, width, scheme
):
    """The page is converted, fits its window and is axe-clean, its notices
    each with the icon beside the words, in either scheme."""
    problems = converted(page, component_origin, path, width, scheme)
    fits_and_is_clean(page, axe_source, problems)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1366, 320])
@pytest.mark.parametrize("path", PART_3)
def test_each_part_3_page_fits_and_is_accessible(
    page, component_origin, axe_source, path, width, scheme
):
    """Part 3's pages, as part 1's and 2's (#2761)."""
    problems = converted(page, component_origin, path, width, scheme)
    fits_and_is_clean(
        page, axe_source, problems, notices_required=path in PART_3_NOTICES
    )


# The Testing and sample notices drawn as information before #2999, each by
# its page and its first words: the Mail queue's Family send panel, the
# Campaign Family directory's and the Response dashboard's, and Try this
# email as real Families' and Content history's. Preview and test email's is
# information again (#3227 D3): see the test below.
TESTING_NOTICES = {
    MAIL_QUEUE_TESTING: "Testing mode: these emails go only",
    TESTING_DIRECTORY_ALL: "Testing rehearsal: the Response choice",
    "/response-dashboard-rehearsal": "Testing rehearsal: responses",
    family_test.CHECK: "TEST — each chosen Family",
    "/content-history": "Read-only fictional sample",
}
# A notice's background and border colour beside the warning tokens',
# resolved the same way in a probe.
WARNING_LOOK = """(notice) => {
  const probe = document.createElement('div');
  probe.className = 'notice notice-warning';
  notice.parentElement.append(probe);
  const look = (node) => {
    const style = getComputedStyle(node);
    return [style.backgroundColor, style.borderTopColor];
  };
  const warning = look(probe);
  probe.remove();
  return [look(notice), warning];
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", sorted(TESTING_NOTICES))
def test_testing_notices_are_amber_warnings(page, component_origin, path, scheme):
    """A Testing or sample notice is a warning (ui-conventions "Notices";
    #2999): the warning kind with the warning icon, in the warning
    notice's colours."""
    converted(page, component_origin, path, 1366, scheme)
    notice = page.locator("main .notice", has_text=TESTING_NOTICES[path])
    visible(notice)
    assert notice.evaluate("n => n.className") == "notice notice-warning"
    icon = notice.locator(":scope > .icon use").get_attribute("href")
    assert icon.endswith("#i-warning")
    look, warning = notice.evaluate(WARNING_LOOK)
    assert look == warning


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_preview_says_where_tests_go_as_information(page, component_origin, scheme):
    """Preview and test email explains the Testing recipient once, in one
    plain information notice with the mail icon, not a warning: nothing in
    it is a caution (#3227 D3; UI-R-024)."""
    converted(page, component_origin, mail_test.PAGE, 1366, scheme)
    notice = page.locator("main .notice", has_text="Tests come to you")
    visible(notice)
    assert notice.evaluate("n => n.className") == "notice notice-info"
    icon = notice.locator(":scope > .icon use").get_attribute("href")
    assert icon.endswith("#i-mail")
    # The page's own content repeats it in no warning (the shell's Testing
    # mode banner, above the page, is the portal's and stays).
    assert page.locator("main .content-page .notice-warning").count() == 0


# Each tab's box, and the row's and the panel area's.
TAB_BOXES = """() => {
  const box = (node) => {
    const r = node.getBoundingClientRect();
    return {x: r.x, y: r.y, width: r.width, height: r.height};
  };
  return {
    tabs: [...document.querySelectorAll('#family-tabs [role=tab]')].map(box),
    list: box(document.querySelector('#family-tabs .tabs-list')),
    panels: box(document.querySelector('#family-tabs .tabs-panels')),
  };
}"""


@pytest.mark.parametrize("width", [1366, 320])
def test_the_hub_tabs_are_the_familys_row_above_its_panels(
    page, component_origin, width
):
    """The tab row is the family's (UI conventions "Family components"):
    the panels stand under it, not beside it; the chosen tab is marked by
    its accent underline, not filled; every tab is one weight; and choosing
    another tab moves no tab (UI-R-011). On a phone the row scrolls inside
    its own box, never the page."""
    problems = converted(page, component_origin, ADMIN, width)
    before = page.evaluate(TAB_BOXES)
    assert before["panels"]["y"] >= before["list"]["y"] + before["list"]["height"]
    chosen = page.locator("#family-tabs [role=tab][aria-selected=true]")
    other = page.locator("#family-tabs [role=tab][aria-selected=false]").first
    style = "(node, name) => getComputedStyle(node)[name]"
    accent = page.evaluate(
        "getComputedStyle(document.documentElement).getPropertyValue('--accent')"
    )
    probe = page.evaluate(
        """(colour) => { const p = document.createElement('i');
        p.style.color = colour; document.body.append(p);
        const value = getComputedStyle(p).color; p.remove(); return value; }""",
        accent.strip(),
    )
    assert chosen.evaluate(style, "borderBottomColor") == probe
    assert chosen.evaluate(style, "backgroundColor") == other.evaluate(
        style, "backgroundColor"
    )
    assert (
        len(
            {
                tab.evaluate(style, "fontWeight")
                for tab in page.locator("#family-tabs [role=tab]").all()
            }
        )
        == 1
    )
    key = other.get_attribute("data-tab")
    other.click()
    visible(page.locator("#family-tabs [role=tabpanel][data-tab-loaded]:not([hidden])"))
    chosen = page.locator(f"#family-tabs [role=tab][data-tab={key}]")
    has_attribute(chosen, "aria-selected", "true")
    after = page.evaluate(TAB_BOXES)
    assert same_place(after["tabs"], before["tabs"])
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert problems == []


def test_the_hub_panels_draw_as_on_review_one_at_a_time(page, component_origin):
    """The Family tab's census section is the shared partial that Review one
    at a time draws (stewardship-parts.css), not restyled by the Reports
    sheet: its table's cells wrap and its table box keeps the shared
    spacing (#2761)."""
    problems = converted(page, component_origin, HUB_ACTIONS, 1366)
    region = page.locator("#hub-family-content")
    cell = region.locator(".data-table tbody td").first
    visible(cell)
    assert cell.evaluate("node => getComputedStyle(node).whiteSpace") == "normal"
    box = region.locator(":scope > .table-scroll").first
    shared = page.evaluate(
        """() => { const p = document.createElement('div');
        p.style.marginTop = 'var(--s3)'; document.body.append(p);
        const value = getComputedStyle(p).marginTop; p.remove(); return value; }"""
    )
    assert box.evaluate("node => getComputedStyle(node).marginTop") == shared
    assert problems == []


@pytest.mark.parametrize("width", [1366, 320])
def test_the_summary_puts_each_label_beside_its_value(page, component_origin, width):
    """On a desktop each summary field's label sits beside its value, the
    labels in one column; on a phone the value goes under its label."""
    problems = converted(page, component_origin, ADMIN, width)
    pairs = page.locator("#timeline-summary dt").evaluate_all(
        """(terms) => terms.map((term) => {
          const t = term.getBoundingClientRect();
          const d = term.nextElementSibling.getBoundingClientRect();
          return {left: t.left, beside: t.right <= d.left && t.top === d.top,
                  under: d.top >= t.bottom};
        })"""
    )
    assert len(pairs) >= 4
    if width == 1366:
        assert all(pair["beside"] for pair in pairs)
        assert len({pair["left"] for pair in pairs}) == 1
    else:
        assert all(pair["under"] for pair in pairs)
    assert problems == []


# A link's look: colour, underline and padding, and the family's own link
# colour (--accent-text) read through a probe, as the page resolves it.
LINK_LOOK = """(node) => { const s = getComputedStyle(node);
  const p = document.createElement('a'); p.href = '#';
  p.style.color = 'var(--accent-text)'; document.querySelector('main').append(p);
  const accent = getComputedStyle(p).color; p.remove();
  return {colour: s.color, accent, line: s.textDecorationLine,
          padding: s.padding, border: s.borderBottomWidth}; }"""


def test_a_link_inside_a_tab_panel_looks_like_a_link(page, component_origin):
    """The family's tab look stays on the tab row: a link inside a panel
    (the Timeline table's Mail message links; the hub's content tabs have
    no link since #3180) keeps the family's link look, its accent colour
    and underline with no tab padding or underline border, so it reads as a
    link (WCAG 1.4.1, #2761)."""
    problems = converted(page, component_origin, ADMIN, 1366)
    anchor = page.locator("#family-tabs [role=tabpanel] tbody th[scope=row] a").first
    visible(anchor)
    look = anchor.evaluate(LINK_LOOK)
    assert look["colour"] == look["accent"]
    assert look["line"] == "underline"
    assert look["padding"] == "0px"
    assert look["border"] == "0px"
    assert problems == []
