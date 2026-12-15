"""An Admin page's Help control opens its topic in the shared panel (#3196).

On a converted page (Share options) and a classic one (Parish settings):
Help opens the page's own topic, read passively, beside the page, which
moves nothing; on a review wizard page it opens the topic at the page's
section, and the control leaves the wizard's fixed heading lines where they
were; Escape, Close or Help closes it and gives focus back to the
control; the remembered panel comes back on the next page, at that page's
topic, without taking focus, an Admin error page included, which keeps the
failed page's Help control to give focus back to. At 320 px it is a
full-width sheet and at 1366 px it floats; in both schemes the page with the
panel open is free of
WCAG 2.2 AA violations. The panel's own behaviour is the shared
component's (test_help_panel_component).
"""

from urllib.parse import urlsplit

import pytest

from .census_components import HELP_PAGE as CENSUS_HELP
from .comparison_components import HELP_PAGE as COMPARISON_HELP
from .directory_components import HELP_PAGE as DIRECTORY_HELP
from .financial_components import HELP_PAGE as FINANCIAL_HELP
from .followup_components import HELP_PAGES, ITEM, LEADER, REQUESTS
from .information_components import HELP_PAGES as INFORMATION_HELP
from .information_components import ITEM as INFORMATION_ITEM
from .information_components import PATH as INFORMATION
from .limitations_components import HELP_PAGE as LIMITATIONS_HELP
from .page_help_components import (
    CLASSIC,
    CONVERTED,
    ERROR,
    REVIEW,
    REVIEW_WITHOUT,
    TOPICS,
    answer,
)
from .pledges_components import HELP_PAGE as PLEDGES_HELP
from .response_dashboard_components import HELP_PAGE as DASHBOARD_HELP
from .review_wizard_components import HELP_HOME_PATH, HELP_START_PATH
from .timeline_components import HELP_PAGE as TIMELINE_HELP
from .waits import eventually, focused, has_attribute, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGES = [CONVERTED, CLASSIC]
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


@pytest.mark.parametrize("path", PAGES)
def test_help_opens_the_pages_topic_and_gives_focus_back(
    page, component_origin, reads, path
):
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
    assert (
        title.text_content()
        == {
            CONVERTED: "Share options",
            CLASSIC: "Parish settings",
        }[path]
    )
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
    # The control itself closes it too. A converted page's control is at
    # the heading line's end, under the floating panel, which the pointer
    # cannot reach: keyboard focus on it closes the panel and stays there
    # (UI-R-006, focus is never left under the panel).
    under = control.evaluate(
        "(c) => c.getBoundingClientRect().right"
        " > document.querySelector('[data-help-panel]').getBoundingClientRect().left"
    )
    assert under == (path == CONVERTED)
    if under:
        control.focus()
    else:
        control.click()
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
    page.goto(component_origin + CLASSIC)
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
    other = f"/admin/help/{TOPICS[CLASSIC]}/"
    # The topic a link in the panel would have left there.
    page.evaluate(
        "(value) => localStorage.setItem('parishkit-help:/admin/help/', value)",
        f"{other} {own}",
    )
    page.reload()
    visible(panel.get_by_role("heading", name="Parish settings", level=3))
    page.goto(component_origin + CLASSIC)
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
    _control, panel = opened(page, component_origin + CLASSIC)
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


@pytest.mark.parametrize("path", [*PAGES, REVIEW])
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


@pytest.mark.parametrize("path", sorted(RETIRED))
def test_a_retired_panels_page_has_help_and_no_panel(
    page, component_origin, reads, path
):
    """Batches 1 to 3 of #3196: each page draws its Help control, opening
    its own topic (at the page's section, where its entry names one), and no
    About this page panel."""
    page.set_viewport_size({"width": 1366, "height": 800})
    slug, title, anchor = RETIRED[path]
    page.goto(component_origin + path)
    assert page.locator("details[data-about-page], .about-page").count() == 0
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
    page.keyboard.press("Escape")
    hidden(panel)
    focused(control)
