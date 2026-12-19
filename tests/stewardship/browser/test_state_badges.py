"""Report emails' and Integrations' states as family badges (#3419).

On each page every state is a word, an icon and a colour (UI-R-022,
UI-A-006), drawn inside its cell at 320 and 1366 px in light and dark, with
no sideways page scroll and no axe violation; the word is heard once, and
the spinner of a send in progress stands still under reduced motion. A badge
keeps its height whatever its state, so a state that changes in place moves
nothing (UI-R-011).
"""

import pytest

from parishkit.stewardship.accounts.integration_views import STATE_LABELS
from parishkit.stewardship.reports.report_email_list import (
    RESULT_LABELS,
    STATUS_LABELS,
)

from .integration_page_components import LIST_STATES
from .report_emails_components import STAFF_STATES, STATES
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

REPORT_STATES = {str(k): str(v) for k, v in (STATUS_LABELS | RESULT_LABELS).items()}
PAGES = {
    STATES: REPORT_STATES,
    STAFF_STATES: REPORT_STATES,
    LIST_STATES: {str(k): str(v) for k, v in STATE_LABELS.items()},
}

# Every badge drawn: its state, its words, whether its one icon is drawn,
# hidden from assistive technology and before the words, whether it spins,
# and whether it stays inside its cell.
BADGES = """() => [...document.querySelectorAll('[data-state-badge]')].map((badge) => {
  const marks = badge.querySelectorAll('svg.icon, .spinner');
  const [mark] = marks;
  const size = mark.getBoundingClientRect();
  const box = badge.getBoundingClientRect();
  const cell = badge.closest('td').getBoundingClientRect();
  const words = document.createRange();
  words.selectNodeContents(badge);
  words.setStartAfter(mark);
  return {
    state: badge.dataset.stateBadge,
    words: badge.textContent.trim(),
    height: box.height,
    icon: marks.length === 1 && mark.getAttribute('aria-hidden') === 'true'
      && size.width > 8 && size.height > 8
      && size.right <= words.getBoundingClientRect().left + 0.5,
    spins: getComputedStyle(mark).animationName !== 'none',
    inside: box.left >= cell.left - 0.5 && box.right <= cell.right + 0.5,
  };
})"""


def open_badges(page, origin, path, **look):
    """``path``'s badges, every past sends list opened."""
    problems = open_page(page, origin, path, **look)
    styled(page)
    page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    return page.evaluate(BADGES), problems


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_each_state_is_a_word_and_an_icon(
    page, component_origin, axe_source, path, width, scheme
):
    """Every state of the page, in its badge, on a page that fits."""
    drawn, problems = open_badges(
        page, component_origin, path, width=width, scheme=scheme
    )
    assert {badge["state"]: badge["words"] for badge in drawn} == PAGES[path]
    wrong = [
        badge
        for badge in drawn
        if not (badge["icon"] and badge["inside"]) or badge["spins"]
    ]
    assert wrong == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    assert problems == []


def test_a_status_that_changes_keeps_its_badges_height(page, component_origin):
    """UI-R-011: the spinner is as tall as the icons, so Upcoming to Sending
    to Done moves nothing."""
    drawn, _problems = open_badges(page, component_origin, STATES, width=1366)
    heights = {b["height"] for b in drawn if b["state"] in STATUS_LABELS}
    assert max(heights) - min(heights) < 0.5


def test_a_send_in_progress_spins(page, component_origin):
    """The one spinner turns unless the reader asked for less motion."""
    open_page(page, component_origin, STATES, width=1366)
    page.emulate_media(reduced_motion="no-preference")
    spinner = page.locator('[data-state-badge="sending"] .spinner').first
    assert spinner.evaluate("s => getComputedStyle(s).animationName") == "spin"


def test_a_states_word_is_heard_once(page, component_origin):
    """A status cell is named by its word alone, then its link."""
    from playwright.sync_api import expect

    open_page(page, component_origin, STAFF_STATES, width=1366)
    for word in ("Upcoming", "Sending", "Done"):
        cell = page.get_by_role("cell", name=word, exact=True)
        expect(cell).to_have_count(1)
    open_page(page, component_origin, LIST_STATES, width=1366)
    for word in ("Configured", "Needs attention Check it on System health"):
        expect(page.get_by_role("cell", name=word, exact=True)).to_have_count(1)
