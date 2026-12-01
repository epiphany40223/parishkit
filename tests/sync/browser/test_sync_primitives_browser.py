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


# ---- The focus owner -------------------------------------------------------

# A read form whose answer replaces the probe with a button marked as the
# place focus goes (data-inplace-focus); ``owned`` puts the probe inside a
# container whose page script owns focus (data-focus-owned).
FOCUSING = """(owned) => {
  const box = document.createElement("div");
  if (owned) {
    box.setAttribute("data-focus-owned", "");
  }
  box.innerHTML =
    '<div id="probe"><form id="pf" method="get" action="/probe-focus/"' +
    ' data-inplace data-inplace-region="probe" data-inplace-status="pl">' +
    '<button id="pgo">Go</button></form></div>' +
    '<p class="status-line" id="pl" role="status"></p>' +
    '<a href="#" data-focus-key="row-7-edit">Edit</a>';
  document.body.appendChild(box);
  window.ended = null;
  document.getElementById("pf").addEventListener("parishkit:ended", (event) => {
    window.ended = event.detail.focus ? event.detail.focus.id : "";
  });
}"""

ANSWER = '<button type="button" id="pnew" data-inplace-focus>New</button>'


@pytest.mark.parametrize("owned", [True, False], ids=["owned", "helper's"])
def test_a_page_that_owns_focus_gets_the_target_instead(page, app, owned):
    """Where a page script owns focus (data-focus-owned), sync.js moves no
    focus after an answer: the form's "parishkit:ended" names the target
    it would have focused (the answer's data-inplace-focus), for the
    owner to honour. Elsewhere sync.js focuses it, as before."""
    visit(page, app.url(MODULE))
    page.evaluate(FOCUSING, owned)
    page.route(
        "**/probe-focus/**",
        lambda route: route.fulfill(
            status=200,
            headers={"Content-Type": "text/html", "X-ParishKit-Region": "probe"},
            body=ANSWER,
        ),
    )
    page.locator("#pgo").focus()
    page.keyboard.press("Enter")
    until(page, lambda: page.evaluate("window.ended") is not None)
    assert page.evaluate("window.ended") == "pnew"
    focused = page.evaluate("document.activeElement.id")
    assert focused == ("" if owned else "pnew")


def test_a_control_is_found_again_by_its_key(page, app):
    """focusKey names a control by its id, else its data-focus-key (row
    links have no id), and byFocusKey finds the control with that key
    now: the one that took its place after a redraw."""
    visit(page, app.url(MODULE))
    page.evaluate(FOCUSING, True)
    keys = page.evaluate(
        "() => { const sync = window.ParishKitSync;"
        " const link = document.querySelector('[data-focus-key]');"
        " const key = sync.focusKey(link);"
        " link.replaceWith(link.cloneNode(true));"
        " const again = sync.byFocusKey(key);"
        " return [key, sync.focusKey(document.getElementById('pgo')),"
        "  again !== link && again.isConnected]; }"
    )
    assert keys == ["row-7-edit", "pgo", True]


# ---- Modal dialogs -------------------------------------------------------------


def test_any_modal_dialog_is_found_however_it_was_opened(page, app):
    """modalDialog finds an open modal dialog from the page itself
    (dialog:modal), whatever opened it: a bare showModal() by a script
    included. A dialog shown without being modal isn't one."""
    visit(page, app.url(MODULE))
    found = page.evaluate(
        "() => { const sync = window.ParishKitSync;"
        " const dialog = document.createElement('dialog');"
        " dialog.id = 'bare'; document.body.appendChild(dialog);"
        " const before = sync.modalDialog();"
        " dialog.show(); const shown = sync.modalDialog(); dialog.close();"
        " dialog.showModal(); const modal = sync.modalDialog();"
        " dialog.close();"
        " return [before, shown, modal && modal.id]; }"
    )
    assert found == [None, None, "bare"]


# A dialog whose form a request is out for: Cancel (data-dialog-close) and
# the button that sent it share the dialog's line.
DIALOG = """() => {
  const dialog = document.createElement("dialog");
  dialog.id = "pd";
  dialog.innerHTML =
    '<form id="pdf" method="get" action="/probe-dialog/" data-inplace' +
    ' data-inplace-region="pd-region" data-inplace-working="Deleting…">' +
    '<p class="status-line" id="pdl" role="status"></p>' +
    '<button type="button" id="pdc" data-dialog-close>Cancel</button>' +
    '<button id="pdg" aria-describedby="pdl">Delete</button></form>';
  const region = document.createElement("div");
  region.id = "pd-region";
  region.appendChild(dialog);
  document.body.appendChild(region);
  dialog.showModal();
}"""


def test_a_dialog_waits_for_its_request_with_cancel_saying_why(page, app):
    """While a dialog's request is out its Cancel is unavailable with the
    request's working words (its busy reason, on the dialog's line;
    UI-R-013), Escape and Cancel leave it open, and a dialog closed anyway
    (a script, a browser's second Escape) opens again. Once the request
    ends Cancel is available again and closes it."""
    visit(page, app.url(MODULE))
    held = []
    page.route("**/probe-dialog/**", lambda route: held.append(route))
    page.evaluate(DIALOG)
    page.locator("#pdg").click()
    until(page, lambda: len(held) == 1)
    cancel = page.locator("#pdc")
    assert cancel.get_attribute("aria-disabled") == "true"
    assert cancel.get_attribute("data-unavailable") == "busy"
    assert "pdl" in cancel.get_attribute("aria-describedby").split()
    assert page.locator("#pdl").text_content() == "Deleting…"
    page.keyboard.press("Escape")
    cancel.click(force=True)
    assert page.evaluate("document.getElementById('pd').open") is True
    page.evaluate("document.getElementById('pd').close()")
    # "close" is queued as a task: the dialog opens again from it.
    until(page, lambda: page.evaluate("document.getElementById('pd').open"))
    held[0].fulfill(status=204, headers={"X-ParishKit-Status": "Kept."})
    until(page, lambda: cancel.get_attribute("aria-disabled") is None)
    assert cancel.get_attribute("aria-describedby") is None
    assert page.locator("#pdl").text_content() == "Kept."
    cancel.click()
    assert page.evaluate("document.getElementById('pd').open") is False


@pytest.mark.parametrize("mark", ["data-opened-by", "data-return-focus"])
def test_a_closed_dialog_gives_focus_to_its_control_by_key(page, app, mark):
    """A dialog names the control that opened it by focus key
    (data-opened-by, from a data-dialog-open button, or data-return-focus,
    from ParishKitSync.openDialog; either way every close resets the
    dialog and clears its lines); closing it focuses the control with that
    key now, also one drawn again while it was open (a row's link, which
    has no id)."""
    visit(page, app.url(MODULE))
    page.evaluate(FOCUSING, True)
    page.evaluate(
        "(mark) => { const dialog = document.createElement('dialog');"
        " dialog.id = 'kd'; dialog.setAttribute(mark, 'row-7-edit');"
        " dialog.innerHTML ="
        "  '<button type=button id=kc data-dialog-close>Stay</button>';"
        " document.body.appendChild(dialog); dialog.showModal();"
        " const link = document.querySelector('[data-focus-key]');"
        " link.replaceWith(link.cloneNode(true)); }",
        mark,
    )
    page.locator("#kc").click()
    until(page, lambda: page.evaluate("!document.getElementById('kd').open"))
    until(
        page,
        lambda: (
            page.evaluate("document.activeElement.getAttribute('data-focus-key')")
            == "row-7-edit"
        ),
    )
