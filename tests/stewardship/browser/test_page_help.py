"""An Admin page's Help control opens its topic in the shared panel (#3196).

On an Admin page (Share options) Help opens the page's own topic, read
passively, beside the page, which moves nothing; on a review wizard page it
opens the topic at the page's section, and the control leaves the wizard's
fixed heading lines where they were; Escape, Close or Help closes it and
gives focus back to the control; the remembered panel comes back on the next
page, at that page's topic, without taking focus, an Admin error page
included, which keeps the failed page's Help control to give focus back to.
At 320 px it is a full-width sheet and at 1366 px it floats; in both schemes
the page with the panel open is free of WCAG 2.2 AA violations. The panel's
own behaviour is the shared component's (test_help_panel_component). A
topic's link to a page the menu greys out is the greyed control there too,
with its tip (#3202).
"""

from urllib.parse import urlsplit

import pytest

from . import (
    automation_components,
    background_components,
    data_to_fix_components,
    live_status_components,
    log_components,
    publication_components,
    source_form_components,
    system_health_components,
)
from .artwork_components import HELP_PAGE as IMAGES_HELP
from .branding_components import HELP_PAGE as LOGOS_HELP
from .campaign_create_components import HELP_PAGE as CREATE_HELP
from .campaign_settings_components import HELP_PAGE as SETTINGS_HELP
from .campaign_test_components import HELP_PAGE as CAMPAIGN_MAIL_HELP
from .census_components import HELP_PAGE as CENSUS_HELP
from .comparison_components import HELP_PAGE as COMPARISON_HELP
from .content_catalog_components import HELP_PAGE as CATALOG_HELP
from .content_page_components import EDITOR_HELP
from .delivery_components import HELP_PAGES as DELIVERY_HELP
from .digest_components import HELP_PAGE as DIGEST_HELP
from .directory_components import HELP_PAGE as DIRECTORY_HELP
from .family_test_components import HELP_PAGE as FAMILY_TEST_HELP
from .financial_components import HELP_PAGE as FINANCIAL_HELP
from .followup_components import HELP_PAGES, ITEM, LEADER, REQUESTS
from .go_live_components import CONFIRM, GO_LIVE, PREPARE, PRODUCTION
from .go_live_components import HELP_PAGES as GO_LIVE_HELP
from .go_live_families_components import HELP_PAGE as GO_LIVE_FAMILIES_HELP
from .held_emails_components import HELP_PAGE as HELD_HELP
from .hosted_file_components import HELP_PAGE as HOSTED_HELP
from .in_place_components import PRESENCE_HELP
from .information_components import HELP_PAGES as INFORMATION_HELP
from .information_components import ITEM as INFORMATION_ITEM
from .information_components import PATH as INFORMATION
from .integration_dialog_components import BACKUP_KEY_HELP
from .integration_page_components import HELP_GOOGLE as GOOGLE_HELP
from .integration_page_components import HELP_LIST as INTEGRATIONS_HELP
from .integration_page_components import HELP_PARISHSOFT as PARISHSOFT_HELP
from .limitations_components import HELP_PAGE as LIMITATIONS_HELP
from .ministry_leaders_components import HELP_PAGE as MINISTRIES_HELP
from .page_help_components import (
    CONVERTED,
    ERROR,
    GREYED,
    PARISH,
    REVIEW,
    REVIEW_WITHOUT,
    TOPICS,
    answer,
)
from .past_campaign_components import HELP_PAGE as PAST_HELP
from .pause_components import HELP_PAGE as PAUSE_HELP
from .pledges_components import HELP_PAGE as PLEDGES_HELP
from .reminder_workgroup_components import HELP_PAGE as WORKGROUP_HELP
from .report_email_copy_components import HELP_ITEM as REPORT_ITEM_HELP
from .report_email_copy_components import HELP_PAGE as REPORT_COPY_HELP
from .report_email_editor_components import HELP_PAGE as REPORT_ENTRY_HELP
from .report_emails_components import HELP_PAGE as REPORT_EMAILS_HELP
from .response_dashboard_components import HELP_PAGE as DASHBOARD_HELP
from .restore_review_components import PAGE as RESTORE_REVIEW
from .review_wizard_components import HELP_HOME_PATH, HELP_START_PATH
from .schedule_list_components import HELP_PAGES as SCHEDULE_HELP
from .send_history_components import HELP_PAGE as SEND_HISTORY_HELP
from .send_progress_components import HELP_PAGE as MAIL_QUEUE_HELP
from .setup_help_components import FINISHING as SETUP_FINISHING
from .setup_help_components import GOOGLE as SETUP_GOOGLE
from .setup_help_components import OVERVIEW as SETUP_OVERVIEW
from .setup_help_components import PARISH as SETUP_PARISH
from .signed_in_components import HELP_PAGE as SESSIONS_HELP
from .test_help_centre import check_borders, step_above
from .timeline_components import HELP_PAGE as TIMELINE_HELP
from .user_components import HELP_LIST as USERS_HELP
from .user_components import HELP_NEW as USER_NEW_HELP
from .user_timeline_components import HELP_PAGE as USER_TIMELINE_HELP
from .waits import (
    eventually,
    focused,
    has_attribute,
    has_class,
    hidden,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The pages batches of #3196 retired the About panels of: each page's
# topic, its title and the section its Help opens at (None: the top).
# Batch 1's Ministry leader pages first.
RETIRED = {
    HELP_PAGES[REQUESTS]: ("ministry-requests", "Ministry requests", None),
    HELP_PAGES[LEADER]: ("ministry-requests", "Ministry requests", None),
    HELP_PAGES[ITEM]: ("ministry-requests", "Ministry requests", "request"),
    HELP_START_PATH: ("review-one-at-a-time", "Review one at a time", None),
    HELP_HOME_PATH: ("start-page", "Your start page", None),
}
# Batch 2's pages: the Staff review lists, and an Information request's page.
RETIRED |= {
    CENSUS_HELP: ("census-changes", "Census changes", None),
    INFORMATION_HELP[INFORMATION]: (
        "additional-information",
        "Additional information",
        None,
    ),
    INFORMATION_HELP[INFORMATION_ITEM]: (
        "additional-information",
        "Additional information",
        "request",
    ),
    LIMITATIONS_HELP: ("limitations", "Limitations", None),
    PLEDGES_HELP: ("pledges", "Pledges", None),
}
# Batch 3's pages: the Staff reports.
RETIRED |= {
    COMPARISON_HELP: ("campaign-comparison", "Campaign comparison", None),
    DIRECTORY_HELP: ("family-directory", "Campaign Family directory", None),
    FINANCIAL_HELP: ("financial-stewardship", "Financial stewardship", None),
    DASHBOARD_HELP: ("response-dashboard", "Response dashboard", None),
    TIMELINE_HELP: ("timeline", "Timeline", None),
}
# The Integrations and parish settings pages (IT staff's) and the Report
# emails pages.
RETIRED |= {
    INTEGRATIONS_HELP: ("integrations", "Integrations", None),
    GOOGLE_HELP: ("integrations", "Integrations", None),
    PARISHSOFT_HELP: ("connect-parishsoft", "Connect ParishSoft", None),
    BACKUP_KEY_HELP: ("backup-encryption-key", "Backup encryption key", None),
    LOGOS_HELP: ("parish-logos", "Parish logos", None),
    REPORT_EMAILS_HELP: ("report-emails", "Report emails", None),
    REPORT_ENTRY_HELP: ("report-email-entry", "New and Edit report email", None),
    REPORT_COPY_HELP: ("report-emails", "Report emails", "copy"),
    REPORT_ITEM_HELP: ("report-emails", "Report emails", "request"),
}
# Batch 4's pages: the mail pages.
RETIRED |= {
    CAMPAIGN_MAIL_HELP: ("pages-and-emails", "Pages and emails", "test"),
    FAMILY_TEST_HELP: ("pages-and-emails", "Pages and emails", "chosen"),
    SEND_HISTORY_HELP: ("family-email-history", "Family email history", None),
    PAUSE_HELP: ("pause-and-resume-mail", "Pause and resume mail", None),
    HELD_HELP: ("held-emails", "Held emails", None),
    MAIL_QUEUE_HELP: ("mail-queue", "Mail queue", None),
    DIGEST_HELP: ("report-emails", "Report emails", "daily"),
    WORKGROUP_HELP: ("no-reminders-workgroup", "No-reminders WorkGroup", None),
    DELIVERY_HELP["/deliveries"][0]: ("sent-mail", "Sent mail", None),
    DELIVERY_HELP["/delivery"][0]: ("sent-mail", "Sent mail", "one"),
    DELIVERY_HELP["/delivery-refusals"][0]: (
        "refused-addresses",
        "Refused addresses",
        None,
    ),
    DELIVERY_HELP["/delivery-refusal"][0]: (
        "refused-addresses",
        "Refused addresses",
        "clear",
    ),
}
# Batch 5's pages: the schedule pages, the Users group's and Families on the
# form now. The date-change review is the list's own address, so its Help
# opens the topic at its top, as the list's does.
SCHEDULE_TITLES = {
    "mail-schedules": "Dates and mail schedules",
    "campaign-calendar": "Campaign calendar",
}
RETIRED |= {
    address: (slug, SCHEDULE_TITLES[slug], None)
    for address, slug in SCHEDULE_HELP.values()
}
RETIRED |= {
    USERS_HELP: ("users", "Users", None),
    USER_NEW_HELP: ("users", "Users", "change"),
    USER_TIMELINE_HELP: ("users", "Users", "timeline"),
    SESSIONS_HELP: ("signed-in-sessions", "Signed-in sessions", None),
    PRESENCE_HELP: ("family-portal", "The Family portal", "presence"),
}
# Batch 6's pages: Campaign setup and the Parish data pages it uses.
RETIRED |= {
    CREATE_HELP: ("campaign-settings", "Campaign settings", "create"),
    SETTINGS_HELP: ("campaign-settings", "Campaign settings", None),
    CATALOG_HELP: ("pages-and-emails", "Pages and emails", None),
    EDITOR_HELP: ("pages-and-emails", "Pages and emails", None),
    IMAGES_HELP: ("campaign-images", "Campaign images", None),
    HOSTED_HELP: ("hosted-files", "Hosted files", None),
    PAST_HELP: ("past-campaigns", "Past campaigns", None),
    MINISTRIES_HELP: ("ministries", "Ministries", None),
    "/page-help/family-portal": ("family-portal", "The Family portal", None),
}
# Batch 6's go-live pages: Go live's steps, Testing responses and
# Production activation.
RETIRED |= {
    GO_LIVE_HELP[GO_LIVE]: ("go-live", "Go live", None),
    GO_LIVE_HELP[PREPARE]: ("go-live", "Go live", "prepare"),
    GO_LIVE_HELP[CONFIRM]: ("go-live", "Go live", "confirm"),
    GO_LIVE_FAMILIES_HELP: ("go-live", "Go live", "testing"),
    GO_LIVE_HELP[PRODUCTION]: (
        "production-activation",
        "Production activation",
        None,
    ),
}
# The setup wizard and the Restore review, outside the page registry, in the
# chrome they get while the portal is closed for them.
RETIRED |= {
    SETUP_OVERVIEW: ("set-up-stewardship", "Set up Stewardship", None),
    SETUP_PARISH: ("set-up-stewardship", "Set up Stewardship", "parish"),
    SETUP_GOOGLE: ("set-up-stewardship", "Set up Stewardship", "google-workspace"),
    SETUP_FINISHING: ("set-up-stewardship", "Set up Stewardship", "finishing"),
    RESTORE_REVIEW: ("held-emails", "Held emails", "restore-review"),
}
# The pages drawn while the portal is closed for setup or a restore review.
CLOSED = {SETUP_OVERVIEW, SETUP_PARISH, SETUP_GOOGLE, SETUP_FINISHING, RESTORE_REVIEW}
# The heading's lines of a review wizard page, which never move (#2354).
LINES = """() => ['h1', '.data-line', '.review-wizard-nav'].map((selector) => {
    const box = document.querySelector(selector).getBoundingClientRect();
    return [selector, box.top, box.height];
})"""
AXE = """async () => (await axe.run(document, {
    runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id, impact, nodes}) => ({id, impact,
    nodes: nodes.map((node) => node.target.join(' '))}))"""
# Where the page's own parts are, to see that the panel moves none of them.
PLACES = """() => ['h1', '[data-help-toggle]', 'main', '.page-foot'].map((selector) => {
    const box = document.querySelector(selector).getBoundingClientRect();
    return [selector, box.left, box.top, box.width, box.height];
}).concat([['scroll', scrollX, scrollY]])"""


def serve_topics(page, reads):
    """Answer the panel's reads of topics as the real view does, keeping
    each read's headers in ``reads``; any other request goes on."""

    def handle(route):
        """The topic alone for a read that says it is the panel's."""
        request = route.request
        if request.headers.get("x-parishkit-region") != "help":
            route.continue_()
            return
        path = urlsplit(request.url).path
        reads.append({**request.headers, "path": path})
        status, headers, body = answer(path)
        route.fulfill(status=status, headers=headers, body=body)

    page.route("**/admin/help/**", handle)


def opened(page, url):
    """Open ``url`` and its Help: the control and the panel, once its topic
    shows."""
    page.goto(url)
    control = page.locator("[data-help-toggle]")
    control.click()
    panel = page.get_by_role("complementary", name="Help")
    visible(panel.get_by_role("heading", level=3))
    return control, panel


@pytest.fixture
def reads(page):
    """The panel's reads of topics, which are answered as the view does."""
    found = []
    serve_topics(page, found)
    return found


def test_help_opens_the_pages_topic_and_gives_focus_back(page, component_origin, reads):
    path = CONVERTED
    page.set_viewport_size({"width": 1366, "height": 800})
    page.goto(component_origin + path)
    control = page.locator("[data-help-toggle]")
    assert control.get_attribute("data-help-toggle") == (f"/admin/help/{TOPICS[path]}/")
    has_attribute(control, "aria-expanded", "false")
    before = page.evaluate(PLACES)
    control.click()
    panel = page.get_by_role("complementary", name="Help")
    title = panel.get_by_role("heading", level=3)
    visible(title)
    # Its own topic, read passively.
    assert title.text_content() == "Share options"
    (read,) = reads
    assert read["x-parishkit-read"] == "passive"
    assert read["path"].endswith(f"/admin/help/{TOPICS[path]}/")
    has_attribute(control, "aria-expanded", "true")
    focused(page.locator("#help-panel-heading"))
    # Floating over the page, it moves nothing on it.
    assert page.evaluate(PLACES) == before
    # Escape with focus in the panel closes it and gives focus back.
    page.keyboard.press("Escape")
    hidden(panel)
    focused(control)
    has_attribute(control, "aria-expanded", "false")
    # So does Close; a second open reads nothing again.
    control.click()
    visible(title)
    panel.get_by_role("button", name="Close help").click()
    hidden(panel)
    focused(control)
    control.click()
    visible(title)
    # The control itself closes it too. It is at the heading line's end,
    # under the floating panel, which the pointer cannot reach: keyboard
    # focus on it closes the panel and stays there (UI-R-006, focus is never
    # left under the panel).
    assert control.evaluate(
        "(c) => c.getBoundingClientRect().right"
        " > document.querySelector('[data-help-panel]').getBoundingClientRect().left"
    )
    control.focus()
    hidden(panel)
    focused(control)
    has_attribute(control, "aria-expanded", "false")
    assert len(reads) == 1
    assert page.evaluate(PLACES) == before


def test_a_review_page_opens_its_topic_at_its_section(page, component_origin, reads):
    """The page's pages entry names a section (review_wizard_page#pages):
    focus goes on from the panel's heading to it. The control keeps the
    wizard's heading lines where they are without it."""
    page.set_viewport_size({"width": 1366, "height": 800})
    page.goto(component_origin + REVIEW_WITHOUT)
    without = page.evaluate(LINES)
    page.goto(component_origin + REVIEW)
    assert page.evaluate(LINES) == without
    control = page.locator("[data-help-toggle]")
    assert control.get_attribute("data-help-toggle") == (
        "/admin/help/review-one-at-a-time/#help-review-one-at-a-time-pages"
    )
    control.click()
    section = page.locator("#help-review-one-at-a-time-pages")
    focused(section)
    assert section.text_content() == "Go through the pages"
    assert section.evaluate("(heading) => heading.tagName") == "H4"
    page.keyboard.press("Escape")
    focused(control)
    assert page.evaluate(LINES) == without


def test_the_remembered_panel_follows_to_the_next_page(page, component_origin, reads):
    """Open on one page, it is open on the next at that page's own topic
    (UI-R-006), with no focus taken; closed there, focus goes to that page's
    own Help control."""
    page.set_viewport_size({"width": 1366, "height": 800})
    _control, panel = opened(page, component_origin + CONVERTED)
    page.goto(component_origin + PARISH)
    visible(panel.get_by_role("heading", name="Parish settings", level=3))
    eventually(page, "document.activeElement === document.body")
    panel.get_by_role("button", name="Close help").click()
    hidden(panel)
    focused(page.locator("[data-help-toggle]"))
    # Closed by the person, it stays closed on the next page.
    page.goto(component_origin + CONVERTED)
    eventually(page, "document.documentElement.hasAttribute('data-help-ready')")
    hidden(panel)


def test_the_panel_never_returns_to_a_page_at_another_pages_topic(
    page, component_origin, reads
):
    """A topic followed on one page stays for that page's reload; after a
    visit to another page, going back opens the first page's own topic, and
    a page whose own topic is a section opens at that section (#3196)."""
    page.set_viewport_size({"width": 1366, "height": 800})
    control, panel = opened(page, component_origin + CONVERTED)
    own = control.get_attribute("data-help-toggle")
    other = f"/admin/help/{TOPICS[PARISH]}/"
    # The topic a link in the panel would have left there.
    page.evaluate(
        "(value) => localStorage.setItem('parishkit-help:/admin/help/', value)",
        f"{other} {own}",
    )
    page.reload()
    visible(panel.get_by_role("heading", name="Parish settings", level=3))
    page.goto(component_origin + PARISH)
    visible(panel.get_by_role("heading", name="Parish settings", level=3))
    page.goto(component_origin + CONVERTED)
    visible(panel.get_by_role("heading", name="Share options", level=3))
    page.goto(component_origin + REVIEW)
    visible(page.locator("#help-review-one-at-a-time-pages"))
    full = panel.get_by_role("link", name="Open in full page")
    assert full.get_attribute("href").endswith("#help-review-one-at-a-time-pages")


def test_an_error_page_keeps_the_failed_pages_help(page, component_origin, reads):
    """A refusal (error.html) draws the failed page's Help control after its
    h1 (#3196), so the remembered panel it reopens gives focus back to it on
    Close and Escape, never to the page's body (UI-R-006)."""
    page.set_viewport_size({"width": 1366, "height": 800})
    _control, panel = opened(page, component_origin + PARISH)
    page.goto(component_origin + ERROR)
    control = page.locator("[data-help-toggle]")
    assert control.count() == 1
    address = control.get_attribute("data-help-toggle")
    assert address == f"/admin/help/{TOPICS[ERROR]}/"
    # Reopened at the failed page's own topic, with no focus taken.
    visible(panel.get_by_role("heading", name="Users", level=3))
    eventually(page, "document.activeElement === document.body")
    panel.get_by_role("button", name="Close help").click()
    hidden(panel)
    focused(control)
    # Its own Help opens the failed page's topic.
    control.click()
    visible(panel.get_by_role("heading", name="Users", level=3))
    focused(page.locator("#help-panel-heading"))
    page.keyboard.press("Escape")
    hidden(panel)
    focused(control)
    has_attribute(control, "aria-expanded", "false")


REASON = "ParishSoft data has not been downloaded yet"
# Where each part of the panel's topic is, tips apart.
TOPIC_PLACES = """() => [...document.querySelectorAll(
    '[data-help-topic] *:not(.admin-tip)')].map((each) => {
    const box = each.getBoundingClientRect();
    return [each.tagName, box.left, box.top, box.width, box.height];
})"""


def greyed_link(page, panel):
    """The greyed Ministries link in the panel's topic, and its tip, hidden
    until the link is used."""
    # The topic links the page more than once (#4054); each link is greyed.
    link = panel.get_by_role("link", name="Ministries", exact=True).first
    link.scroll_into_view_if_needed()
    tip_id = link.get_attribute("aria-describedby")
    assert tip_id == "help-users-link-ministries-1-tip"
    assert link.get_attribute("href") is None
    has_attribute(link, "aria-disabled", "true")
    tip = page.locator(f"#{tip_id}")
    assert tip.count() == 1
    assert tip.text_content() == REASON
    hidden(tip)
    return link, tip


def in_view(page, tip, *, tapped=False):
    """The shown tip is wholly in the window, clear of the scrollbar's
    reserved gutter, where it would be cut off, and nothing is drawn over it
    (a tapped tip lets the pointer through, so only its place is checked)."""
    box = tip.bounding_box()
    size = page.viewport_size
    right = page.evaluate(
        "Math.min(document.documentElement.clientWidth,"
        " document.documentElement.offsetWidth)"
    )
    assert box["x"] >= 0 and box["x"] + box["width"] <= right
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"]
    assert tapped or tip.evaluate(
        "(tip) => { const box = tip.getBoundingClientRect();"
        " return tip.contains(document.elementFromPoint("
        "box.left + box.width / 2, box.top + box.height / 2)); }"
    )


@pytest.mark.parametrize("path", [GREYED])
def test_a_greyed_link_in_the_panel_shows_its_tip_and_escape_hides_it(
    page, component_origin, reads, path
):
    """Hover and focus show the menu's reason. Escape hides the tip alone
    and leaves focus and the panel; the next Escape closes the panel. The
    tip goes first because it is over the panel (WCAG 1.4.13)."""
    page.set_viewport_size({"width": 1366, "height": 800})
    control, panel = opened(page, component_origin + path)
    link, tip = greyed_link(page, panel)
    link.hover(force=True)
    visible(tip)
    in_view(page, tip)
    # Focus is still on the panel's heading, where opening it put it.
    focused(page.locator("#help-panel-heading"))
    page.keyboard.press("Escape")
    hidden(tip)
    visible(panel)
    focused(page.locator("#help-panel-heading"))
    page.mouse.move(5, 5)
    link.focus()
    visible(tip)
    in_view(page, tip)
    page.keyboard.press("Escape")
    hidden(tip)
    visible(panel)
    focused(link)
    # Choosing it goes nowhere and only shows the reason.
    page.keyboard.press("Enter")
    link.click(force=True)
    visible(tip)
    assert page.url.endswith(path)
    assert len(reads) == 1
    page.keyboard.press("Escape")
    hidden(tip)
    visible(panel)
    page.keyboard.press("Escape")
    hidden(panel)
    focused(control)


@pytest.mark.parametrize("path", [GREYED])
def test_a_greyed_links_tip_moves_nothing(page, component_origin, reads, path):
    """The topic comes with its links greyed, so nothing in the panel moves
    once it is drawn, and the tip, beside its link, moves nothing either."""
    page.set_viewport_size({"width": 1366, "height": 800})
    _control, panel = opened(page, component_origin + path)
    link, tip = greyed_link(page, panel)
    before = page.evaluate(TOPIC_PLACES)
    assert len(before) > 10
    link.hover(force=True)
    visible(tip)
    assert page.evaluate(TOPIC_PLACES) == before
    # Placed by its link: right of it, or just above or below it.
    at, words = tip.bounding_box(), link.bounding_box()
    across = at["x"] - (words["x"] + words["width"])
    over = words["y"] - (at["y"] + at["height"])
    under = at["y"] - (words["y"] + words["height"])
    assert any(0 <= gap <= 12 for gap in (across, over, under))


@pytest.mark.parametrize("path", [GREYED])
def test_escape_hides_the_pages_own_tip_before_the_panel(
    page, component_origin, reads, path
):
    """The page's own greyed link, beside the open panel, has the same
    order: its tip, then the panel, with focus left on the link."""
    page.set_viewport_size({"width": 1366, "height": 800})
    _control, panel = opened(page, component_origin + path)
    link = page.locator("#own-links").get_by_role("link", name="Ministries")
    tip = page.locator("#ministries-link-tip")
    # The link ends just left of the panel, where "beside" would put its tip
    # under the panel (#3202): the tip is placed clear of it instead, so its
    # reason can be read and the Escape that hides it is not spent unseen.
    edge = panel.bounding_box()["x"]
    link.evaluate(
        "(link, edge) => { link.style.position = 'fixed';"
        " link.style.top = '300px';"
        " link.style.left = `${edge - link.offsetWidth - 4}px`; }",
        edge,
    )
    link.focus()
    visible(tip)
    in_view(page, tip)
    assert tip.bounding_box()["x"] + tip.bounding_box()["width"] <= edge
    page.keyboard.press("Escape")
    hidden(tip)
    visible(panel)
    page.keyboard.press("Escape")
    hidden(panel)
    focused(link)


@pytest.mark.parametrize("path", [GREYED])
def test_a_tap_shows_a_greyed_links_tip_in_the_sheet(
    browser_engine, component_origin, path
):
    """On a phone the panel is a sheet: a tap shows the tip, whole and over
    the sheet, and a tap elsewhere hides it and leaves the sheet open; so
    does Escape."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 390, "height": 844}
    )
    try:
        page = context.new_page()
        serve_topics(page, [])
        _control, panel = opened(page, component_origin + path)
        link, tip = greyed_link(page, panel)
        link.tap(force=True)
        visible(tip)
        has_class(tip, "is-tapped")
        in_view(page, tip, tapped=True)
        assert page.url.endswith(path)
        panel.get_by_role("heading", level=2).tap()
        hidden(tip)
        visible(panel)
        link.tap(force=True)
        visible(tip)
        page.keyboard.press("Escape")
        hidden(tip)
        visible(panel)
    finally:
        context.close()


@pytest.mark.parametrize("path", [GREYED])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_panel_with_a_greyed_links_tip_is_accessible(
    page, component_origin, reads, axe_source, path, width, scheme
):
    """Beside the page's own greyed link, with the topic's tip shown, the
    page passes axe and does not scroll sideways."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 800})
    _control, panel = opened(page, component_origin + path)
    link, tip = greyed_link(page, panel)
    link.focus()
    visible(tip)
    in_view(page, tip)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("path", [CONVERTED, REVIEW])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_open_panel_fits_and_is_accessible(
    page, component_origin, reads, axe_source, path, width, scheme
):
    """A full-width sheet at 320 px, a floating panel at 1366 px; nothing
    scrolls sideways, and the page with its panel open passes axe."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 800})
    _control, panel = opened(page, component_origin + path)
    assert page.locator("html").get_attribute("data-theme") == scheme
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    box = panel.bounding_box()
    right = box["x"] + box["width"]
    # At the window's right, short of the scrollbar's gutter the family
    # keeps (none where scrollbars overlay the page).
    assert width - 16 <= right <= width
    if width < 960:
        assert box["x"] == 0
    else:
        assert box["width"] < width / 2
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("width", [320, 1366])
def test_an_ask_it_callout_in_the_panel_is_the_notice(
    page, component_origin, reads, width
):
    """The same notice as on the topic's page, its text across its whole
    line, since the panel takes out a topic's icons (#3428)."""
    page.set_viewport_size({"width": width, "height": 800})
    _control, panel = opened(page, component_origin + GO_LIVE_HELP[GO_LIVE])
    callout = panel.get_by_role("note").filter(has_text="Ask IT")
    visible(callout)
    check_borders(callout)
    assert step_above(callout) == "16px"
    assert callout.locator(".icon").count() == 0
    box = callout.bounding_box()
    text = callout.locator(".notice-body").bounding_box()
    assert text["width"] > box["width"] - 40
    assert callout.evaluate("notice => notice.scrollWidth <= notice.clientWidth")


@pytest.mark.parametrize("width", [320, 1366])
def test_a_diagram_fits_the_topics_page_and_the_panel(
    page, component_origin, reads, axe_source, width
):
    """A topic's diagram (#3016) is a named list whose steps are one under
    another. At 100% and 200% text nothing scrolls sideways: not the
    diagram, nor the topic's page or the panel round it (#3899)."""
    page.set_viewport_size({"width": width, "height": 800})
    name = "From the Family's form to ParishSoft"
    origin = component_origin

    def fits(place, box):
        """The diagram in ``place``, and the ``box`` that scrolls round it,
        at both text sizes."""
        steps = place.get_by_role("list", name=name)
        visible(steps)
        for size in ("100%", "200%"):
            page.evaluate("s => document.documentElement.style.fontSize = s", size)
            assert steps.evaluate(
                """list => [list, ...list.querySelectorAll('li')].every(
                    box => box.scrollWidth <= box.clientWidth
                        && box.getBoundingClientRect().right <= innerWidth)"""
            )
            tops = steps.locator("> li").evaluate_all(
                "steps => steps.map(step => step.getBoundingClientRect().top)"
            )
            assert len(tops) == 4 and tops == sorted(set(tops))
            assert box.evaluate("box => box.scrollWidth <= box.clientWidth"), size
        page.evaluate("document.documentElement.style.fontSize = ''")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == []

    page.goto(origin + "/admin/help/review-work/")
    fits(page.locator("main"), page.locator("html"))
    _control, panel = opened(page, origin + publication_components.HELP_PAGE)
    panel.get_by_role("link", name="Review work overview: the steps").click()
    fits(panel, panel.locator(".help-panel-body"))


# The System health group's pages (#3196), in the IT voice.
RETIRED |= {
    system_health_components.HELP_PAGE: ("system-health", "System health", None),
    background_components.HELP_LIST: ("background-work", "Background work", None),
    background_components.HELP_TASK: ("background-work", "Background work", "task"),
    log_components.HELP_PAGE: ("system-logs", "System logs", None),
    data_to_fix_components.HELP_PAGE: (
        "data-to-fix",
        "Data to fix in ParishSoft",
        None,
    ),
    source_form_components.HELP_PAGE: (
        "families-the-form-cannot-open",
        "Families the form cannot open",
        None,
    ),
    live_status_components.REFRESH_HELP: (
        "refresh-from-parishsoft",
        "Refresh from ParishSoft",
        None,
    ),
    publication_components.HELP_PAGE: ("update-parishsoft", "Update ParishSoft", None),
    automation_components.HELP_ACCESS: (
        "automation-access",
        "Automation access",
        None,
    ),
    automation_components.HELP_APPROVAL: (
        "automation-access",
        "Automation access",
        "approve",
    ),
}


@pytest.mark.parametrize("path", sorted(RETIRED))
def test_a_retired_panels_page_has_its_help(page, component_origin, reads, path):
    """Every batch of #3196, the setup wizard and the Restore review
    included: each page draws its Help control, opening its own topic (at
    the page's section, where its entry names one). While setup or a review
    closes the help centre, the panel offers no All help topics."""
    page.set_viewport_size({"width": 1366, "height": 800})
    slug, title, anchor = RETIRED[path]
    page.goto(component_origin + path)
    control = page.locator("[data-help-toggle]")
    address = f"/admin/help/{slug}/" + (f"#help-{slug}-{anchor}" if anchor else "")
    assert control.get_attribute("data-help-toggle") == address
    control.click()
    panel = page.get_by_role("complementary", name="Help")
    visible(panel.get_by_role("heading", name=title, level=3))
    if anchor:
        focused(page.locator(f"#help-{slug}-{anchor}"))
    else:
        focused(page.locator("#help-panel-heading"))
    centre = panel.get_by_role("link", name="All help topics")
    assert centre.count() == (0 if path in CLOSED else 1)
    page.keyboard.press("Escape")
    hidden(panel)
    focused(control)


# The h1's and the Help control's boxes, and whether the page scrolls sideways.
FIT = """() => {
    const box = (selector) => {
        const found = document.querySelector(selector).getBoundingClientRect();
        return {left: found.left, right: found.right, top: found.top,
                bottom: found.bottom};
    };
    return {h1: box('h1'), help: box('[data-help-toggle]'),
            wide: document.documentElement.scrollWidth > innerWidth};
}"""


@pytest.mark.parametrize("path", sorted(CLOSED))
def test_a_closed_portals_page_fits_at_320_px(page, component_origin, reads, path):
    """The setup wizard's stepper and the Restore review's own header lay
    out unlike the other pages: at 320 px nothing scrolls sideways, before
    or with the panel open, and the Help control is on screen and clear of
    the heading (UI-R-006)."""
    page.set_viewport_size({"width": 320, "height": 800})
    page.goto(component_origin + path)
    fit = page.evaluate(FIT)
    assert not fit["wide"]
    h1, help_box = fit["h1"], fit["help"]
    assert help_box["left"] >= 0 and help_box["right"] <= 320
    apart = (
        help_box["left"] >= h1["right"]
        or help_box["right"] <= h1["left"]
        or help_box["top"] >= h1["bottom"]
        or help_box["bottom"] <= h1["top"]
    )
    assert apart, fit
    page.locator("[data-help-toggle]").click()
    visible(
        page.get_by_role("complementary", name="Help").get_by_role("heading", level=3)
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
