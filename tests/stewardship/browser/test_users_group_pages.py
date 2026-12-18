"""The Users menu group's pages on the converted base (#3073).

A7 of #2420: Users, New and Edit user, and a user's Timeline (part 1), and
Signed-in sessions, Automation access and its approval page (part 2) stand
on admin-page.html in the family look. Each state here loads no ui-v1.css,
fits 1366 and 320 px with no sideways page scroll (the UI conventions'
"Product facts": every page works at 320 px; a wide table scrolls inside
its own region, UI-R-030), passes axe in light and dark (UI-A-002), and
keeps the heading the base draws with any About panel first after it
(after a refused form's summary; only the Automation pages keep one,
#3196). Every family notice has its icon beside its text
(UI-R-022), and every reserved line keeps its line while empty (UI-R-011).
Email Ministry leaders' See the email sample is drawn light in the dark
scheme, as the email is read. The pages' behaviour (deleting in place, the
review dialogs, the ParishSoft name lookup, the Family pledges designation,
the leaders' import and email, signing a session out, revoking, the
notices' acknowledgements and the approval's code gate) is
test_users_page.py's, test_leader_import_page.py's,
test_leader_emails_page.py's, test_leader_import_then_email.py's,
test_signed_in_sessions.py's, test_automation.py's and
test_editor_gates.py's, unchanged.
"""

import pytest

from . import automation_components as automation
from . import signed_in_components as signed_in
from . import user_components as users
from . import user_timeline_components as timelines
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_leader_import_then_email import import_ann
from .test_users_page import CUT
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

USERS = "Users"
NEW = "New user"
EDIT = "Edit user"
# The sample user's Name, the Timeline's heading.
NAMED = "Adams, Ann"
SESSIONS = "Signed-in sessions"
ACCESS = "Automation access"
APPROVAL = "Approve an automation session"
# Email leaders with no current campaign with Ministries.
UNAVAILABLE = users.EMAILS_UNAVAILABLE + users.EMAILS_TAB
# Each page state and its heading: Users on each of its three tabs (#3146):
# the users (sorted), with only the reader and with a Family pledges
# designation; the leaders to add, with none, with wide rows and with its
# leaders unread (the part's status notice); and the emails, with nobody's
# email to send (no current campaign with Ministries) and with a queued one;
# New user, blank and refused; Edit user for a Ministry leader with a
# disabled sign-in account, for the only Administrator (the roles locked) and
# for a designated Staff user; a user's Timeline, alone and as a Member of
# three Families; Signed-in sessions, and one whose Sign out found its
# session already ended; Automation access with its live sessions, with its
# ended ones too and with two automation notices; and the approval page's
# code entry, a refused code, the review and the approved result.
PAGES = {
    users.LIST: USERS,
    users.SINGLE: USERS,
    users.LIST_PLEDGES: USERS,
    users.LIST + users.LEADERS_TAB: USERS,
    users.SINGLE + users.LEADERS_TAB: USERS,
    users.LEADERS_WIDE + users.LEADERS_TAB: USERS,
    users.LEADERS_UNREAD + users.LEADERS_TAB: USERS,
    users.LIST + users.EMAILS_TAB: USERS,
    UNAVAILABLE: USERS,
    users.EMAILED + users.EMAILS_TAB: USERS,
    users.NEW: NEW,
    users.NEW_REFUSED_FORM: NEW,
    users.EDIT: EDIT,
    users.EDIT_ONLY: EDIT,
    users.EDIT_PLEDGES: EDIT,
    timelines.PAGE: NAMED,
    timelines.FAMILIES: NAMED,
    signed_in.PAGE: SESSIONS,
    signed_in.ALREADY_ENDED: SESSIONS,
    automation.ACCESS: ACCESS,
    automation.ACCESS + "?ended=yes": ACCESS,
    automation.NOTICES_PAGE + "?two=1": ACCESS,
    automation.APPROVAL: APPROVAL,
    automation.REFUSED: APPROVAL,
    automation.REVIEW: APPROVAL,
    automation.APPROVED: APPROVAL,
}
# The states that draw one family notice: Email Ministry leaders with no
# current campaign with Ministries (information), Edit user with a
# disabled sign-in account (danger) and the approval's review, whose
# warning to approve only a code you started is a danger notice.
NOTICED = {UNAVAILABLE, users.EDIT, automation.REVIEW}
# What only that state says, so a fixture that stops drawing its state
# fails here rather than passing on a page without it.
SAYS = {
    UNAVAILABLE: str(users.NO_CAMPAIGN),
    users.NEW_REFUSED_FORM: "Enter a name.",
    users.EDIT: "is disabled and can't sign in",
    users.EDIT_ONLY: "Sign-in activity",
    timelines.FAMILIES: "This Family's form records are unavailable right now",
    signed_in.PAGE: "zed@example.org",
    automation.ACCESS + "?ended=yes": "Your ended sessions",
    automation.NOTICES_PAGE + "?two=1": "A command was turned away",
    automation.APPROVAL: "Enter the user code",
    automation.REFUSED: "That code does not match a pending request",
    automation.REVIEW: "Approve only a code you started",
    automation.APPROVED: "can now act as you",
}

