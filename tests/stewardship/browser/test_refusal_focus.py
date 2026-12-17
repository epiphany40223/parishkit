"""A refused step's reason takes focus on Held emails and Restore review (#3119).

The button a refused step came from may be gone or unavailable in the
answer, and focus then went to the region's hidden heading above the table:
the page scrolled up to it, and a screen reader heard only that the server
did not accept this. Here: each refusal on both pages takes focus, in view,
said once (by focus, so no live region says anything) and the table stays
where it was. A refusal that is not marked to take focus still hands focus
back to its control and announces the fixed sentence.
"""

import pytest

from . import held_emails_components as held
from . import restore_review_components as restore
from .system_health_components import ACCEPT_CHANGED, ACCEPT_PAGE
from .test_campaign_stepper import CHANGED_SPOKEN, SNAPSHOT_SPOKEN
from .test_restore_review import _not_reloaded, _routed, _top
from .test_system_health import BACKUP_PAGE
from .test_system_health import _routed as health_routed
from .waits import focused, painted, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

NOT_ACCEPTED = "The server did not accept this. Please check the form and try again."
# Each refused confirm: its page, the answer's status and state, and words
# of its reason. "decided", "superseded" and "elsewhere" leave the send's
# button unavailable on Held emails.
HELD = {
    "signed-out": (403, held.SIGNED_OUT, "Your sign-in has ended"),
    "changed": (409, held.CHANGED, "Something changed since you looked"),
    "decided": (409, held.DECIDED, "Something changed since you looked"),
    "superseded": (409, held.SUPERSEDED, "would arrive out of order"),
    "elsewhere": (409, held.HELD_ELSEWHERE, "An earlier restore still holds"),
    "invalid": (400, held.INVALID, "That request could not be read"),
}
DECISIONS = {
    "signed-out": (403, restore.DECISION_SIGNED_OUT, "Your sign-in has ended"),
    "changed": (409, restore.CHANGED, "Something changed since you looked"),
    "superseded": (409, restore.SUPERSEDED, "would arrive out of order"),
    "elsewhere": (409, restore.HELD_ELSEWHERE, "An earlier restore still holds"),
    "invalid": (400, restore.INVALID, "That request could not be read"),
}
RELEASES = {
    "signed-out": (403, restore.SIGNED_OUT, "Your sign-in has ended"),
    "needs-holds": (409, restore.RELEASE_NEEDS_HOLDS, "3 emails still need a hold"),
    "blocked": (409, restore.RELEASE_REFUSED, "a purge is still running"),
}
# A step's page, region and actions (preview, then the refused confirm), the
# states it opens and previews in, its opening and confirming buttons, and
# its refusals.
STEPS = {
    "held": (
        (held.PAGE, "#held-emails", "group", held.PAGE, held.PREVIEW),
        ("Assume these were sent", "Confirm: assume sent"),
        HELD,
    ),
    "decision": (
        (
            restore.PAGE,
            "#restore-review",
            "group",
            restore.REVIEWING,
            restore.GROUP_PREVIEW,
        ),
        ("Assume these were sent", "Confirm: assume sent"),
        DECISIONS,
    ),
    "release": (
        (
            restore.PAGE,
            "#restore-review",
            "release",
            restore.REVIEWING,
            restore.RELEASE_PREVIEW,
        ),
        ("Release the site", "Confirm: release the site"),
        RELEASES,
    ),
}
# Where the notice stands against the part of the window a focused element is
# scrolled into: below a phone's sticky top bar, above the window's foot.
PLACE = """node => {
  const bar = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop);
  const box = node.getBoundingClientRect();
  return {above: box.top - (bar || 0), below: innerHeight - box.bottom};
}"""


@pytest.mark.parametrize("size", [(1280, 900), (320, 640)])
@pytest.mark.parametrize(
    ("step", "refusal"),
    [(step, refusal) for step in STEPS for refusal in STEPS[step][2]],
)
def test_a_refusals_reason_takes_focus_and_is_said_once(
    page, component_origin, step, refusal, size
):
    """The reason has focus, in view, once; the page scrolls only as far as
    showing it needs, the table keeps its place, and nothing is reloaded."""
    (address, selector, name, start, preview), (opens, confirms), refusals = STEPS[step]
    status, answer, words = refusals[refusal]
    page.set_viewport_size({"width": size[0], "height": size[1]})
    _routed(
        page,
        component_origin,
        {f"{name}-preview": (200, preview), f"{name}-confirm": (status, answer)},
        start=start,
        address=address,
    )
    page.goto(component_origin + address)
    kept = _not_reloaded(page)
    region = page.locator(selector)
    region.get_by_role("button", name=opens, exact=True).first.click()
    confirm = region.get_by_role("button", name=confirms)
    visible(confirm)
    if name == "group":
        region.get_by_label("Why (kept in the System logs)").fill("In the log.")
    # Firefox scrolls the typed field into view at its next refresh (#1037).
    painted(page)
    confirm.scroll_into_view_if_needed()
    painted(page)
    table = region.locator("table")
    place = _top(table)
    before = table.bounding_box()["y"]
    page.evaluate(SNAPSHOT_SPOKEN)
    confirm.click()
    reason = region.locator("[data-restore-refused]")
    focused(reason)
    assert words in reason.inner_text()
    painted(page)
    # Its place in the page never changes.
    assert _top(table) == pytest.approx(place, abs=1)
    found = reason.evaluate(PLACE)
    assert found["above"] >= -1 and found["below"] >= -1, found
    if table.bounding_box()["y"] != pytest.approx(before, abs=1):
        # The reason was out of view: focus scrolled it just into view, and
        # no further. A release's is drawn at the page's foot, where Chromium
        # once moved the table although the reason was in view.
        assert min(found["above"], found["below"]) == pytest.approx(0, abs=1), found
    # Past ui-v1.js's short announcement delay.
    page.wait_for_timeout(300)
    assert page.evaluate(CHANGED_SPOKEN) == []
    assert region.locator('[role="alert"]').count() == 0
    assert kept()


def test_an_unmarked_refusal_returns_focus_and_says_the_fixed_sentence(
    page, component_origin
):
    """System health's Accept this change once, refused in its region: its
    notice is an alert and is not marked, so focus returns to the button and
    the page's live region says the fixed sentence, as before."""
    health_routed(
        page,
        component_origin,
        {"accept_preview": (409, ACCEPT_CHANGED)},
        shown=ACCEPT_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    region = page.locator("#accept-change")
    button = region.get_by_role("button", name="Accept this change once", exact=True)
    page.evaluate(SNAPSHOT_SPOKEN)
    button.click()
    visible(region.locator('[role="alert"][data-accept-refused="changed"]'))
    focused(button)
    page.wait_for_timeout(300)
    assert page.evaluate(CHANGED_SPOKEN) == [NOT_ACCEPTED]
