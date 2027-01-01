"""sync.js's request primitives in a browser, each on its own: a request
made for an acting control (UI-R-023), the single focus owner a page may
take over, and the one way to ask whether a modal dialog is open.

The probes are made on a module's page through window.ParishKitSync, the
API the page scripts use, outside the page's own content (its
coordinator, module-requests.js, leaves them alone); the module pages'
tests check each in use.
"""

import pytest

from .conftest import ENGINES, description, line_html, marked, visit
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
    '<button type="button" id="pact" aria-describedby="pl-reason">Turn on</button>' +
    'PL';
  document.body.appendChild(box);
}""".replace("PL", line_html("pl"))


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
    spinner, the working words on the form's line, which are its whole
    description; all of it goes when the answer comes, its description
    too, and nothing of the actor stays on the form."""
    held = acting(page, app)
    assert description(page, "#pact") == []
    submit(page)
    until(page, lambda: len(held) == 1)
    actor = page.locator("#pact")
    assert actor.get_attribute("aria-busy") == "true"
    assert actor.get_attribute("aria-disabled") == "true"
    assert actor.get_attribute("data-unavailable") == "busy"
    assert actor.locator(".spinner").count() == 1
    assert page.locator("#pl").text_content() == "Turning on…"
    assert description(page, "#pact") == ["Turning on…"]
    held[0].fulfill(status=204, headers=marked(page, **{"X-ParishKit-Status": "Done."}))
    until(page, lambda: actor.get_attribute("aria-busy") is None)
    assert actor.get_attribute("data-unavailable") is None
    assert actor.get_attribute("aria-disabled") is None
    assert actor.locator(".spinner").count() == 0
    assert page.locator("#pl").text_content() == "Done."
    assert description(page, "#pact") == []
    assert page.evaluate("document.getElementById('pf').pkActor") is None


