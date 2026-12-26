"""A table's visually hidden words stay inside its scroll region (#2960).

A wide table scrolls inside its own ``.table-scroll`` box (UI-R-030). Its
cells may hold visually hidden words (a status read out after a name, a
sort heading's order, a test link's email name), which ``.visually-hidden``
positions absolutely. With no positioned ancestor their containing block
is the page, so they escape the box's overflow clip and widen a phone's
page. stewardship-parts.css positions the box on every converted page, once,
in place of the page-by-page copies (Pages and emails, the schedule pages).

At 320 px, on one state of each converted page whose table cells hold such
words, every laid-out hidden word's containing block is inside its table's
box and the page does not scroll sideways. A second check reads every
converted component page and fails if one with such words is not listed,
so a page converted later joins (as Go live's Testing responses list did).
"""

import pytest

from .go_live_families_components import PATH as GO_LIVE_FAMILIES
from .test_admin_notices import open_page
from .waits import styled, visible

ENGINES = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
CHROMIUM = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)

# One state of each converted page whose table cells hold visually hidden
# words (the widest state where there is one), with its heading.
PAGES = {
    # Pages and emails: the emails' tables, in their tab (#1063).
    "/content-catalog?tab=emails": "Pages and emails",
    # Users: its tabs' three tables (#3146), the users, the ParishSoft
    # Ministry leaders without a user and Email Ministry leaders, sorted by
    # heading (#3073).
    "/users": "Users",
    "/users?tab=leaders": "Users",
    "/users?tab=emails": "Users",
    # Signed-in sessions and Automation access with its ended sessions,
    # each sort heading's order (#3073, part 2).
    "/admin/users/sessions/": "Signed-in sessions",
    "/admin/users/automation/?ended=yes": "Automation access",
    # The schedule pages: the schedule list, its dates pane and Edit, the
    # table of sends, and the wizard's Suggested report emails.
    "/schedule-list-long-names": "Dates and mail schedules",
    "/schedule-dates-past-long-names": "Dates and mail schedules",
    "/schedule-editor": "Dates and mail schedules",
    "/schedule-settings": "Dates and mail schedules",
    "/schedule-table": "Dates and mail schedules",
    "/campaign-stepper-schedules": "Dates and mail schedules",
    "/campaign-stepper-suggested": "Dates and mail schedules",
    # The Campaign calendar's month and week grids (calendar-v1.js draws
    # them) and its list of sends.
    "/schedule-calendar-events": "Campaign calendar",
    "/schedule-calendar?view=week&week=2054-10-11": "Campaign calendar",
    # Mail.
    "/deliveries-names": "Sent mail",
    "/delivery-refusals-bounce": "Refused addresses",
    "/presence": "Families on the form now",
    "/daily-digest-wide": "Daily campaign digest — November 2, 2026",
    # System: Accept this change once's example Families (a nested caption).
    "/system-health-accept-preview": "System health",
    # System logs: the Level column's words (#3074).
    "/logs": "System logs",
    # Background work and a task's history: the State column's badges (#3074).
    "/background-states": "Background work",
    "/background-task-failed": "Background task",
    # The worklists.
    "/review-worklist": "Review worklist",
    "/census-changes": "Census changes",
    "/information": "Additional information",
    "/limitations-report": "Limitations",
    "/ministry-requests-entry": "Ministry requests",
    "/ministry-requests-leader": "Review in bulk",
    "/pledges-wide": "Pledges",
    "/memberships-to-renew-every-status": "Memberships to renew",
    "/admin/reports/question-answers/": "Answers to your questions",
    "/review-wizard-pledge-wide": (
        "Family: Squyres, Jeff and Tracy (DUID 4123, envelope 312)"
    ),
    # The Reports tables.
    "/response-dashboard": "Response dashboard",
    "/participation-long": "Response dashboard",
    "/financial-wide": "Financial stewardship",
    "/family-directory": "Campaign Family directory",
    "/postal-directory": "Campaign Family directory",
    "/timeline-wide": "Adams, Ann",
    "/hub-pledge-wide": "Adams, Ann",
    # Go live's Testing responses list (#2775 part 5 converted it).
    GO_LIVE_FAMILIES: "Testing responses",
    # The Parish data group's ParishSoft pages (#3072): the newest check's
    # table and the Families the form cannot open, sorted by heading.
    "/publication-checked": "Update ParishSoft",
    "/admin/system/source-form/": "Families the form cannot open",
    # Hosted files (#3072, slice 3): the file table, sorted by heading.
    "/hosted-files": "Hosted files",
    # Ministries (#3072, slice 2): the Leaders and Leaders by Ministry
    # tabs' tables, sorted by heading.
    "/ministries-leaders?tab=leaders": "Ministries",
    "/ministries-leaders?tab=by-ministry": "Ministries",
    # Past campaigns (#3072, slice 4): the imported campaigns, sorted by
    # heading, with their row actions.
    "/past-campaigns": "Past campaigns",
    # Try this email as real Families: the Chosen Families table (#3227).
    "/family-test-chosen-one": "Try this email as real Families",
}
# The pages whose grids the page script draws after load.
DRAWN = {
    "/schedule-calendar-events": "table.calendar-month",
    "/schedule-calendar?view=week&week=2054-10-11": "table.calendar-month",
}
# Visually hidden words in a table's cell, inside its scroll region.
WORDS = ".table-scroll :is(td, th) :is(.visually-hidden, .setup-sr-only)"

