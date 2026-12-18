"""The Parish data group's Ministries page on the converted base (#3072).

A6 of #2420, slice 2: Ministries, with its Catalog, Leaders and Leaders by
Ministry tabs, stands on admin-page.html in the family look. Each state
here loads no ui-v1.css, fits 1366 and 320 px with no sideways page scroll
(the UI conventions' "Product facts": every page works at 320 px; a wide
table scrolls inside its own region, UI-R-030), passes axe in light and
dark (UI-A-002), and keeps the heading the base draws with no About panel
after it (its words are in the ministries help topic, #3196). The tab row
is the family's: one line that scrolls sideways inside its own box at
320 px, the chosen tab marked by the accent. A long value cut short shows
whole in its title (UI-R-030), and the tabs still work by keyboard in
place, the chosen tab in the address.
The tabs' other behaviour (each tab opened in place, the tables' sorting,
the export rows) is test_ministry_leaders_tabs.py's, unchanged.
"""

import pytest

from . import ministry_leaders_components as ministries
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import eventually, focused, has_attribute, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGE = ministries.PAGE
# Each state: the Catalog (the fixture's own, the admin-shell fixture's, with
# the campaign's selections linked, with no Ministries yet and with a search
# that matches none), the Leaders and Leaders by Ministry tabs (with rows,
# with no current campaign, and while the leaders cannot be read).
STATES = (
    PAGE,
    "/ministries",
    ministries.CAMPAIGN,
    ministries.EMPTY,
    ministries.FILTERED,
    f"{PAGE}?tab=leaders",
    f"{PAGE}?tab=by-ministry",
    f"{ministries.NONE}?tab=leaders",
    f"{ministries.NONE}?tab=by-ministry",
    f"{ministries.UNREADABLE}?tab=leaders",
    f"{ministries.UNREADABLE}?tab=by-ministry",
)
# What only that state says, so a fixture that stops drawing its state
# fails here rather than passing on a page without it.
SAYS = {
    ministries.CAMPAIGN: "Choose this campaign's Ministries in",
    ministries.EMPTY: "No Ministries yet.",
    ministries.FILTERED: "No Ministries match these filters.",
    f"{PAGE}?tab=leaders": "1 leader isn't a user yet",
    f"{PAGE}?tab=by-ministry": "No leader with a usable email in ParishSoft",
    f"{ministries.NONE}?tab=leaders": "there is no current campaign",
    f"{ministries.NONE}?tab=by-ministry": "there is no current campaign",
    f"{ministries.UNREADABLE}?tab=leaders": "could not be read just now",
    f"{ministries.UNREADABLE}?tab=by-ministry": "could not be read just now",
}

# The page's own layout, as test_parishsoft_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's (outside a table's or the tab
# row's own scroll box), the heading, whether the About panel follows the
# page header, whether the tab row stays on one line, whether the chosen
# tab is marked in the accent, and each cut-short value with no title.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .tabs-list, .visually-hidden'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const tabs = [...document.querySelectorAll('.ministries-page [role=tab]')];
  const probe = document.createElement('span');
  probe.style.color = 'var(--accent)';
  document.body.append(probe);
  const accent = getComputedStyle(probe).color;
  probe.remove();
  const chosen = document.querySelector('.ministries-page [aria-selected=true]');
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: header.nextElementSibling?.matches('details[data-about-page]') ?? false,
    oneLine: new Set(tabs.map((tab) => tab.offsetTop)).size === 1,
    marked: getComputedStyle(chosen).borderBottomColor === accent,
    untitled: [...document.querySelectorAll('.ministries-page .cell-ellipsis')]
      .filter((el) => el.title !== el.textContent.trim())
      .map((el) => el.textContent.trim().slice(0, 30)),
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "heading": "Ministries",
    "about": False,
    "oneLine": True,
    "marked": True,
    "untitled": [],
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", STATES)
def test_the_ministries_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts", UI-R-030) and
    UI-A-002 on the converted base: no classic sheet, no sideways scroll,
    nothing past the page column, no axe violation, the base's heading with
    no About panel after it (#3196), the family's tab row on one line with
    the chosen tab marked, each cut-short value whole in its title, and the
    words only that state says."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == EXPECTED
    if path in SAYS:
        assert SAYS[path] in page.locator(".ministries-page").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


# The tab row's top in the document, and the address.
ROW_TOP = (
    "document.querySelector('[role=tablist]').getBoundingClientRect().top"
    " + window.scrollY"
)
ADDRESS = "location.pathname + location.search"


@pytest.mark.parametrize("width", [320, 1366])
def test_the_tabs_work_by_keyboard_in_place(page, component_origin, width):
    """On the converted base the tabs keep their keyboard (manual
    activation: an arrow moves focus, Enter chooses) and act in place
    (UI-R-010): the chosen tab is in the address, its panel is fetched
    into the page, and neither the page nor the tab row moves."""
    open_page(page, component_origin, PAGE, width=width)
    styled(page)
    page.evaluate("document.querySelector('h1').dataset.mark = 'kept'")
    top = page.evaluate(ROW_TOP)
    catalog = page.locator("#ministry-tabs-tab-catalog")
    leaders = page.locator("#ministry-tabs-tab-leaders")
    catalog.focus()
    page.keyboard.press("ArrowRight")
    focused(leaders)
    has_attribute(catalog, "aria-selected", "true")
    page.keyboard.press("Enter")
    has_attribute(leaders, "aria-selected", "true")
    panel = page.locator("#ministry-tabs-panel-leaders")
    visible(panel.get_by_text("Ministry leaders and the Ministries they lead"))
    eventually(page, ADDRESS, PAGE + "?tab=leaders")
    assert page.locator("#ministry-tabs-panel-catalog").is_hidden()
    assert page.evaluate("document.querySelector('h1').dataset.mark") == "kept"
    assert page.evaluate(ROW_TOP) == top
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
