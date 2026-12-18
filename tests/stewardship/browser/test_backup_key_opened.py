"""Confirming a backup key change's proof on the key page (#2637).

While a key change waits for its proof, the Key in use pane offers "I opened
the newest backup with the kept private key". It acts in place on that pane
(UX conventions, "In-place controls"): the confirmation posts the newest
backup the page showed, the pane is drawn again without the button and its
status line, which takes focus, says what was recorded, with no reload
and no jump to the top. Focus reading it is the only announcement: the line
is no live region and no other says it (UI-R-025, #3360). The page
fits 320 px and passes axe. Pages and answers are
``integration_dialog_components``'.
"""

import pytest

from .integration_dialog_components import (
    BACKUP_KEY_OPENED,
    BACKUP_KEY_WAITING,
    NEW_FINGERPRINT,
    NEWEST_BACKUP,
)
from .test_in_place import MARK, MARKED
from .test_integration_review_dialog import answer
from .waits import eventually

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
LABEL = "I opened the newest backup with the kept private key"
STATUS = "#backup-key-opened-status"
# The live regions (statuses, alerts, aria-live) whose text holds ``words``.
SAYING = """(words) => [...document.querySelectorAll(
    '[role="status"], [role="alert"], [aria-live]')]
  .filter((node) => node.textContent.includes(words))
  .map((node) => node.textContent.trim())"""


def opened(page, origin, width=1280):
    """Load the waiting page, marked so a reload shows; return script errors."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + BACKUP_KEY_WAITING)
    page.evaluate(MARK)
    return failures


# 700: just above the 40rem breakpoint, where a focus fallback once
# scrolled (#1618).
@pytest.mark.parametrize("width", [320, 700, 1280])
def test_the_confirmation_acts_in_place(page, component_origin, width):
    """The button posts the newest backup; the pane is drawn again in place
    with its status line, which takes focus and is in view, the button gone,
    nothing reloaded and no jump to the top."""
    bodies = answer(
        page, component_origin, BACKUP_KEY_WAITING, "opened", BACKUP_KEY_OPENED
    )
    failures = opened(page, component_origin, width)
    button = page.get_by_role("button", name=LABEL)
    button.scroll_into_view_if_needed()
    scrolled = page.evaluate("window.scrollY")
    # What the answer removes: the waiting line and the button's form, from
    # the line's top to the status line's top (margins included).
    removed = page.evaluate(
        """() => {
        const line = document.querySelector('#backup-key-opened')
            .previousElementSibling;
        return document.querySelector('#backup-key-opened-status')
            .getBoundingClientRect().top - line.getBoundingClientRect().top;
    }"""
    )
    assert removed > 0
    assert page.locator(STATUS).inner_text() == ""
    button.click()
    eventually(
        page,
        f"document.querySelector('{STATUS}').textContent.includes('Recorded')",
    )
    assert NEW_FINGERPRINT in page.locator(STATUS).inner_text()
    # The status line takes focus, so focus never falls back to the pane.
    eventually(page, "document.activeElement?.id === 'backup-key-opened-status'")
    # Focus reads it, so it is no live region, and past ui-v1.js's short
    # announcement delay no live region says it either.
    assert page.locator(STATUS).get_attribute("role") is None
    page.wait_for_timeout(300)
    assert page.evaluate(SAYING, "Recorded") == []
    assert page.get_by_role("button", name=LABEL).count() == 0
    assert len(bodies) == 1 and f"backup={NEWEST_BACKUP}" in bodies[0]
    assert page.evaluate(MARKED) == "kept"
    # Never a jump to the top, and the status line is where the reader is:
    # inside the window. The browser's scroll anchoring may move the window
    # by at most the removed line and form (it keeps the content below them
    # still), so any move is bounded by that height, never more (1 px for
    # rounding).
    after = page.evaluate("window.scrollY")
    assert abs(after - scrolled) <= removed + 1
    assert scrolled == 0 or after > 0
    box = page.locator(STATUS).bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= page.viewport_size["height"]
    assert not failures


def test_the_waiting_page_fits_320_px_and_passes_axe(
    page, component_origin, axe_source
):
    """The confirmation's pane fits a phone and passes the pinned axe scan."""
    failures = opened(page, component_origin, 320)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.evaluate(axe_source)
    violations = page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}
    })).violations.map(v => v.id)""")
    assert violations == []
    assert not failures
