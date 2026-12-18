"""Refusals drawn in place and in a region, at their levels (#3186).

A refusal drawn as a page takes the level its status gives (#3100;
test_refusal_notices.py). The same refusal drawn in place, beside the
control whose request was refused (ui-v1.js showRefusal), or in a region the
server redraws with it (System health's Accept this change once, the
restore review), takes the same level: an outage (503) or too many attempts
(429) is the warning notice with the warning icon, and anything else is
the error notice with the error icon and role="alert". A warning drawn in a
region has role="status"; one the script adds beside its control has no
role, since its words are said in the page's live region and a role would
say them a second time (#3360). Here: each level's class, role
and icon, the icon beside the words, at 320 and 1366 px, light and dark,
with nothing past the window and no axe violation; that the control does
not move, the page is not reloaded and focus stays on the control; that a
later refusal replaces the notice at its own level; and that a classic
page's in-place notice looks as a converted page's does. Which level each
status gets is test_refusal_levels.py's.
"""

import json

import pytest

from .backup_test_components import PAGE as INTEGRATION
from .conftest import NOW
from .restore_review_components import CHANGED, REVIEWING
from .restore_review_components import PAGE as RESTORE
from .setup_live_components import LOAD_AGAIN
from .system_health_components import ACCEPT_CHANGED, ACCEPT_PAGE
from .test_admin_notices import open_page
from .test_campaign_stepper import CHANGED_SPOKEN, SNAPSHOT_SPOKEN
from .test_components import axe_violations
from .test_export_resolve_in_place import LIVE
from .test_in_place import MARK, MARKED
from .test_refusal_notices import read
from .test_restore_review import _routed as restore_routed
from .test_system_health import BACKUP_PAGE as HEALTH
from .test_system_health import _routed as health_routed
from .waits import focused, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each level as the notice draws it: its tone, role and icon.
WARNING = ("warning", "status", "i-warning")
ERROR = ("danger", "alert", "i-error")
# An error that takes focus has no role, since focus reads it (#3119).
FOCUSED_ERROR = ("danger", None, "i-error")
LEVELS = {503: WARNING, 429: WARNING, 409: ERROR, 400: ERROR, 403: ERROR}
# A warning the script adds beside its control has no role: the page's live
# region says its words, once (UI-R-025, #3360).
SAID_WARNING = ("warning", None, "i-warning")
BESIDE = LEVELS | {503: SAID_WARNING, 429: SAID_WARNING}
# The typed error each status carries, as a view's JSON answer to a fetch.
CODES = {
    503: "unavailable",
    429: "rate_limited",
    409: "stale_version",
    400: "invalid",
    403: "denied",
}
# Each status's words when the answer has no message of its own (ui-v1.js
# CONFIRM_REFUSED and CONFIRM_UNAVAILABLE).
WORDS = {
    503: "This was not done: the server can't do it right now.",
    429: "This was not done: the server can't do it right now.",
    409: "This was not done: the page is out of date.",
    400: "This was not done: the page sent something the server did not expect.",
    403: "This was not done: you are not allowed to do this now",
}
NOTE = "[data-in-place-refusal]"


def refuse(page, origin, path, statuses):
    """Answer the page's POSTs at ``path`` with the JSON refusals
    ``statuses``, one per POST in turn; let its GETs through."""
    queue = list(statuses)

    def answer(route):
        """Refuse a POST with the next status; pass anything else on."""
        if route.request.method != "POST":
            route.fallback()
            return
        status = queue.pop(0)
        body = json.dumps({"errors": [{"code": CODES[status]}]})
        route.fulfill(status=status, content_type="application/json", body=body)

    page.route(origin + path, answer)


