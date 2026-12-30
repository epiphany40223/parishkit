"""Ministry follow-up and Data to fix on the converted base (#3072).

A6 of #2420, slice 3: a Ministry request's own page, its refusal page and
Data to fix in ParishSoft stand on admin-page.html in the family look. Each
state here loads no ui-v1.css, fits 1366 and 320 px with no sideways page
scroll (the UI conventions' "Product facts": every page works at 320 px),
passes axe in light and dark (UI-A-002), and keeps the heading the base
draws. Every family notice has its icon beside its text (UI-R-022), and
the words only that state says are there; two lines next to each other
in a panel stand apart, never flush. A request's page is checked as a
Ministry leader of its Ministry and as Staff see it, each with their own
menu and session card, and with the reader-dependent values the view's own
calls give them (can_tick, is_leader, the page's name): on an accepted
join that takes the roster tick, Staff get the tick and the leader does
not. Data to fix's section panels stand side by side where two fit and one
under another on a phone.
The pages' behaviour (saving in place, Save and next, the history pager,
the roster tick, the compact form, the counts' polling) is
test_ministry_followup.py's, test_followup_*.py's, test_history_in_place.py's,
test_roster_in_place.py's and test_data_to_fix.py's, unchanged.
"""

import pytest

from . import data_to_fix_components as fixes
from . import followup_components as followup
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

REQUEST = "Follow-up request"
FIXES = "Data to fix in ParishSoft"
# Each state, its heading and how many family notices it draws: a request
# as an Administrator, a leader of its Ministry and Staff see it; refused
# for its fields; with follow-up edits unavailable (a warning); a Testing
# rehearsal's request as its leader sees it (a warning); a Member
# ParishSoft no longer lists as current (information), and one of them
# accepted, whose Entered by hand mark may be changed; one set aside with
# its ignored New Member (information); a request since replaced, for a
# Ministry since removed from the campaign (two); a Member no longer in
# ParishSoft, for a Ministry since removed (two, next to each other in the
# request panel); a leave; a decided one; one with its roster tick set; an
# accepted join as its leader and as Staff see it; the refusal pages (each
# one notice at its refusal level, UI-R-025); and Data to fix as an
# Administrator and as Staff see it.
PAGES = {
    "/followup-item": (REQUEST, 0),
    followup.LEADER_ITEM: (REQUEST, 0),
    followup.STAFF_ITEM: (REQUEST, 0),
    "/followup-item-refused": (REQUEST, 0),
    "/followup-item-gated": (REQUEST, 1),
    followup.TESTING_ITEM: (REQUEST, 1),
    followup.GONE_ITEM: (REQUEST, 1),
    followup.GONE_ENTRY_ITEM: (REQUEST, 1),
    followup.SET_ASIDE_ITEM: (REQUEST, 1),
    followup.REPLACED_ITEM: (REQUEST, 2),
    followup.GONE_REMOVED_ITEM: (REQUEST, 2),
    "/followup-item-leave": (REQUEST, 0),
    "/followup-closed": (REQUEST, 0),
    followup.TICKED: (REQUEST, 0),
    followup.LEADER_ACCEPTED: (REQUEST, 0),
    followup.STAFF_ACCEPTED: (REQUEST, 0),
    "/followup-error-400": ("Ministry requests unavailable", 1),
    "/followup-error-409": ("Ministry requests unavailable", 1),
    "/followup-error-503": ("Ministry requests unavailable", 1),
    followup.UNSAVED: ("Ministry requests unavailable", 1),
    fixes.PATH: (FIXES, 0),
    fixes.STAFF_PATH: (FIXES, 0),
}
# What only that state says, so a fixture that stops drawing its state
# fails here rather than passing on a page without it.
SAYS = {
    followup.LEADER_ITEM: "Staff enter roster changes in ParishSoft.",
    followup.STAFF_ITEM: "enter the change in ParishSoft by hand.",
    "/followup-item-refused": "Notes (optional; needed only for the outcome Other)",
    "/followup-item-gated": "follow-up edits are unavailable",
    followup.TESTING_ITEM: "Contact details the Member hasn't published",
    followup.GONE_ITEM: "There is nothing to record for this request",
    followup.GONE_ENTRY_ITEM: "Only its Entered by hand mark can be changed here",
    followup.SET_ASIDE_ITEM: "this request is set aside with them",
    followup.REPLACED_ITEM: "It is shown for history only.",
    followup.GONE_REMOVED_ITEM: "An Administrator removed this Ministry",
    followup.LEADER_ACCEPTED: "This request is decided.",
    followup.STAFF_ACCEPTED: "Entered by hand",
    "/followup-closed": "This request is decided.",
    followup.TICKED: "Entered by hand by",
    "/followup-error-409": "This request changed. Nothing was saved.",
    "/followup-error-503": "This information is temporarily unavailable.",
    followup.UNSAVED: "Copy what you need before you leave this page.",
    fixes.PATH: "Open Refused addresses",
    fixes.STAFF_PATH: "Open Ministry requests",
}
WRAPPER = {fixes.PATH: ".data-to-fix-page", fixes.STAFF_PATH: ".data-to-fix-page"}