# The page's own layout, as test_parishsoft_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's (outside a table's or the tab
# row's own scroll region), the heading, whether the About panel (after any
# refused form's summary) follows the page header, how many family notices it
# draws, each family notice that lacks its icon or body or whose icon is not
# beside its text, and each reserved line that has no height.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .tabs-list, .visually-hidden'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const after = header.nextElementSibling;
  const notices = [...document.querySelectorAll('.users-page :is('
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
  const flat = [...document.querySelectorAll('.users-page :is(.review-outcome, '
    + '#users-delete-reason, #users-never-signed-in, #user-roles-reason, '
    + '[data-complete-hint], [data-names-help])')]
    .filter((el) => el.checkVisibility() && el.getBoundingClientRect().height < 1)
    .map((el) => el.id);
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: (after?.matches('[data-error-summary]') ? after.nextElementSibling : after)
      ?.matches('details[data-about-page]') ?? false,
    notices: notices.length,
    apart,
    flat,
  };
}"""

EXPECTED = {"classic": False, "sideways": False, "past": [], "apart": [], "flat": []}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_users_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts", UI-R-030) and
    UI-A-002 on the converted base: no classic sheet, no sideways scroll,
    nothing past the page column, no axe violation, the base's heading with
    any About panel right after it, each notice with its icon beside its
    text (UI-R-022), each reserved line holding its line (UI-R-011), and
    the words only that state says."""
    # The refused New user looks its address up again as it is shown, and
    # the suggestion would fill the blank Name and clear its refusal; held
    # unanswered, the page stays as the server drew it.
    page.route(f"**{users.NAMES}", lambda route: None)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == EXPECTED | {
        "heading": PAGES[path],
        # Only the Automation pages keep a panel; the others' went into
        # their help topics (#3196).
        "about": PAGES[path] in {ACCESS, APPROVAL},
        "notices": int(path in NOTICED),
    }
    if path in SAYS:
        assert SAYS[path] in page.locator(".users-page").inner_text()
    # The already-ended answer is a hidden line the dialog announces, which
    # inner_text cannot see; it must be drawn.
    if path == signed_in.ALREADY_ENDED:
        assert page.locator("[data-confirm-announce]").count() == 1
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each session table's scroll region at 1366 px: whether it scrolls
# sideways, and each row action whose right edge passes the region's
# visible box (0.5 px for subpixel rounding).
FIT = """(region) => {
  const box = document.querySelector('#' + region + ' .table-scroll');
  const right = box.getBoundingClientRect().left + box.clientLeft + box.clientWidth;
  return {
    scrolls: box.scrollWidth > box.clientWidth,
    hidden: [...box.querySelectorAll('.table-actions button')]
      .filter((b) => b.getBoundingClientRect().right > right + 0.5)
      .map((b) => b.textContent.trim() || b.title),
  };
}"""