# Each laid-out hidden word (one in a hidden row has no offsetParent) whose
# containing block, its offsetParent, is outside its scroll region; and
# whether the page scrolls sideways.
ESCAPES = """(words) => {
  const laid = [...document.querySelectorAll(words)].filter((el) => el.offsetParent);
  return {
    words: laid.length,
    escaped: laid
      .filter((el) => !el.closest('.table-scroll').contains(el.offsetParent))
      .map((el) => el.textContent.trim().slice(0, 30))
      .slice(0, 5),
    sideways: document.documentElement.scrollWidth
      > document.documentElement.clientWidth,
  };
}"""

# The heading of a converted page (one that links stewardship-parts.css)
# whose table cells hold visually hidden words, or null. DOMParser builds
# the document without loading or running anything.
CASE = """([html, words]) => {
  const doc = new DOMParser().parseFromString(html, 'text/html');
  if (!doc.querySelector('link[href*="stewardship-parts.css"]')) return null;
  if (!doc.querySelector(words)) return null;
  return doc.querySelector('main h1')?.textContent.replace(/\\s+/g, ' ').trim() ?? '';
}"""


@ENGINES
@pytest.mark.parametrize("path", sorted(PAGES))
def test_hidden_words_stay_inside_their_tables_box(page, component_origin, path):
    """UI-R-030 at 320 px: each hidden word in a table's cell is clipped by
    the table's box, never the page's, and the page does not scroll
    sideways."""
    open_page(page, component_origin, path, width=320)
    styled(page)
    if path in DRAWN:
        visible(page.locator(DRAWN[path]).first)
    result = page.evaluate(ESCAPES, WORDS)
    assert result.pop("words") > 0, "no hidden words in a table: not a case any more"
    assert result == {"escaped": [], "sideways": False}


@CHROMIUM
def test_every_converted_page_with_hidden_words_in_a_table_is_checked(
    page, component_responses
):
    """Each converted component page whose table cells hold visually hidden
    words has its heading among PAGES', and each listed state is still
    such a page."""
    responses, _ = component_responses
    headings = {}
    for path, (media, body, *_rest) in responses.items():
        # Only pages that could be a case reach the browser's parser.
        if media == "text/html" and "table-scroll" in body and "parts.css" in body:
            heading = page.evaluate(CASE, [body, WORDS])
            if heading is not None:
                headings[path] = heading
    assert {path: headings.get(path) for path in PAGES} == PAGES
    assert sorted(set(headings.values()) - set(PAGES.values())) == []
