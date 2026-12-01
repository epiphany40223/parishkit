"""sync.js's request primitives in a browser, each on its own: a request
made for an acting control (UI-R-023), the single focus owner a page may
take over, and the one way to ask whether a modal dialog is open.

The probes are made on a module's page through window.ParishKitSync, the
API the page scripts use, outside the page's own content (its
coordinator, module-requests.js, leaves them alone); the module pages'
tests check each in use.
"""

import pytest

from .conftest import ENGINES, visit
from .test_modules_browser import until

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

MODULE = "/modules/fake-module/"

# A read form and a button outside it that acts for it, with the form's
# status line; their region is the probe itself.
ACTING = """() => {
  const box = document.createElement("div");
  box.id = "probe";
  box.innerHTML =
    '<form id="pf" method="get" action="/probe-actor/" data-inplace' +
    ' data-inplace-region="probe" data-inplace-status="pl"' +
    ' data-inplace-working="Turning on…"></form>' +
    '<button type="button" id="pact" aria-describedby="pl">Turn on</button>' +
    '<p class="status-line" id="pl" role="status"></p>';
  document.body.appendChild(box);
}"""


def acting(page, app):
    """The module's page with the acting probe, and its requests held."""
    visit(page, app.url(MODULE))
    page.evaluate(ACTING)
    held = []
    page.route("**/probe-actor/**", lambda route: held.append(route))
    return held


def submit(page):
    """Submit the probe's form for its button (ParishKitSync.submit)."""
    page.evaluate(
        "window.ParishKitSync.submit(document.getElementById('pf'),"
        " document.getElementById('pact'))"
    )


def test_a_request_made_for_an_actor_shows_it_working(page, app):
    """A control that acts for a form it doesn't submit is busy while the
    request is out, as a submitter is: the busy reason, aria-busy and the
    spinner, the working words on the form's line; all of it goes when
    the answer comes, and nothing of the actor stays on the form."""
    held = acting(page, app)
    submit(page)
    until(page, lambda: len(held) == 1)
    actor = page.locator("#pact")
    assert actor.get_attribute("aria-busy") == "true"
    assert actor.get_attribute("aria-disabled") == "true"
    assert actor.get_attribute("data-unavailable") == "busy"
    assert actor.locator(".spinner").count() == 1
    assert page.locator("#pl").text_content() == "Turning on…"
    held[0].fulfill(status=204, headers={"X-ParishKit-Status": "Done."})
    until(page, lambda: actor.get_attribute("aria-busy") is None)
    assert actor.get_attribute("data-unavailable") is None
    assert actor.get_attribute("aria-disabled") is None
    assert actor.locator(".spinner").count() == 0
    assert page.locator("#pl").text_content() == "Done."
    assert page.evaluate("document.getElementById('pf').pkActor") is None


def test_an_unavailable_actor_sends_nothing(page, app):
    """An actor with a reason refuses the submission, as an unavailable
    submitter does (UI-R-013)."""
    held = acting(page, app)
    page.evaluate(
        "window.ParishKitSync.addReason(document.getElementById('pact'), 'wait')"
    )
    submit(page)
    page.wait_for_timeout(200)
    assert held == []
    assert page.locator("#pact").get_attribute("aria-busy") is None
