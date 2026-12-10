"""A plain notice keeps the family's neutral look on approved pages (#2804).

live-status-v1.js and ui-v1.js add a classic ``<p class="notice">`` when a
region's reads keep failing: the polling failure line under a status
region, a periodic re-read's problem line, a live region's problem line.
On the pages converted before the shared sheet held its notice rules
(Home, the Reports pages and the review pages) such a line is the family
notice's plain ``--surface-subtle`` box, and the shared sheet's rules for
classic notices must not change that. Each test
installs a fake clock, refuses the region's reads (503), moves the clock
on until the line shows, and compares its background with the family's
neutral surface.
"""

import pytest

from .campaign_work_components import HOME_HELD
from .conftest import NOW
from .report_components import FIGURES_NEWER
from .review_work_components import HOME_PATH as REVIEW_HOME
from .review_work_components import PATH as REVIEW_WORK
from .test_in_place import VIEWPORT
from .test_report_figures import DASHBOARD, answer
from .test_report_figures import STATUS as FIGURES_STATUS
from .waits import recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WORK_STATUS = "/admin/campaign/work-status/"
RETRYING = "Couldn't check for updates — retrying."
# The line's background beside the family's neutral surface, resolved in
# the same place, so either colour scheme compares like for like.
BACKGROUNDS = """(selector) => {
    const line = document.querySelector(selector);
    const probe = document.createElement("p");
    probe.style.setProperty("background-color", "var(--surface-subtle)");
    line.after(probe);
    const neutral = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return [getComputedStyle(line).backgroundColor, neutral];
}"""


@pytest.fixture(autouse=True)
def settle_routes(page):
    """Let any routed read still being fetched finish before the page
    closes, so its fulfil never fails into the next test (#1850)."""
    yield
    page.unroute_all(behavior="wait")


def opened(page, origin, address):
    """Open ``address`` under a fake clock."""
    page.set_viewport_size(VIEWPORT)
    page.clock.install(time=NOW)
    page.goto(origin + address)
    page.mouse.move(1, 1)


def refuse(page, matches):
    """Answer each fetch whose address ``matches`` (never a page load) with
    a 503; returns the addresses refused."""
    refused = []

    def unavailable(route):
        """Refuse a fetch; let the page load through."""
        if route.request.resource_type == "document":
            route.continue_()
            return
        refused.append(route.request.url)
        route.fulfill(status=503, body="Unavailable")

    page.route(matches, unavailable)
    return refused


def shown(page, selector, step):
    """Move the fake clock on ``step`` ms at a time, at most twelve times,
    until the line ``selector`` shows; returns it."""
    line = page.locator(selector)
    for _ in range(12):
        if line.is_visible():
            break
        page.clock.fast_forward(step)
        page.wait_for_timeout(100)
    visible(line)
    assert line.inner_text() == RETRYING
    return line


def assert_neutral(page, selector):
    """The line ``selector`` has the family notice's plain background."""
    background, neutral = page.evaluate(BACKGROUNDS, selector)
    assert background == neutral, (selector, background, neutral)


def test_homes_polling_failure_line_is_neutral(page, component_origin):
    """Home's first-campaign panel, polled while campaign work holds it:
    when its status reads fail, live-status-v1.js's line under it is the
    family's plain notice."""
    opened(page, component_origin, HOME_HELD)
    refused = refuse(page, lambda url: WORK_STATUS in url)
    shown(page, ".live-status-problem", 5000)
    assert refused
    assert_neutral(page, ".live-status-problem")


@pytest.mark.parametrize("address", [REVIEW_HOME, REVIEW_WORK])
def test_a_live_regions_problem_line_is_neutral(page, component_origin, address):
    """Home's Review work panel and My review work check their cards about
    once a minute (ui-v1.js, [data-live-items]); after three failed checks
    the line ui-v1.js adds after the region is the family's plain notice."""
    opened(page, component_origin, address)
    refused = refuse(page, lambda url: "live=" in url)
    shown(page, "[data-live-problem]", 61 * 1000)
    assert len(refused) >= 3
    assert_neutral(page, "[data-live-problem]")


def test_the_dashboards_polling_failure_line_is_neutral(page, component_origin):
    """The Response dashboard's figures status, polled while its figures
    are Updating: when the status reads fail, live-status-v1.js's line is
    the family's plain notice."""
    opened(page, component_origin, DASHBOARD)
    refused = refuse(page, lambda url: FIGURES_STATUS in url)
    shown(page, ".live-status-problem", 2500)
    assert refused
    assert_neutral(page, ".live-status-problem")


def test_the_dashboards_reread_problem_line_is_neutral(page, component_origin):
    """Once the figures status says newer figures are ready, the dashboard
    re-reads itself; when those re-reads keep failing, the line ui-v1.js
    adds is the family's plain notice."""
    opened(page, component_origin, DASHBOARD)
    reads = answer(
        page, component_origin, lambda url: FIGURES_STATUS in url, FIGURES_NEWER
    )
    page_reads = refuse(
        page, lambda url: url.split("#")[0] == component_origin + DASHBOARD
    )
    page.clock.fast_forward(2500)
    recorded(page, reads, 1)
    shown(page, "[data-reread-problem]", 5000)
    assert len(page_reads) >= 3
    assert_neutral(page, "[data-reread-problem]")