@pytest.mark.parametrize(
    "path,width,regions",
    [
        # At 1280 the Linux image's wider fonts already made the live table
        # scroll before #3146 (34 px; 7 px with the shared 10rem floor), so
        # 1366 is the width it must fit.
        (automation.ACCESS + "?ended=yes", 1366, ("live-table", "ended-table")),
        (signed_in.PAGE, 1366, ("sessions-table",)),
    ],
)
def test_the_session_tables_fit_beside_the_sidebar(
    page, component_origin, path, width, regions
):
    """The UI conventions' "Table fit and row height": at laptop widths, beside
    the sidebar, each session table fits its panel with no sideways scroll,
    so every Revoke and Sign out is in view, with the fixture's long
    Administrator address and space-less label (cut short) and the ended
    table's How it ended wrapping between words (#3073). Measured in the
    Linux image too, whose fonts are wider than macOS's."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    for region in regions:
        assert page.evaluate(FIT, region) == {"scrolls": False, "hidden": []}, region
    if path.startswith(automation.ACCESS):
        # The long address really is in the table, cut short but whole in
        # its title and to screen readers.
        cell = page.locator("#live-table tbody .cell-ellipsis").filter(
            has_text=automation.OTHER_EMAIL
        )
        assert cell.get_attribute("title") == automation.OTHER_EMAIL
        assert cell.evaluate(CUT)


# The sample's computed colour scheme and background, and the page's
# surface token read in the page's own scheme, from a probe outside it.
SAMPLE = """() => {
  const sample = document.querySelector('#leader-review [data-email-sample]');
  const probe = document.createElement('span');
  probe.style.backgroundColor = 'var(--surface)';
  document.body.append(probe);
  const page = getComputedStyle(probe).backgroundColor;
  probe.remove();
  const style = getComputedStyle(sample);
  return {scheme: style.colorScheme, background: style.backgroundColor, page};
}"""
# Whether the step's Testing line has the warning notice's background, read
# from a probe in the same dialog (so in the same scheme).
WARNING = """() => {
  const dialog = document.querySelector('#leader-review');
  const probe = document.createElement('span');
  probe.style.backgroundColor = 'var(--warning-soft)';
  dialog.append(probe);
  const want = getComputedStyle(probe).backgroundColor;
  probe.remove();
  const line = dialog.querySelector('#leader-emails-testing');
  return {warning: getComputedStyle(line).backgroundColor === want};
}"""


@pytest.mark.parametrize("width", [320, 1366])
def test_the_leader_emails_sample_is_light_in_the_dark_scheme(
    page, component_origin, axe_source, width
):
    """Step 2 of 2 of an import (#2419) in the dark scheme: See the email
    sample opens on the email as it is read, in the light scheme (its own
    surface, not the dark page's), the step's place is its own line, the
    Testing line is a warning, the dialog passes axe, and nothing in it
    scrolls the page sideways."""
    page.emulate_media(color_scheme="dark", reduced_motion="reduce")
    import_ann(page, component_origin, width=width)
    dialog = page.locator("#leader-review")
    # The step's place is a line of its own over the step's words.
    assert (
        dialog.locator("[data-review-step]").evaluate(
            "node => getComputedStyle(node).display"
        )
        == "block"
    )
    # The Testing line is a family warning, as it was a classic one.
    assert page.evaluate(WARNING) == {"warning": True}
    dialog.get_by_text("See the email").click()
    visible(dialog.locator("[data-email-sample]"))
    found = page.evaluate(SAMPLE)
    assert found["scheme"] == "light"
    assert found["background"] != found["page"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