# The page's own layout, as test_parishsoft_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's, the heading, how many family
# notices the page's own content draws, each family notice that lacks its
# icon or body or whose icon is not beside its text, and each two lines next
# to each other in a panel's body that stand less than 4 px apart (the
# panels' small step is 8 px; a sheet's margin: 0 once left a line flush on
# the next, #3072).
LAYOUT = """(wrapper) => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.visually-hidden'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const notices = [...document.querySelectorAll(wrapper + ' :is('
    + '.notice-info, .notice-success, .notice-warning, .notice-danger)'
  )].filter((n) => n.checkVisibility());
  const apart = notices
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon');
      const body = n.querySelector(':scope > .notice-body');
      if (!icon || !body) return true;
      const i = icon.getBoundingClientRect();
      const b = body.getBoundingClientRect();
      return !(i.right <= b.left && i.top < b.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  const lines = (body) => [...body.children]
    .filter((el) => el.checkVisibility() && !el.matches('.visually-hidden'))
    .filter((el) => el.getBoundingClientRect().height > 0);
  const flush = [...document.querySelectorAll(wrapper + ' .panel-body')]
    .flatMap((body) => {
      const shown = lines(body);
      return shown.slice(1).map((el, i) => [shown[i], el]);
    })
    .filter(([a, b]) =>
      b.getBoundingClientRect().top - a.getBoundingClientRect().bottom < 4)
    .map(([a, b]) => a.tagName + '+' + b.tagName + ' '
      + b.textContent.trim().slice(0, 20));
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: document.querySelector('main .page-header h1').textContent.trim(),
    notices: notices.length,
    apart,
    flush,
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "apart": [],
    "flush": [],
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_followup_or_data_to_fix_page_fits_and_passes_axe(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts") and UI-A-002 on
    the converted base: no classic sheet, no sideways scroll, nothing past
    the page column, no axe violation, the base's heading, each notice with
    its icon beside its text (UI-R-022), no two lines in a panel's body
    flush on each other, and the words only that state says."""
    heading, notices = PAGES[path]
    wrapper = WRAPPER.get(path, ".followup-page")
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT, wrapper) == EXPECTED | {
        "heading": heading,
        "notices": notices,
    }
    if path in SAYS:
        assert SAYS[path] in page.locator(wrapper).inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


def test_a_leader_and_staff_each_see_their_own_request_page(page, component_origin):
    """The reader-dependent parts of a request's page, drawn from the
    values the view's own calls give each reader (``reader_values``:
    ``can_tick``, ``is_leader``, the page's name), under each reader's own
    menu and session card. On a live request a leader gets the help line
    that Staff enter roster changes and "Return to Review in bulk"; Staff
    get the tick's help line and "Return to Ministry requests". On the
    same accepted join, which takes the roster tick, Staff get the tick
    and the leader gets none. This checks the template against those
    values; the authority itself (who may tick, a leader's scope) is the
    view's and its PostgreSQL tests'."""

    def reader():
        """The session card's name and role."""
        card = page.locator(".account")
        return (
            card.locator(".account-name").inner_text(),
            card.locator(".account-role").inner_text(),
        )

    open_page(page, component_origin, followup.LEADER_ITEM, width=1366)
    styled(page)
    assert reader() == ("Example, Lee", "Ministry leader")
    help_line = page.locator("#followup-state-help").inner_text()
    assert help_line.endswith("Staff enter roster changes in ParishSoft.")
    assert (
        page.locator(".followup-page > p > a").inner_text()
        == "Return to Review in bulk"
    )
    open_page(page, component_origin, followup.STAFF_ITEM, width=1366)
    styled(page)
    assert reader() == ("Example, Sam", "Staff")
    help_line = page.locator("#followup-state-help").inner_text()
    assert help_line.endswith("enter the change in ParishSoft by hand.")
    assert (
        page.locator(".followup-page > p > a").inner_text()
        == "Return to Ministry requests"
    )
    # The same accepted join: Staff get the tick, unset, ready to press.
    open_page(page, component_origin, followup.STAFF_ACCEPTED, width=1366)
    styled(page)
    assert reader() == ("Example, Sam", "Staff")
    roster = page.locator("#followup-roster")
    assert roster.count() == 1
    toggle = roster.locator("button[aria-pressed]")
    assert toggle.count() == 1 and toggle.get_attribute("aria-pressed") == "false"
    open_page(page, component_origin, followup.LEADER_ACCEPTED, width=1366)
    styled(page)
    assert reader() == ("Example, Lee", "Ministry leader")
    assert "This request is decided." in page.locator(".followup-page").inner_text()
    assert page.locator("#followup-roster").count() == 0
    assert "Entered by hand" not in page.locator(".followup-page").inner_text()


# Each section panel's left edge and top, in page order.
PANELS = """() => [...document.querySelectorAll('.data-to-fix-section')]
  .map((panel) => {
    const box = panel.getBoundingClientRect();
    return [Math.round(box.left), Math.round(box.top)];
  })"""


@pytest.mark.parametrize("width", [320, 1366])
def test_data_to_fix_panels_take_two_columns_where_they_fit(
    page, component_origin, width
):
    """At 1366 px the five section panels stand two to a row, in order (the
    second beside the first); at 320 px each takes its own row, one under
    another, every panel at the same left edge."""
    open_page(page, component_origin, fixes.PATH, width=width)
    styled(page)
    boxes = page.evaluate(PANELS)
    assert len(boxes) == 5
    lefts = {left for left, _top in boxes}
    if width == 1366:
        assert len(lefts) == 2 and boxes[1][1] == boxes[0][1], boxes
        assert boxes[1][0] > boxes[0][0] and boxes[2][1] > boxes[0][1], boxes
    else:
        assert len(lefts) == 1, boxes
        tops = [top for _left, top in boxes]
        assert tops == sorted(set(tops)), boxes