def drawn(page, selector=f"main {NOTE}"):
    """The one notice under ``selector`` as ``(tone, role, icon)``, checked
    to draw its icon from the family sprite, beside its words."""
    found = read(page, selector)
    assert found["beside"], found
    tone = found["classes"].split()[:2]
    assert tone[0] == "notice", found
    href = page.locator(selector).locator("svg.icon use").get_attribute("href")
    assert href.startswith("/static/parishkit/icons.svg#"), href
    return (tone[1].removeprefix("notice-"), found["role"], found["icon"])


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("status", [503, 429, 409, 400])
def test_an_in_place_refusal_is_drawn_at_its_status_level(
    page, component_origin, axe_source, status, width, scheme
):
    """Integration settings' Test access (a classic page) refused in place:
    the notice at its status's level after the buttons, the button where it
    was, focus on it, no reload, nothing past the window, no axe violation.
    A warning's words are said in the page's live region and nowhere else;
    an error's role="alert" says it, and no live region does (#3360)."""
    from playwright.sync_api import expect  # imported late: collection needs no browser

    problems = open_page(
        page, component_origin, INTEGRATION, width=width, scheme=scheme
    )
    styled(page)
    page.evaluate(MARK)
    refuse(page, component_origin, INTEGRATION, [status])
    button = page.get_by_role("button", name="Test access", exact=True)
    button.scroll_into_view_if_needed()
    before = button.bounding_box()
    page.evaluate(SNAPSHOT_SPOKEN)
    button.click()
    note = page.locator(NOTE)
    visible(note)
    expect(note).to_contain_text(WORDS[status])
    assert drawn(page) == BESIDE[status]
    assert note.evaluate("node => node.previousElementSibling.matches('.actions')")
    assert button.bounding_box() == before
    focused(button)
    assert page.evaluate(MARKED) == "kept"
    if LEVELS[status] is WARNING:
        expect(page.locator(LIVE)).to_contain_text(WORDS[status])
    # Past ui-v1.js's short announcement delay.
    page.wait_for_timeout(300)
    said = page.evaluate(CHANGED_SPOKEN)
    if LEVELS[status] is WARNING:
        assert len(said) == 1 and said[0].startswith(WORDS[status]), said
    else:
        assert said == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
    # The page's own refused POSTs are the test's; nothing else failed.
    assert [p for p in problems if not p.startswith(f"{status} ")] == []


def test_a_later_refusal_replaces_the_notice_at_its_own_level(page, component_origin):
    """An outage then a changed record: one notice each time, a new element
    (so it is announced again), at the second answer's level."""
    from playwright.sync_api import expect  # imported late: collection needs no browser

    open_page(page, component_origin, INTEGRATION, width=1366)
    refuse(page, component_origin, INTEGRATION, [503, 409])
    button = page.get_by_role("button", name="Test access", exact=True)
    button.click()
    note = page.locator(NOTE)
    expect(note).to_contain_text(WORDS[503])
    assert drawn(page) == SAID_WARNING
    page.evaluate("document.querySelector('[data-in-place-refusal]').dataset.old = 1")
    button.click()
    expect(note).to_contain_text(WORDS[409])
    expect(note).to_have_count(1)
    assert drawn(page) == ERROR
    assert note.get_attribute("data-old") is None


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("status", [503, 409])
def test_a_classic_in_place_notice_looks_as_a_converted_pages(
    page, component_origin, status, scheme
):
    """The same refusal in place on a classic page (Integration settings)
    and a converted one (Finishing setup's Load again): the same level, and
    the same colours, line, corners, room, type and icon."""
    looks, levels = [], []
    page.clock.install(time=NOW)
    for path, name in ((INTEGRATION, "Test access"), (LOAD_AGAIN, "Load again")):
        open_page(page, component_origin, path, width=1366, scheme=scheme)
        styled(page)
        refuse(page, component_origin, path, [status])
        page.get_by_role("button", name=name, exact=True).click()
        visible(page.locator(NOTE))
        levels.append(drawn(page))
        looks.append(read(page, f"main {NOTE}")["look"])
        page.unroute(component_origin + path)
    assert levels == [BESIDE[status]] * 2
    assert looks[0] == looks[1]


# A region the server redraws with its refusal in it, refused with 409
# ("changed since you looked"): the page, the step's action, the answer's
# component, the control, the refusal's hook and how it is drawn.
REGIONS = {
    "accept": (
        health_routed,
        {"accept_preview": (409, ACCEPT_CHANGED)},
        {"shown": ACCEPT_PAGE},
        HEALTH,
        "#accept-change",
        "Accept this change once",
        '[data-accept-refused="changed"]',
        ERROR,
    ),
    "restore": (
        restore_routed,
        {"group-preview": (409, CHANGED)},
        {"start": REVIEWING},
        RESTORE,
        "#restore-review",
        "Send these again",
        '[data-restore-refused="changed"]',
        FOCUSED_ERROR,
    ),
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("region", sorted(REGIONS))
def test_a_changed_refusal_in_a_region_is_the_error_notice(
    page, component_origin, axe_source, region, width, scheme
):
    """System health's Accept this change once and the restore review,
    refused with 409 and redrawn in place: the error notice with the error
    icon and role="alert", as the same refusal as a page is (no role where
    it takes focus), with no reload, nothing past the window and no axe
    violation."""
    routed, answers, start, path, selector, name, hook, level = REGIONS[region]
    routed(page, component_origin, answers, **start)
    open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    page.evaluate(MARK)
    area = page.locator(selector)
    area.get_by_role("button", name=name, exact=True).first.click()
    visible(area.locator(hook))
    assert drawn(page, f"{selector} {hook}") == level
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
