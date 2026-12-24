"""Acknowledgements act in place (#519 PR 4).

Each security event's Acknowledge on Home, and the critical-problems
banner's Acknowledge on any Admin page, are answered by the fixture server
with real Post/Redirect/Get redirects (security_components). Each test sets
a mark outside every region, which only a full page load could lose.
"""

import pytest

from .security_components import BANNER, BANNER_TILED, HOME
from .test_in_place import MARK, MARKED, VIEWPORT, count_requests
from .waits import has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PANEL = "Security events awaiting acknowledgement"
FOCUSED = "document.activeElement === document.querySelector(selector)"


def announced(page, message):
    """Wait until the live region says ``message``."""
    has_text(page.get_by_role("status").filter(has_text=message), message)


def test_security_events_acknowledge_in_place(page, component_origin):
    """Each Acknowledge posts once, follows the redirect back to Home and
    swaps the security events in place: no reload, the event gone, focus on
    the panel's heading, the acknowledgement announced, and the address set
    to the redirect's page. After the last one the panel is gone and focus
    moves to the page's heading."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + HOME)
    page.evaluate(MARK)
    panel = page.get_by_role("region", name=PANEL)
    posts = count_requests(page, "POST", "/acknowledge")
    panel.get_by_role("button", name="Acknowledge").first.dblclick()
    visible(
        page.locator("#security-events li").first.get_by_text(
            "Staff added to a hosted-domain rule"
        )
    )
    assert panel.get_by_role("listitem").count() == 2
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(f"selector => {FOCUSED}", "#security-events-heading")
    announced(page, "Security event acknowledged.")
    assert page.url == component_origin + HOME + "?left=2#security-events"
    assert len(posts) == 1
    for left in (1, 0):
        panel.get_by_role("button", name="Acknowledge").first.click()
        page.wait_for_url(f"**?left={left}#security-events")
    hidden(page.get_by_role("region", name=PANEL))
    assert page.locator("#security-events").count() == 1
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(f"selector => {FOCUSED}", "main h1")
    assert len(posts) == 3


# The notice's own background and the family's warning tokens, read from a
# probe so the tokens stay the one source of the colours.
NOTICE_LOOK = """(note) => {
    const probe = document.createElement('span');
    document.body.append(probe);
    const token = (name) => {
        probe.style.backgroundColor = `var(${name})`;
        return getComputedStyle(probe).backgroundColor;
    };
    const style = getComputedStyle(note);
    const result = {background: style.backgroundColor, soft: token('--warning-soft')};
    probe.style.backgroundColor = '';
    probe.style.color = 'var(--warning-border)';
    result.border = style.borderTopColor;
    result.warningBorder = getComputedStyle(probe).color;
    probe.remove();
    return result;
}"""


def test_unreachable_acknowledge_on_home_is_a_warning_notice(page, component_origin):
    """When the server cannot be reached, ui-v1.js puts its notice after the
    button; on the converted Home it is the family's warning notice with its
    icon, not a neutral one (#2757, #3780)."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + HOME)
    page.route("**/acknowledge*", lambda route: route.abort())
    panel = page.get_by_role("region", name=PANEL)
    panel.get_by_role("button", name="Acknowledge").first.click()
    note = page.locator("#security-events [data-in-place-error]").first
    visible(note)
    visible(note.locator("svg.icon"))
    found = note.evaluate(NOTICE_LOOK)
    assert found["background"] == found["soft"], found
    assert found["border"] == found["warningBorder"], found


@pytest.mark.parametrize("path", [BANNER, BANNER_TILED], ids=["untiled", "tiled"])
def test_critical_banner_acknowledges_in_place(page, component_origin, path):
    """The banner's Acknowledge posts once and, although the server answers
    with Home (another page), removes the banner in place on the page the
    Administrator is on: no reload, the address unchanged, nothing else on
    the page taken from Home's answer, focus on the page's heading, and the
    acknowledgement announced. The same with or without its general System
    health link (#2678): with a problem that links no tile it shows, and
    when every problem links its tile it is left out."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + path)
    general = page.locator("#critical-events").get_by_role(
        "link", name="See what needs attention now in System health"
    )
    assert general.count() == (path == BANNER)
    page.evaluate(MARK)
    posts = count_requests(page, "POST", "/critical-events/acknowledge")
    banner = page.locator("#critical-events")
    banner.get_by_role("button", name="Acknowledge").dblclick()
    announced(page, "Critical problems acknowledged.")
    hidden(page.get_by_text("Critical problems in the past 24 hours"))
    assert banner.count() == 1 and banner.inner_text() == ""
    assert page.evaluate(MARKED) == "kept"
    assert page.url == component_origin + path
    # Home's answer has no security events; this page's stay.
    assert page.get_by_role("region", name=PANEL).get_by_role("listitem").count() == 3
    assert page.evaluate(f"selector => {FOCUSED}", "main h1")
    assert len(posts) == 1


def test_critical_banner_that_stays_keeps_focus(page, component_origin):
    """When more problems remain than one acknowledgement covers, the banner
    comes back from the answer and focus returns to its Acknowledge."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + BANNER)
    page.evaluate(MARK)
    body = page.request.get(component_origin + "/critical-remaining").text()
    page.route(
        "**/admin/critical-events/acknowledge",
        lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=body
        ),
    )
    page.locator("#critical-events").get_by_role("button", name="Acknowledge").click()
    announced(page, "Critical problems acknowledged.")
    visible(page.locator("#critical-events").get_by_text("Only the oldest"))
    assert page.evaluate(MARKED) == "kept"
    assert page.url == component_origin + BANNER
    assert (
        page.evaluate("document.activeElement.closest('form')?.dataset.inPlace")
        == "critical-acknowledge"
    )


def test_refused_critical_acknowledge_shows_the_error_page(page, component_origin):
    """A refused Acknowledge is sent once and its error page is shown whole,
    with its own explanation. The error page draws the banner too (it is
    chrome), but that banner says nothing about the refusal, so it is not
    swapped in as if the acknowledgement had worked."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + BANNER)
    body = page.request.get(component_origin + "/critical-refused").text()
    page.route(
        "**/admin/critical-events/acknowledge",
        lambda route: route.fulfill(
            status=400, content_type="text/html; charset=utf-8", body=body
        ),
    )
    posts = count_requests(page, "POST", "/critical-events/acknowledge")
    page.locator("#critical-events").get_by_role("button", name="Acknowledge").click()
    visible(page.get_by_role("heading", name="This request could not be completed"))
    visible(page.get_by_text("The submitted list was changed."))
    assert page.get_by_role("region", name=PANEL).count() == 0
    assert len(posts) == 1