def test_an_unavailable_actor_sends_nothing(page, app):
    """An actor with a reason refuses the submission, as an unavailable
    submitter does, and is described by the reason's words (UI-R-013)."""
    held = acting(page, app)
    page.evaluate(
        "window.ParishKitSync.addReason(document.getElementById('pact'), 'wait')"
    )
    assert description(page, "#pact") == ["Wait for the current change to finish."]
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
    'PL' +
    '<a href="#" data-focus-key="row-7-edit">Edit</a>';
  document.body.appendChild(box);
  window.ended = null;
  document.getElementById("pf").addEventListener("parishkit:ended", (event) => {
    window.ended = event.detail.focus ? event.detail.focus.id : "";
  });
}""".replace("PL", line_html("pl"))

ANSWER = '<button type="button" id="pnew" data-inplace-focus>New</button>'


@pytest.mark.parametrize("owned", [True, False], ids=["owned", "helper's"])
def test_a_page_that_owns_focus_gets_the_target_instead(page, app, owned):
    """Where a page script owns focus (data-focus-owned), sync.js moves no
    focus after an answer: the form's "parishkit:ended" names the target
    it would have focused (the answer's data-inplace-focus), for the
    owner to honour. Elsewhere sync.js focuses it, as before."""
    visit(page, app.url(MODULE))
    page.evaluate(FOCUSING, owned)
    headers = {"Content-Type": "text/html", "X-ParishKit-Region": "probe"}
    headers = marked(page, **headers)
    page.route(
        "**/probe-focus/**",
        lambda route: route.fulfill(
            status=200,
            headers=headers,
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
    'PDL' +
    '<button type="button" id="pdc" data-dialog-close>Cancel</button>' +
    '<button id="pdg" aria-describedby="pdl-reason">Delete</button></form>';
  const region = document.createElement("div");
  region.id = "pd-region";
  region.appendChild(dialog);
  document.body.appendChild(region);
  dialog.showModal();
}""".replace("PDL", line_html("pdl"))


def test_a_dialog_waits_for_its_request_with_cancel_saying_why(page, app):
    """While a dialog's request is out its Cancel is unavailable with the
    request's working words (its busy reason, on the dialog's line, a line
    in two parts; UI-R-013): they are its whole description, as they are
    the busy submitter's, read from the line's outcome part, which has
    them, never its empty reason part. Escape and Cancel leave it open,
    and a dialog closed anyway (a script, a browser's second Escape) opens
    again. Once the request ends Cancel is available again, with no
    description, and closes it."""
    visit(page, app.url(MODULE))
    held = []
    page.route("**/probe-dialog/**", lambda route: held.append(route))
    page.evaluate(DIALOG)
    assert description(page, "#pdc") == []
    assert description(page, "#pdg") == []
    page.locator("#pdg").click()
    until(page, lambda: len(held) == 1)
    cancel = page.locator("#pdc")
    assert cancel.get_attribute("aria-disabled") == "true"
    assert cancel.get_attribute("data-unavailable") == "busy"
    assert description(page, "#pdc") == ["Deleting…"]
    assert description(page, "#pdg") == ["Deleting…"]
    assert page.locator("#pdl").text_content() == "Deleting…"
    page.keyboard.press("Escape")
    cancel.click(force=True)
    assert page.evaluate("document.getElementById('pd').open") is True
    page.evaluate("document.getElementById('pd').close()")
    # "close" is queued as a task: the dialog opens again from it.
    until(page, lambda: page.evaluate("document.getElementById('pd').open"))
    held[0].fulfill(status=204, headers=marked(page, **{"X-ParishKit-Status": "Kept."}))
    until(page, lambda: cancel.get_attribute("aria-disabled") is None)
    assert cancel.get_attribute("aria-describedby") is None
    assert description(page, "#pdg") == []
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


# ---- Back from the back/forward cache ----------------------------------------

PAGESHOW = (
    "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
)


def test_a_request_out_when_the_page_comes_back_ends_unanswered(page, app):
    """A page back from the back/forward cache with a request out never
    shows its answer: the request ends as failed (its form's
    "parishkit:ended", not swapped), its acting control is available
    again, its line says it didn't finish, and an answer that still comes
    changes nothing. Focus stays where it was."""
    held = acting(page, app)
    page.evaluate(
        "() => { window.ended = []; document.getElementById('pf')"
        ".addEventListener('parishkit:ended', (event) =>"
        " window.ended.push(event.detail.swapped)); }"
    )
    page.locator("#pact").focus()
    submit(page)
    until(page, lambda: len(held) == 1)
    page.evaluate(PAGESHOW)
    actor = page.locator("#pact")
    assert actor.get_attribute("aria-busy") is None
    assert actor.get_attribute("data-unavailable") is None
    assert actor.locator(".spinner").count() == 0
    assert (
        page.evaluate("document.getElementById('pf').getAttribute('data-unavailable')")
        is None
    )
    assert page.locator("#pl").text_content().startswith("This didn't finish")
    assert page.evaluate("window.ended") == [False]
    assert page.evaluate("document.activeElement.id") == "pact"
    held[0].fulfill(status=204, headers=marked(page, **{"X-ParishKit-Status": "Done."}))
    page.wait_for_timeout(200)
    assert page.locator("#pl").text_content().startswith("This didn't finish")
    assert page.evaluate("window.ended") == [False]
    page.evaluate(PAGESHOW)  # nothing out: nothing to end
    assert page.evaluate("window.ended") == [False]


# The acting probe, sending a POST: a change, whose request lose() aborts
# too, and the page's sends of it (window.posts) and the form's
# "parishkit:ended" events (window.ended) counted.
POSTING = """() => {
  const form = document.getElementById("pf");
  form.method = "post";
  form.action = "/probe-post/";
  window.ended = [];
  form.addEventListener("parishkit:ended", (event) =>
    window.ended.push(event.detail.swapped));
  const send = window.fetch;
  window.posts = 0;
  window.fetch = function (url, options) {
    if (String(url).indexOf("/probe-post/") >= 0) {
      window.posts += 1;
    }
    return send.apply(this, arguments);
  };
}"""

# A late body: the probe's answer's body is read at once, but handed to
# sync.js's callback only when the test says so (window.releaseBody), as
# when it finishes arriving after the page came back. ``kind`` is "json"
# or "text".
LATE_BODY = """(kind) => {
  const read = Response.prototype[kind];
  window.releaseBody = null;
  Response.prototype[kind] = function () {
    if (this.url.indexOf("/probe-post/") < 0) {
      return read.call(this); // another read (the maintenance check's)
    }
    return read.call(this).then((body) => new Promise((resolve) => {
      window.releaseBody = () => resolve(body);
    }));
  };
}"""


def posting(page, app):
    """The module's page with the POST probe; its POSTs held (returned)."""
    visit(page, app.url(MODULE))
    page.evaluate(ACTING)
    page.evaluate(POSTING)
    held = []
    page.route("**/probe-post/**", lambda route: held.append(route))
    return held


def lost_alone(page):
    """The probe's request ended once, as lost, and nothing is out now."""
    assert page.locator("#pl").text_content().startswith("This didn't finish")
    assert page.evaluate("window.ended") == [False]
    assert (
        page.evaluate("document.getElementById('pf').getAttribute('data-unavailable')")
        is None
    )


@pytest.mark.parametrize("late", ["json", "text", "network"])
def test_a_late_answer_after_the_page_came_back_leaves_a_newer_request(page, app, late):
    """A request lost when the page came back stays ended whatever of it
    still comes: a JSON refusal's body or a region's HTML that finishes
    arriving later, or the network error its aborted fetch rejects with.
    None of it ends the form's newer request (its busy state, its working
    words), says anything on the line, or ends the request again."""
    held = posting(page, app)
    if late != "network":
        page.evaluate(LATE_BODY, late)
    submit(page)
    until(page, lambda: len(held) == 1)
    if late == "json":
        held[0].fulfill(
            status=409,
            headers={"Content-Type": "application/json"},
            body='{"error": "conflict", "message": "Refused."}',
        )
    elif late == "text":
        held[0].fulfill(
            status=200,
            headers=marked(
                page, **{"Content-Type": "text/html", "X-ParishKit-Region": "probe"}
            ),
            body="<p id='swapped'>Swapped.</p>",
        )
    if late != "network":
        until(page, lambda: page.evaluate("window.releaseBody !== null"))
    page.evaluate(PAGESHOW)
    page.wait_for_timeout(100)  # the aborted fetch's rejection, if any
    lost_alone(page)
    submit(page)
    until(page, lambda: len(held) == 2)
    if late != "network":
        page.evaluate("window.releaseBody()")
    page.wait_for_timeout(200)
    assert (
        page.evaluate("document.getElementById('pf').getAttribute('data-unavailable')")
        == "busy"
    )
    assert page.locator("#pact").get_attribute("aria-busy") == "true"
    assert page.locator("#pl").text_content() == "Turning on…"
    assert page.locator("#swapped").count() == 0
    assert page.evaluate("window.ended") == [False]
    held[1].fulfill(status=204, headers=marked(page, **{"X-ParishKit-Status": "Done."}))
    until(page, lambda: page.locator("#pl").text_content() == "Done.")
    assert page.evaluate("window.ended") == [False, False]


@pytest.mark.parametrize("refresh", ["token", "none"])
@pytest.mark.parametrize("why", ["ended", "out_of_date"])
def test_a_token_refresh_after_the_page_came_back_sends_nothing(
    page, app, why, refresh
):
    """A request waiting on a CSRF token refresh when the page comes back
    (the session had ended, or its first send was refused as out of date)
    is lost there: when the refresh answers, with a token or without one,
    nothing is sent (no fetch at all, not only no request on the wire) and
    nothing more is said or ended."""
    held = posting(page, app)
    refreshes = []
    page.route("**/session/csrf-token**", lambda route: refreshes.append(route))
    if why == "ended":
        # A first change finds the session ended; the next one refreshes
        # its token before sending.
        submit(page)
        until(page, lambda: len(held) == 1)
        held[0].fulfill(
            status=401,
            headers={"Content-Type": "application/json"},
            body='{"error": "signed_out", "message": "Signed out."}',
        )
        until(page, lambda: page.evaluate("window.ended") == [False])
        page.evaluate("window.ended = []")
    submit(page)
    if why == "out_of_date":
        until(page, lambda: len(held) == 1)
        held[0].fulfill(
            status=403,
            headers={"Content-Type": "application/json"},
            body='{"error": "out_of_date", "message": "Out of date."}',
        )
    until(page, lambda: len(refreshes) == 1)
    posts = page.evaluate("window.posts")
    page.evaluate(PAGESHOW)
    lost_alone(page)
    if refresh == "token":
        refreshes[0].fulfill(
            status=200,
            headers=marked(page, **{"Content-Type": "application/json"}),
            body='{"token": "fresh"}',
        )
    else:
        refreshes[0].fulfill(status=500, body="")
    page.wait_for_timeout(300)
    assert page.evaluate("window.posts") == posts
    assert len(held) == 1
    lost_alone(page)


def test_a_change_out_when_the_page_comes_back_is_aborted(page, app):
    """A change (a POST) still out when the page comes back is aborted
    there, not only left unanswered: a body not yet sent never goes. Its
    line says it didn't finish, once."""
    held = posting(page, app)
    failed = []
    page.on(
        "requestfailed",
        lambda request: "/probe-post/" in request.url and failed.append(request),
    )
    submit(page)
    until(page, lambda: len(held) == 1)
    page.evaluate(PAGESHOW)
    until(page, lambda: len(failed) == 1)
    lost_alone(page)
