"""The setup wizard's step pages on the converted base (#3075, slice 2).

Every page that draws the step bar, in the states the component pages draw,
loads no classic sheet (ui-v1.css, stepper-v1.css or setup-v1.css), fits
1366 and 320 px with no sideways page scroll and nothing past the page
column (the UI conventions' "Product facts"), passes axe in light and dark
(UI-A-002), and shows each notice with its icon beside its words (UI-R-022).
At 320 px the step bar's segments stay at least 24 px wide (WCAG 2.2 2.5.8):
the setup wizard's bar wraps into rows of eight there. The Off-site backups
step's folder link keeps room for its longest refusal at 320 and 390 px, so
a refusal that wraps moves nothing below, and at 320 px the step's buttons
stay put whichever refusal appears (UI-R-011). An action row outside
a form (the overview's Continue setup, a blocked step, the ParishSoft
organization wait) is spaced as the rows inside forms are. What each page
does is checked where it was before (test_setup_*.py,
test_admin_stepper_row.py and the others).
"""

import pytest

from parishkit.stewardship.accounts.setup_forms import BACKUP_FIELD_MISSING
from parishkit.stewardship.backup_drive import FOLDER_LINK_REFUSALS

from .conftest import NOW
from .setup_backup_components import SAVED as BACKUP_SAVED
from .setup_backup_components import STEP as BACKUP
from .setup_check_components import (
    CHECK_BLOCKED,
    CHECK_FAILED,
    CHECK_READY,
    CHECK_STALE,
    CHECK_WAITING,
    keep_start_manual,
)
from .setup_order_components import (
    FAILED,
    FINISH_READY,
    SLACK_FAILED,
    SLACK_STEP,
    UNAVAILABLE,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_live_status_in_place import answer_reads
from .waits import focused, has_attribute, has_count, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

BARE = "/refusal-setup-unavailable"
BEFORE_START = "/setup-before-start"
ELSEWHERE = "/setup-elsewhere"
ELSEWHERE_FINISHING = "/setup-elsewhere-finishing"
EXPIRED = "/setup-expired"
# Each step page, by its template, in the states that draw something of
# their own: a saved value, a wait, a result, a refusal.
PAGES = [
    BEFORE_START,
    ELSEWHERE,
    ELSEWHERE_FINISHING,
    "/setup",
    EXPIRED,
    "/setup-parish",
    "/setup-access",
    "/setup-mail",
    "/setup-slack",
    SLACK_STEP,
    "/setup-testing",
    "/setup-credential",
    "/setup-credential-slack",
    "/setup-credential-blocked",
    "/setup-organization-choice",
    "/setup-organization-wait",
    "/setup-source",
    CHECK_WAITING,
    CHECK_READY,
    CHECK_FAILED,
    CHECK_STALE,
    CHECK_BLOCKED,
    "/setup-mail-test",
    "/setup-mail-test-done",
    FAILED,
    "/setup-slack-test",
    SLACK_FAILED,
    "/setup-branding",
    "/setup-branding-saved",
    BACKUP,
    BACKUP_SAVED,
    "/setup-confirmation",
    "/setup-confirmation-unready",
    FINISH_READY,
    UNAVAILABLE,
    # Drawn without a live draft: no step bar (setup_views.page_error).
    BARE,
]
# The rows outside a form, and one inside a step's form to match.
OUTSIDE_FORM = ["/setup", CHECK_BLOCKED, "/setup-organization-wait"]
INSIDE_FORM = "/setup-parish"
# The older component pages that draw a step's own parts without the
# wizard's state, so without its bar: the bar is checked on each template's
# other pages above (setup_order_components and its kin draw it).
NO_BAR = {
    # No draft yet, or none left: the overview draws no bar.
    BEFORE_START,
    ELSEWHERE,
    ELSEWHERE_FINISHING,
    EXPIRED,
    "/setup-credential-slack",
    "/setup-credential-blocked",
    "/setup-organization-choice",
    "/setup-organization-wait",
    "/setup-source",
    "/setup-mail-test",
    "/setup-slack-test",
    "/setup-branding-saved",
    "/setup-confirmation",
    "/setup-confirmation-unready",
    BARE,
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every shown element whose right edge passes the page
# column's, every shown notice whose icon is missing or not beside its words
# (the invisible reserved copies, .reserve-ghost, are not shown), and the
# step bar's narrowest segment.
LAYOUT = """() => {
  const column = document.querySelector('main .page');
  const box = column.getBoundingClientRect();
  const shown = (el) => el.checkVisibility({visibilityProperty: true});
  const past = [...column.querySelectorAll('*')].filter(shown)
    .filter((el) => el.getBoundingClientRect().right > box.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const apart = [...column.querySelectorAll('.notice')].filter(shown)
    .filter((n) => !n.closest('.reserve-ghost'))
    .filter((n) => {
      const icon = n.querySelector(':scope > :is(.icon, .spinner)');
      const body = n.querySelector(':scope > .notice-body');
      if (!icon || !body) return true;
      const i = icon.getBoundingClientRect();
      const b = body.getBoundingClientRect();
      return !(i.width > 0 && i.right <= b.left && i.top < b.bottom);
    }).map((n) => n.textContent.trim().slice(0, 60));
  const segments = [...document.querySelectorAll('.setup-track a')]
    .map((a) => a.getBoundingClientRect().width);
  return {
    classic: [...document.styleSheets].some(
      (s) => /(ui|stepper|setup)-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    apart,
    bar: segments.length > 0,
    narrowest: Math.min(...segments) >= 24,
  };
}"""
FITS = {
    "classic": False,
    "sideways": False,
    "past": [],
    "apart": [],
    "bar": True,
    "narrowest": True,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", PAGES)
def test_each_step_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base, each notice with
    its icon, and a step bar whose segments stay tappable."""
    # Check parish data starts its check on arrival (#2271); this test of
    # how the page looks serves it without that mark, so it stays put.
    keep_start_manual(page)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == FITS | ({"bar": False} if path in NO_BAR else {})
    assert axe_violations(page, axe_source) == []
    assert problems == []


def test_the_start_page_shows_another_sign_ins_times_and_holds_start(
    page, component_origin
):
    """Setup in another sign-in (#3778): both times are drawn in the browser's
    own words, never the server's, and Start setup is unavailable but takes
    focus, described by its reason (UI-R-013, UI-R-018)."""
    from playwright.sync_api import expect

    open_page(page, component_origin, ELSEWHERE, width=1366)
    times = page.locator("[data-setup-elsewhere] time")
    has_count(times, 2)
    for time in times.all():
        # Waits for the page's script to rewrite the server's text.
        expect(time).not_to_have_text(time.get_attribute("datetime"))
        assert "2026" in time.inner_text() and "UTC" not in time.inner_text()
    start = page.get_by_role("button", name="Start setup")
    has_attribute(start, "aria-disabled", "true")
    start.focus()
    focused(start)
    reason = page.locator("#" + start.get_attribute("aria-describedby"))
    assert "in progress in another sign-in" in reason.inner_text()


def test_the_start_page_offers_start_once_the_other_setup_ends(page, component_origin):
    """The page re-reads itself (UI-R-012, #3778): when the other sign-in's
    setup has ended, its notice goes and Start setup is available, with the
    reader's focus kept on it and no page load."""
    page.clock.install(time=NOW)
    open_page(page, component_origin, ELSEWHERE, width=1366)
    page.evaluate("() => { window.stayed = true; }")
    start = page.get_by_role("button", name="Start setup")
    start.focus()
    reads = answer_reads(page, component_origin, ELSEWHERE, BEFORE_START)
    page.clock.fast_forward(31 * 1000)
    has_count(page.locator("[data-setup-elsewhere]"), 0)
    has_attribute(start, "type", "submit")
    assert start.get_attribute("aria-disabled") is None
    focused(start)
    assert page.evaluate("() => window.stayed") is True
    assert len(reads) == 1


# The folder link's reserved error line: its height empty, then holding
# ``text``, put back empty after.
SAY = """([id, text]) => {
  const list = document.getElementById(id + '_error');
  const line = list.parentElement;
  const empty = line.getBoundingClientRect().height;
  list.hidden = false;
  const item = document.createElement('li');
  item.textContent = text;
  list.replaceChildren(item);
  const said = line.getBoundingClientRect().height;
  list.hidden = true;
  list.replaceChildren(document.createElement('li'));
  return [empty, said];
}"""


@pytest.mark.parametrize("width", [320, 390])
def test_each_folder_link_refusal_fits_its_reserved_line(page, component_origin, width):
    """UI-R-011: the Off-site backups step's folder link keeps room for the
    longest refusal it can say (its error_sizes), so one that wraps on a
    phone moves nothing below."""
    open_page(page, component_origin, BACKUP_SAVED, width=width)
    styled(page)
    for text in (*FOLDER_LINK_REFUSALS, BACKUP_FIELD_MISSING["folder_link"]):
        empty, said = page.evaluate(SAY, ["id_folder_link", str(text)])
        assert said == pytest.approx(empty, abs=0.5), text


# Where the step's action-row controls sit (each one's x and y, in one flat
# list) with the folder link's error line empty, then holding ``text``; the
# line is put back empty after.
BUTTONS = """(text) => {
  const list = document.getElementById('id_folder_link_error');
  const where = () => [...document.querySelectorAll(
    '.setup-actions :is(a, button)')].flatMap((control) => {
    const box = control.getBoundingClientRect();
    return [box.x, box.y];
  });
  const empty = where();
  list.hidden = false;
  const item = document.createElement('li');
  item.textContent = text;
  list.replaceChildren(item);
  const said = where();
  list.hidden = true;
  list.replaceChildren(document.createElement('li'));
  return [empty, said];
}"""


def test_the_backup_steps_buttons_stay_put_for_its_refusals(page, component_origin):
    """UI-R-011 (#3409): at 320 px, where the folder link's refusals wrap,
    Back and Save and continue stay where they are whichever refusal
    appears, as the Off-site backups page's Save does. Every refusal is
    tried, since the longest in characters need not wrap tallest."""
    open_page(page, component_origin, BACKUP_SAVED, width=320)
    styled(page)
    for refusal in (*FOLDER_LINK_REFUSALS, BACKUP_FIELD_MISSING["folder_link"]):
        empty, said = page.evaluate(BUTTONS, str(refusal))
        assert len(empty) == 4  # Back and Save and continue
        assert said == pytest.approx(empty, abs=0.5), refusal


# Each action row on the page: whether it sits in a form, and its margins.
ROWS = """() => [...document.querySelectorAll('.setup-actions')].map((row) => {
  const style = getComputedStyle(row);
  return [Boolean(row.closest('form')), style.marginTop, style.marginBottom];
})"""


@pytest.mark.parametrize("path", OUTSIDE_FORM)
def test_an_action_row_outside_a_form_is_spaced_as_one_inside(
    page, component_origin, path
):
    """The step pages' action row keeps the stepper row's own margins
    (stewardship-stepper.css) where it is a direct part of the page, not
    the page's narrower gap between its parts (stewardship-setup.css), so
    its divider sits as far below the words above as on every other step."""
    keep_start_manual(page)
    open_page(page, component_origin, INSIDE_FORM, width=1366)
    styled(page)
    inside = page.evaluate(ROWS)
    open_page(page, component_origin, path, width=1366)
    styled(page)
    outside = page.evaluate(ROWS)
    assert [in_form for in_form, *_ in inside] == [True]
    assert outside == [[False, *inside[0][1:]]]
