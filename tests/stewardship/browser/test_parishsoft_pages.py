"""The Parish data group's ParishSoft pages on the converted base (#3072).

A6 of #2420, slice 1: Update ParishSoft, and Families the form cannot open
with its refusal page, stand on admin-page.html in the family look. Each
state here loads no ui-v1.css, fits 1366 and 320 px with no sideways page
scroll (the UI conventions' "Product facts": every page works at 320 px;
a wide table scrolls inside its own region, UI-R-030), passes axe in light
and dark (UI-A-002), and keeps the heading the base draws, with no About
panel after it (its help is the Help control's topic, #3196; a refusal page
is drawn bare, as the view renders it). Every family notice has its icon
beside its text (UI-R-022), and every reserved line keeps its line while
empty (UI-R-011). Their behaviour (Check ParishSoft in place, the check's
and the update's live status, the review dialogs, the table's paging and
sorting) is test_census_publication.py's and test_source_form.py's, unchanged.
"""

import pytest

from . import live_status_components as live
from . import publication_components as publication
from .source_form_components import PATH as SOURCE_FORM
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

UPDATE = "Update ParishSoft"
LIST = "Families the form cannot open"
REFUSED = "Families the form cannot open: unavailable"
NO_CAMPAIGN = "/source-form-no-campaign"
# Each page state and its heading: Update ParishSoft idle, with a check
# requested, checked (the plan's table with Update), checked in Testing
# mode, with a Ready change for a Member no longer in their Family, with a
# failed check (generally, and because ParishSoft's contact read is not
# confirmed), switched off, with an update running elsewhere, with an
# hour-old check, updating, updated and stopped (Run again); the list, its
# empty state, the page with no current campaign and its two refusals.
PAGES = {
    publication.PUBLICATION: UPDATE,
    publication.REQUESTED: UPDATE,
    publication.CHECKED: UPDATE,
    publication.TESTING: UPDATE,
    publication.AWAY: UPDATE,
    publication.CHECK_FAILED: UPDATE,
    publication.CHECK_UNCONFIRMED: UPDATE,
    publication.OFF: UPDATE,
    publication.RUNNING: UPDATE,
    publication.EXPIRED: UPDATE,
    publication.UPDATING: UPDATE,
    publication.UPDATED: UPDATE,
    publication.STOPPED: UPDATE,
    SOURCE_FORM: LIST,
    "/source-form-none": LIST,
    NO_CAMPAIGN: LIST,
    "/source-form-error-400": REFUSED,
    "/source-form-error-503": REFUSED,
}
REFUSALS = {"/source-form-error-400", "/source-form-error-503"}
# The states that draw one family notice (with its tone, icon and body):
# switched off (information), the Testing-mode check (warning), each
# refusal (error or warning) and a check or update that failed, whose
# status panel says so in the error notice (#3100).
NOTICED = {
    publication.OFF,
    publication.TESTING,
    publication.CHECK_FAILED,
    publication.CHECK_UNCONFIRMED,
    publication.STOPPED,
} | REFUSALS
# What only that state says, so a fixture that stops drawing its state
# fails here rather than passing on a page without it.
SAYS = {
    publication.TESTING: "Testing mode: ParishSoft was checked",
    publication.AWAY: "for a Member no longer in their Family in ParishSoft",
    publication.CHECK_FAILED: "This check failed, so nothing was planned.",
    publication.CHECK_UNCONFIRMED: "contact details cannot be checked yet",
    NO_CAMPAIGN: "There is no current campaign",
}

# The page's own layout, as test_schedule_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's (outside a table's own scroll
# region), the heading, whether the About panel follows the page header,
# whether the page is drawn bare (no sidebar or breadcrumbs), how many
# family notices it draws, each family notice that lacks its icon or body
# or whose icon is not beside its text, and each reserved line that has no
# height.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const notices = [...document.querySelectorAll('.parishsoft-page :is('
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
  const flat = [...document.querySelectorAll('.parishsoft-page .reserve-line')]
    .filter((el) => el.getBoundingClientRect().height < 1)
    .map((el) => el.id);
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: header.nextElementSibling?.matches('details[data-about-page]') ?? false,
    bare: document.querySelector('[data-shell]').classList.contains('shell-bare'),
    notices: notices.length,
    apart,
    flat,
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "about": False,
    "apart": [],
    "flat": [],
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_parishsoft_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts", UI-R-030) and
    UI-A-002 on the converted base: no classic sheet, no sideways scroll,
    nothing past the page column, no axe violation, the base's heading with
    no About panel after it (a refusal drawn bare), each
    notice with its icon beside its text (UI-R-022), each reserved line
    holding its line (UI-R-011), and the words only that state says."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == EXPECTED | {
        "heading": PAGES[path],
        "bare": path in REFUSALS,
        "notices": int(path in NOTICED),
    }
    if path in SAYS:
        assert SAYS[path] in page.locator(".parishsoft-page").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


# The pages that draw a Background task's progress bar on the converted
# base: Update ParishSoft's update run, under way and stopped, and Refresh
# from ParishSoft's run, part-way through saving and finished.
BARS = (publication.UPDATING, publication.STOPPED, live.REFRESH_RUNNING)
BARS += ("/live-refresh-finished",)

# Each task progress bar's computed look: its appearance, whether it is
# wider than the browser's own bar (about 160 px), and whether its track is
# the family's sunken surface, read from a probe so the comparison is in
# the browser's own colour syntax. The fill is a pseudo-element's, which
# getComputedStyle cannot read; these tell the family's bar from the
# browser's.
BAR = """() => {
  const probe = document.createElement('span');
  probe.style.color = 'var(--surface-sunken)';
  document.body.append(probe);
  const track = getComputedStyle(probe).color;
  probe.remove();
  return [...document.querySelectorAll('[data-live-status="task"] progress')]
    .map((bar) => {
      const style = getComputedStyle(bar);
      return {
        appearance: style.appearance,
        wide: bar.getBoundingClientRect().width > 200,
        track: style.backgroundColor === track,
      };
    });
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", BARS)
def test_a_background_tasks_progress_bar_is_the_familys(
    page, component_origin, path, scheme
):
    """A Background task's progress bar on a converted page is the stat
    tiles' bar (stewardship-parts.css), filled with the accent as the UI
    conventions' product layer contract asks, not the browser's own: no
    native appearance, the panel's width, the sunken track (#3072)."""
    # The running refresh polls its run's status, which the fixture server
    # answers with another state; held unanswered, the page keeps the run
    # part-way through saving while the bar is read.
    page.route(f"**{live.TASK_STATUS}*", lambda route: None)
    open_page(page, component_origin, path, width=1366, scheme=scheme)
    styled(page)
    assert page.evaluate(BAR) == [{"appearance": "none", "wide": True, "track": True}]
