"""Self-updating regions (``data-poll``) in a browser (#2460).

Sync UI spec, "Self-updating regions"; UI-R-012, UI-S-003. The engine is
about timing, so nothing here waits for time to pass: the page's clock is
held and moved by the test, and every read of the region is held until the
test answers it. ``Polled`` does both. A read is counted as the page sends
it, in the page, so "no read was sent" is known and not waited for.
"""

import re
import time

import pytest
from django.conf import settings as django_settings
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from playwright.sync_api import expect

from parishkit.sync.accounts import sessions

from .conftest import ENGINES, expect_console, visit
from .test_modules_browser import until

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

PAGE = "/fixture/poll/"
PAGESHOW = (
    "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
)
FAILING = "Couldn't check for updates — retrying."
WAITING = "Newer information is waiting until you finish here."

# Notes, before any page script runs: each region read as it is sent, and
# when its answer has been through the page's scripts (``settled``); each
# value the region has shown, in order. Times are the page's, so a held
# clock doesn't hold these: a MessageChannel's turn comes regardless.
WATCH = """(() => {
  window.pkReads = [];
  window.pkValues = [];
  const real = window.fetch;
  const turn = () => new Promise((done) => {
    const channel = new MessageChannel();
    channel.port1.onmessage = done;
    channel.port2.postMessage(0);
  });
  window.fetch = function (url, options) {
    const sent = real.apply(this, arguments);
    const headers = (options && options.headers) || {};
    if (headers["X-ParishKit-Read"] && headers["X-ParishKit-Region"]) {
      const read = { region: headers["X-ParishKit-Region"], settled: false };
      window.pkReads.push(read);
      sent.then((response) => response.clone().text()).catch(() => {})
        .then(turn).then(turn).then(() => { read.settled = true; });
    }
    return sent;
  };
  const note = () => {
    const value = document.getElementById("value");
    const last = window.pkValues[window.pkValues.length - 1];
    if (value && value.textContent !== last) window.pkValues.push(value.textContent);
  };
  new MutationObserver(note).observe(document, { childList: true, subtree: true });
})()"""
# A browser without AbortController: a dropped read can't be aborted, so its
# answer really does arrive late.
NO_ABORT = "window.AbortController = undefined"
# The tab's visibility, set by the test.
HIDE = """(state) => {
  const now = { configurable: true, get: () => state };
  Object.defineProperty(document, "visibilityState", now);
  document.dispatchEvent(new Event("visibilitychange"));
}"""

# A second region that reads itself, beside the first, with the same line.
SECOND = """() => {
  const second = document.createElement("div");
  second.id = "second";
  second.setAttribute("data-poll", "");
  second.setAttribute("data-poll-status", "live-status");
  document.getElementById("outer").after(second);
}"""


def value(text):
    """The region's content showing ``text``."""
    return f'<p id="value">{text}</p>'


class Polled:
    """The polled page: its clock, and its reads, held by the test."""

    def __init__(self, page, app, state):
        self.page, self.app, self.state = page, app, state
        self.held = []  # the reads sent and not yet answered, as routes
        self.taken = 0
        page.add_init_script(WATCH)
        # Held from before the page loads, so no time passes by itself.
        page.clock.install(time="2026-12-01T12:00:00Z")
        page.clock.pause_at("2026-12-01T12:00:01Z")
        page.route("**/fixture/poll/**", self._hold)

    def _hold(self, route):
        """Keep a region's read for the test; let anything else through."""
        if route.request.headers.get("x-parishkit-read") == "passive":
            self.held.append(route)
        else:
            route.fallback()

    def open(self, live=None, address=PAGE):
        """Open the page, its region showing ``live``."""
        if live is not None:
            self.state["live"] = live
        visit(self.page, self.app.url(address))
        self.quiet(0)
        return self

    def sent(self):
        """How many region reads the page has sent."""
        return self.page.evaluate("window.pkReads.length")

    def quiet(self, ms):
        """Move the clock ``ms`` on; no read may be sent in that time."""
        self.page.clock.run_for(ms)
        assert self.sent() == self.taken, f"a read within {ms} ms"

    def read(self, ms=0):
        """Move the clock ``ms`` on, when exactly one read must be sent, no
        sooner; return it, unanswered."""
        if ms:
            self.quiet(ms - 1)
        self.page.clock.run_for(1)
        assert self.sent() == self.taken + 1, f"not one read at {ms} ms"
        self.taken += 1
        until(self.page, lambda: self.held)
        return self.held.pop()

    def both(self, ms):
        """Move the clock ``ms`` on, when the page's two regions (``SECOND``)
        must each have sent one read; return them, ``live``'s first."""
        self.page.clock.run_for(ms)
        self.taken += 2
        assert self.sent() == self.taken
        until(self.page, lambda: len(self.held) == 2)
        reads = sorted(self.held, key=lambda r: r.request.headers["x-parishkit-region"])
        self.held.clear()
        return reads

    def settled(self, index=-1):
        """Wait until the page is done with a read's answer."""
        until(
            self.page,
            lambda: self.page.evaluate("(i) => window.pkReads.at(i).settled", index),
        )

    def answer(self, route, live=None, **instead):
        """Answer a read as the server does now (showing ``live``, if it is
        given), or with ``instead`` (a status, a body)."""
        if live is not None:
            self.state["live"] = live
        if instead:
            route.fulfill(**instead)
        else:
            route.fulfill(response=route.fetch())
        self.settled()

    def one_chain(self, ms=2000):
        """The region reads once per wait, not twice."""
        self.answer(self.read(ms), value(f"chain {self.taken}"))
        self.answer(self.read(2000), value(f"chain {self.taken}"))

    def shown(self):
        """Every value the region has shown, in order."""
        return self.page.evaluate("window.pkValues")


@pytest.fixture
def polled(page, app, fixture_urls):
    """The polled page, not opened yet."""
    return Polled(page, app, fixture_urls.STATE)


def press(page, button, line="Saved."):
    """Press a button and wait for its outcome."""
    page.locator(button).click()
    expect(page.locator("#act-status")).to_have_text(line)


def style(page, css):
    """Give the page a style sheet, which outlives the region's redraws
    (the CSP refuses a style attribute in an answer)."""
    page.evaluate(
        """(css) => {
          const sheet = new CSSStyleSheet();
          sheet.replaceSync(css);
          document.adoptedStyleSheets = [sheet];
        }""",
        css,
    )


# --- reading -----------------------------------------------------------------


def test_a_region_reads_itself_passively(polled, context):
    """UI-R-012, UI-S-003: 2 s after the page loads, a passive GET of the
    page's own address, query included; the answer is drawn in place, and
    the session isn't renewed."""
    name = django_settings.SESSION_COOKIE_NAME
    polled.open(address=PAGE + "?view=2#here")
    key = next(c["value"] for c in context.cookies() if c["name"] == name)
    session = SessionStore(session_key=key)
    before = session[sessions.ACTIVE_AT] = time.time() - 600
    session.save()
    route = polled.read(2000)
    request = route.request
    assert request.method == "GET"
    assert request.url == polled.app.url(PAGE + "?view=2")
    assert request.headers["x-parishkit-read"] == "passive"
    assert request.headers["x-parishkit-region"] == "live"
    polled.answer(route, value("two"))
    assert polled.shown() == ["one", "two"]
    assert SessionStore(session_key=key)[sessions.ACTIVE_AT] == before


def test_unchanged_reads_slow_down_and_a_change_speeds_up(polled):
    """2 s, 1.5 times longer after each unchanged read up to 10 s, 30 s
    after 10 of them; a change goes back to 2 s."""
    polled.open()
    for wait in [2000, 3000, 4500, 6750, *[10000] * 6, 30000]:
        polled.answer(polled.read(wait))
    assert polled.shown() == ["one"]
    polled.answer(polled.read(30000), value("two"))
    polled.answer(polled.read(2000))


def test_an_unchanged_region_is_left_alone(polled, page):
    """An answer that says what the region shows draws nothing, so nothing
    is announced again: not after a load, nor after an action's answer,
    though the CSRF token in the region differs in every answer."""
    form = "<form>{% csrf_token %}</form><time data-local-time datetime="
    live = value("one") + form + '"2026-12-01T12:00:00Z">Dec 1</time>'
    polled.open(live)
    polled.state["next"] = live.replace("one", "two")
    mark = "document.getElementById('value').dataset.mark"
    page.evaluate(mark + " = 'kept'")
    polled.answer(polled.read(2000))
    assert page.evaluate(mark) == "kept"
    press(page, "#act")
    page.evaluate(mark + " = 'kept'")
    polled.answer(polled.read())
    assert polled.shown() == ["one", "two"]
    assert page.evaluate(mark) == "kept"


# --- saves (round-5 finding 1) -----------------------------------------------


@pytest.mark.parametrize("aborts", [True, False])
def test_a_read_from_before_a_save_never_covers_its_result(polled, page, aborts):
    """Finding 1: a read answered by the server before a save, arriving
    after the save was drawn, is dropped (aborted where the browser can)."""
    if not aborts:
        page.add_init_script(NO_ABORT)
    failed = []
    page.on("requestfailed", lambda request: failed.append(request))
    polled.open()
    route = polled.read(2000)
    old = route.fetch()
    polled.state["next"] = value("saved")
    press(page, "#act")
    if aborts:
        until(page, lambda: route.request in failed)
    else:
        route.fulfill(response=old)
        polled.settled()
    assert polled.shown() == ["one", "saved"]
    polled.one_chain(0)


def hold_saves(page):
    """Hold the page's saves until the test lets them go."""
    saves = []
    page.route(
        "**/fixture/p*/",
        lambda route: (
            saves.append(route) if route.request.method == "POST" else route.fallback()
        ),
    )
    return saves


def test_a_read_answered_during_a_save_is_not_drawn(polled, page):
    """Finding 1: nothing is drawn under a save that is still out: the
    region may hold the form it came from."""
    page.add_init_script(NO_ABORT)
    polled.open()
    saves = hold_saves(page)
    polled.state["next"] = value("saved")
    route = polled.read(2000)
    page.locator("#act").click()
    until(page, lambda: saves)
    polled.answer(route, value("old"))
    assert polled.shown() == ["one"]
    saves[0].continue_()
    expect(page.locator("#act-status")).to_have_text("Saved.")
    assert polled.shown() == ["one", "saved"]
    polled.one_chain(0)


@pytest.mark.parametrize("button", ["#act", "#act-outer", "#ping"])
def test_regions_wait_for_a_request_and_read_after_it(polled, page, button):
    """No region reads while an in-place request is out, whichever region
    it is for; once it ends, each reads at once."""
    polled.open()
    saves = hold_saves(page)
    polled.state["next"] = value("one")
    page.locator(button).click()
    until(page, lambda: saves)
    polled.quiet(60000)
    saves[0].continue_()
    expect(page.locator(button)).not_to_have_attribute("aria-busy", "true")
    polled.one_chain(0)


def test_reads_start_again_after_a_request_that_failed(polled, page):
    """A request that ends badly ends the wait too."""
    polled.open()
    page.route(
        "**/fixture/ping/", lambda route: route.fulfill(status=500, body="Server Error")
    )
    page.locator("#ping").click()
    expect(page.locator("#act-status")).to_contain_text("couldn't finish")
    polled.one_chain(0)


def test_reads_start_again_after_a_request_that_cannot_be_built(polled, page):
    """Building the request throws (an address that is none), so nothing is
    sent: the form is idle again, its line says so, and the regions read."""
    polled.open()
    saves = hold_saves(page)
    page.evaluate(
        """() => {
          const form = document.getElementById("ping").form;
          form.method = "get";
          form.setAttribute("action", "http://[");
        }"""
    )
    page.locator("#ping").click()
    expect(page.locator("#act-status")).to_contain_text("didn't answer")
    expect(page.locator("#ping")).not_to_have_attribute("aria-busy", "true")
    assert saves == []
    polled.one_chain(0)


# --- the session (findings 2 and 3) -------------------------------------------


def hold_state(page):
    """Hold the page's reads of the session's state until the test answers."""
    held = []
    page.route("**/session/state", lambda route: held.append(route))
    return held


def end_session(polled, page, states):
    """End the session by another request's 401, a region's read being out."""
    page.evaluate(PAGESHOW)
    until(page, lambda: states)
    route = polled.read()
    states.pop().fulfill(status=401, json={"error": "signed_out"})
    expect(page.locator(".session-notice")).to_be_visible()
    return route


def test_an_ended_session_drops_the_read_that_is_out(polled, page):
    """Finding 2: an answer that arrives after the session ended isn't
    drawn, and nothing reads until the session is proved back. Finding 3:
    then one chain reads, not one more for the read that was out."""
    page.add_init_script(NO_ABORT)
    states = hold_state(page)
    polled.open()
    late = end_session(polled, page, states)
    polled.answer(late, value("late"))
    assert polled.shown() == ["one"]
    polled.quiet(120000)
    # An answer that proves nothing starts nothing.
    page.evaluate(PAGESHOW)
    until(page, lambda: states)
    with page.expect_event("requestfinished"):
        states.pop().fulfill(status=502, body="Bad Gateway")
    polled.quiet(120000)
    expect(page.locator(".session-notice")).to_be_visible()
    page.evaluate(PAGESHOW)
    until(page, lambda: states)
    states.pop().continue_()
    expect(page.locator(".session-notice")).to_have_count(0)
    polled.one_chain(0)


def test_a_read_out_across_an_end_and_a_resume_starts_no_second_chain(polled, page):
    """Finding 3: the old read, answered only after the session is back,
    is dropped; the region keeps one timer and one request."""
    page.add_init_script(NO_ABORT)
    states = hold_state(page)
    polled.open()
    late = end_session(polled, page, states)
    old = late.fetch()
    page.evaluate(PAGESHOW)
    until(page, lambda: states)
    states.pop().continue_()
    expect(page.locator(".session-notice")).to_have_count(0)
    route = polled.read()
    late.fulfill(response=old)
    polled.settled(-2)
    polled.quiet(15000)
    polled.answer(route, value("two"))
    polled.one_chain()
    assert polled.shown()[:2] == ["one", "two"]


def test_a_signed_out_read_stops_every_region(polled, page):
    """UI-S-003: a read's 401 shows the warning, keeps the person's edits
    and stops the page's other regions too."""
    edit = '<input id="edit" type="text">'
    polled.open(value("one") + edit)
    page.locator("#edit").fill("kept")
    page.evaluate(SECOND)
    first, _ = polled.both(2000)
    Session.objects.all().delete()
    first.fulfill(response=first.fetch())
    expect(page.locator(".session-notice")).to_contain_text(
        "This page stopped updating at"
    )
    expect(page.locator("#edit")).to_have_value("kept")
    polled.quiet(120000)


def test_regions_read_only_for_the_pages_own_account(polled, page):
    """A read answered for another account is not drawn and stops every
    region; once the page's own account is back, they read again, in one
    chain."""
    polled.open('<p id="value">{{ request.user.username }}</p>')
    page.context.clear_cookies()
    polled.app.sign_in(page.context, other=True)
    polled.answer(polled.read(2000))
    expect(page.locator(".session-notice")).to_contain_text(
        "You are signed in differently now. Reload this page."
    )
    polled.quiet(120000)
    assert polled.shown() == ["sync-test"]
    page.context.clear_cookies()
    polled.app.sign_in(page.context)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(page.locator(".session-notice")).to_have_count(0)
    polled.one_chain(0)


def test_a_read_without_an_accounts_mark_is_a_failed_one(polled, page):
    """Nobody knows whose it is: it isn't drawn, and the region reads on,
    slower."""
    polled.open()
    unmarked = {"Content-Type": "text/html", "X-ParishKit-Region": "live"}
    polled.answer(polled.read(2000), status=200, headers=unmarked, body=value("two"))
    polled.answer(polled.read(3000))
    assert polled.shown() == ["one"]
    expect(page.locator(".session-notice")).to_have_count(0)


# --- a Reveal that is given up -------------------------------------------------

REVEAL = """(id) => {
  const panel = document.createElement("div");
  panel.id = id;
  panel.setAttribute("data-reveal-secret", "");
  const form = document.getElementById("ping").form.cloneNode(true);
  form.removeAttribute("data-inplace");
  form.setAttribute("data-reveal-form", "");
  form.querySelector("button").id = id + "-reveal";
  const value = document.createElement("input");
  value.type = "password";
  value.setAttribute("data-reveal-value", "");
  const line = document.getElementById("live-status").cloneNode(true);
  for (const el of [line, ...line.querySelectorAll("[id]")]) {
    el.id = el.id.replace("live-status", id + "-line");
  }
  line.setAttribute("data-reveal-status", "");
  panel.append(form, value, line);
  document.getElementById("outer").after(panel);
}"""


@pytest.mark.parametrize("gone", [True, False])
def test_a_reveal_given_up_leaves_nothing_waiting(polled, page, gone):
    """A Reveal is abandoned, its panel having left the page, or because
    another panel's is sent: its form is idle again, and once the page's
    last request has ended, the regions read."""
    polled.open()
    saves = hold_saves(page)
    page.evaluate(REVEAL, "a")
    page.evaluate(REVEAL, "b")
    page.locator("#a-reveal").click()
    until(page, lambda: len(saves) == 1)
    polled.quiet(60000)
    if gone:
        page.evaluate("document.getElementById('a').remove()")
        page.evaluate(PAGESHOW)
    else:
        page.locator("#b-reveal").click()
        until(page, lambda: len(saves) == 2)
        expect(page.locator("#a-line")).to_have_text("")
        expect(page.locator("#a-reveal")).not_to_have_attribute("aria-busy", "true")
        polled.quiet(60000)
        saves[1].continue_()
        expect(page.locator("#b-line")).to_contain_text("couldn't finish")
    polled.one_chain(0)


# --- regions that come, go and are replaced (finding 4) ------------------------


def test_a_replaced_region_goes_on_reading(polled, page):
    """Finding 4: an action that replaces what holds the region leaves one
    poll, which updates the region now on the page."""
    polled.open()
    polled.answer(polled.read(2000))
    polled.state["next"] = value("saved")
    page.evaluate("document.getElementById('live').dataset.mark = 'old'")
    press(page, "#act-outer")
    assert page.evaluate("document.getElementById('live').dataset.mark") is None
    polled.answer(polled.read(), value("two"))
    expect(page.locator("#value")).to_have_text("two")
    polled.one_chain()


def test_a_region_starts_when_it_arrives_and_stops_when_it_goes(polled, page):
    """Finding 4: a region an answer brings starts reading; one an answer
    takes away sends nothing more."""
    polled.state["polled"] = False
    polled.state["next"] = value("one")
    polled.open()
    polled.quiet(60000)
    polled.state["polled"] = True
    press(page, "#act-outer")
    polled.one_chain()
    polled.state["polled"] = False
    page.locator("#act-outer").click()
    expect(page.locator("#no-live")).to_be_visible()
    polled.quiet(120000)


def test_an_answer_for_a_replaced_element_is_dropped(polled, page):
    """A page script puts a newer region in place while a read is out: the
    answer, asked for the old one, isn't drawn; the region reads again."""
    polled.open()
    route = polled.read(2000)
    page.evaluate(
        """() => {
          const old = document.getElementById("live");
          const fresh = old.cloneNode(true);
          fresh.querySelector("#value").textContent = "newer";
          old.replaceWith(fresh);
        }"""
    )
    polled.answer(route, value("stale"))
    assert polled.shown() == ["one", "newer"]
    polled.one_chain(0)


def test_a_region_a_script_replaced_is_not_drawn_again_unchanged(polled, page):
    """What the new element shows is noted when it arrives, so an answer
    that says the same draws nothing."""
    polled.open()
    page.evaluate(
        """() => {
          const old = document.getElementById("live");
          const fresh = old.cloneNode(true);
          old.replaceWith(fresh);
          window.pkNew = fresh.querySelector("#value");
        }"""
    )
    polled.answer(polled.read(2000))
    assert page.evaluate("window.pkNew.isConnected")


def test_a_region_inside_another_does_not_read_itself(polled, page):
    """The outer region's reads draw it, and its own content with it."""
    inner = '<div id="second" data-poll>{}</div>'
    polled.open(inner.format(value("one")))
    for text in ("two", "three"):
        route = polled.read(2000)
        assert route.request.headers["x-parishkit-region"] == "live"
        polled.answer(route, inner.format(value(text)))
        expect(page.locator("#second #value")).to_have_text(text)


def test_an_action_on_an_inner_region_is_not_taken_for_the_outers(polled, page):
    """An action's answer changed the inner region alone: an outer answer
    that says what the outer region showed before is news, and is drawn."""
    inner = '<div id="second" data-poll>{}</div>'
    polled.open(inner.format(value("one")))
    page.evaluate(
        "document.getElementById('act').form.dataset.inplaceRegion = 'second'"
    )
    polled.state["next"] = value("two")
    press(page, "#act")
    expect(page.locator("#second #value")).to_have_text("two")
    polled.answer(polled.read(), inner.format(value("one")))
    expect(page.locator("#second #value")).to_have_text("one")


# --- the tab, and a server that doesn't answer --------------------------------


def test_a_hidden_tab_reads_nothing(polled, page):
    """UI-R-012: hiding the tab drops the read that is out and stops; shown
    again, the region reads at once, in one chain."""
    page.add_init_script(NO_ABORT)
    polled.open()
    route = polled.read(2000)
    page.evaluate(HIDE, "hidden")
    polled.answer(route, value("late"))
    polled.quiet(120000)
    assert polled.shown() == ["one"]
    page.evaluate(HIDE, "visible")
    polled.one_chain(0)


def test_failed_reads_slow_down_and_say_so(polled, page):
    """A server that fails or doesn't answer is asked less and less often,
    up to 30 s; the third failure in a row is said on the region's line,
    until a read succeeds."""
    page.add_init_script(NO_ABORT)
    polled.open()
    line = page.locator("#live-status")
    polled.answer(polled.read(2000), status=502, body="Bad Gateway")
    # An answer without the region's header is no answer either.
    polled.answer(polled.read(3000), status=200, body="<p>Hello</p>")
    expect(line).to_have_text("")
    silent = polled.read(4500)  # not answered within 20 s
    polled.quiet(19999)
    expect(line).to_have_text("")
    page.clock.run_for(1)
    expect(line).to_have_text(FAILING)
    for wait in (6750, 10125, 15188, 22782, 30000):
        polled.answer(polled.read(wait), status=500, body="Server Error")
    expect(line).to_have_text(FAILING)
    # The one that was given up arrives after all: too late.
    silent.fulfill(response=silent.fetch())
    polled.settled(2)
    expect(line).to_have_text(FAILING)
    polled.answer(polled.read(30000), value("two"))
    expect(line).to_have_text("")
    polled.one_chain()


def test_regions_that_share_a_line_share_its_words(polled, page):
    """Two regions fail; the line says so until both are read again, and
    doesn't come and go meanwhile."""
    polled.open()
    page.evaluate(SECOND)
    for wait in (2000, 3000, 4500):
        for route in polled.both(wait):
            route.fulfill(status=502, body="Bad Gateway")
        polled.settled()
        polled.settled(-2)
    line = page.locator("#live-status")
    expect(line).to_have_text(FAILING)
    live, second = polled.both(6750)
    live.fulfill(response=live.fetch())
    polled.settled(-2)
    expect(line).to_have_text(FAILING)
    polled.answer(second)
    expect(line).to_have_text("")


def test_later_failures_replace_no_other_words(polled, page):
    """That reads fail is news once: what an action says on the line after
    that stays while they go on failing."""
    polled.open()
    for wait in (2000, 3000, 4500):
        polled.answer(polled.read(wait), status=502, body="Bad Gateway")
    line = page.locator("#live-status")
    expect(line).to_have_text(FAILING)
    page.evaluate(
        "ParishKitSync.say(document.getElementById('live-status'), 'Started.', 'ok')"
    )
    for wait in (6750, 10125):
        polled.answer(polled.read(wait), status=502, body="Bad Gateway")
    expect(line).to_have_text("Started.")


def test_a_region_without_a_line_is_reported(polled, page):
    """A region names no line, or one the page lacks: the console says so
    once, as its polling starts."""
    said = []
    page.on("console", lambda message: said.append(message.text))
    missing = "ParishKitSync: no status line (data-poll-status) for the region "
    expect_console(page.context, missing)
    polled.open()
    assert said == []
    page.evaluate(
        """() => {
          for (const [id, line] of [["second", null], ["third", "no-such-line"]]) {
            const region = document.createElement("div");
            region.id = id;
            region.setAttribute("data-poll", "");
            if (line) region.setAttribute("data-poll-status", line);
            document.getElementById("outer").after(region);
          }
        }"""
    )
    until(page, lambda: len(said) == 2)
    assert sorted(text.removeprefix(missing).split(",")[0] for text in said) == [
        "second",
        "third",
    ]
    page.clock.run_for(2000)
    until(page, lambda: len(polled.held) == 3)
    assert len(said) == 2


def test_a_deleted_target_is_said_and_read_no_more(polled, page):
    """Sync's own 404: what the region shows was deleted. The line says so,
    what it shows stays, and no read follows; an event that starts every
    poll afresh asks once more."""
    gone = {"error": "not_found", "message": "This no longer exists."}
    words = "This no longer exists; someone may have deleted it."
    line = page.locator("#live-status")
    polled.open()
    # A 404 that isn't Sync's own (a proxy's) is a failed read like others.
    polled.answer(polled.read(2000), status=404, body="Not Found")
    polled.answer(polled.read(3000), status=404, json=gone)
    expect(line).to_have_text(words)
    polled.quiet(120000)
    page.evaluate(PAGESHOW)
    polled.answer(polled.read(), status=404, json=gone)
    polled.quiet(120000)
    expect(line).to_have_text(words)
    assert polled.shown() == ["one"]
    page.evaluate(PAGESHOW)
    polled.answer(polled.read(), value("two"))
    expect(line).to_have_text("")
    polled.answer(polled.read(2000), status=404, json=gone)
    # A page script puts another region in its place: it is read.
    page.evaluate(
        """() => {
          const old = document.getElementById("live");
          old.replaceWith(old.cloneNode(true));
        }"""
    )
    polled.one_chain()
    expect(line).to_have_text("")


def test_a_failed_read_after_a_deletion_takes_its_words_back(polled, page):
    """What the region shows may be there again: nobody knows, and it reads on."""
    polled.open()
    polled.answer(polled.read(2000), status=404, json={"error": "not_found"})
    expect(page.locator("#live-status")).to_contain_text("no longer exists")
    page.evaluate(PAGESHOW)
    polled.answer(polled.read(), status=502, body="Bad Gateway")
    expect(page.locator("#live-status")).to_have_text("")
    polled.answer(polled.read(3000), value("two"))


def test_a_region_that_went_and_came_back_has_one_reader(polled, page):
    """The one before it was forgotten, or each event would make both read."""
    polled.open()
    polled.state.update(polled=False, next=value("one"))
    press(page, "#act-outer")
    polled.quiet(60000)
    polled.state["polled"] = True
    page.locator("#act-outer").click()
    expect(page.locator("#live")).to_be_visible()
    polled.answer(polled.read(2000))
    page.evaluate(PAGESHOW)
    polled.answer(polled.read())
    polled.one_chain(3000)


# --- a page script's own reads (ParishKitSync.passive) -------------------------


@pytest.fixture
def tail(polled, page):
    """Starts a script's reads on a page without a region; gives a function
    that answers one."""
    polled.state["polled"] = False
    polled.open()
    page.evaluate(
        """() => {
          window.said = [];
          window.busy = false;
          window.ParishKitSync.passive({
            region: "tail", address: () => "?tail=1", busy: () => window.busy,
            answered: (html) => html === "news",
            trouble: (words) => window.said.push(words),
          });
        }"""
    )

    def answer(ms, body=""):
        """The next read comes after ``ms``; answer it with ``body``."""
        route = polled.read(ms)
        real = route.fetch()
        headers = {**real.headers, "x-parishkit-region": "tail"}
        polled.answer(route, status=200, headers=headers, body=body)

    return answer


def test_a_scripts_reads_slow_down_as_a_regions_do(tail):
    """And are fast again after news."""
    for wait in [2000, 3000, 4500, 6750, *[10000] * 6, 30000]:
        tail(wait)
    tail(30000, "news")
    tail(2000)


def test_a_busy_scripts_reads_stay_within_ten_seconds(tail, page):
    """News may come at any moment, such as a quiet job's next line."""
    page.evaluate("window.busy = true")
    for wait in [2000, 3000, 4500, 6750, *[10000] * 9]:
        tail(wait)
    page.evaluate("window.busy = false")
    tail(10000)
    tail(30000)


def test_a_script_hears_of_the_third_failure(tail, polled, page):
    """Once, and when it is over; then that the session ended."""
    for wait, said in ((2000, []), (3000, []), (4500, [FAILING]), (6750, [FAILING])):
        polled.answer(polled.read(wait), status=502, body="Bad Gateway")
        assert page.evaluate("window.said") == said
    tail(10125)
    assert page.evaluate("window.said") == [FAILING, ""]
    Session.objects.all().delete()
    polled.answer(polled.read(3000))
    expect(page.locator(".session-notice")).to_be_visible()
    stopped = "Updates have stopped."
    assert page.evaluate("window.said") == [FAILING, "", stopped]


def test_an_ended_session_takes_back_retrying(polled, page):
    """The line doesn't say "retrying" once nothing is."""
    polled.open()
    for wait in (2000, 3000, 4500):
        polled.answer(polled.read(wait), status=502, body="Bad Gateway")
    expect(page.locator("#live-status")).to_have_text(FAILING)
    Session.objects.all().delete()
    polled.answer(polled.read(6750))
    expect(page.locator(".session-notice")).to_be_visible()
    expect(page.locator("#live-status")).to_have_text("")


def test_a_region_that_goes_takes_its_words_along(polled, page):
    """The line doesn't say "retrying" for a region an action removed."""
    polled.open()
    for wait in (2000, 3000, 4500):
        polled.answer(polled.read(wait), status=502, body="Bad Gateway")
    expect(page.locator("#live-status")).to_have_text(FAILING)
    polled.state.update(polled=False, next=value("one"))
    press(page, "#act-outer")
    polled.quiet(1)
    expect(page.locator("#live-status")).to_have_text("")


def test_an_answer_that_cannot_be_drawn_is_a_failed_read(polled, page):
    """Something throws while an answer is drawn: the region reads on,
    slower, and draws the same answer once it can."""
    button = '<button id="b" type="button">B</button>'
    polled.open(value("one") + button)
    page.evaluate(
        """() => {
          window.pkFocus = HTMLElement.prototype.focus;
          HTMLElement.prototype.focus = () => { throw new Error("no"); };
        }"""
    )
    for wait in (2000, 3000, 4500):
        # Lost with each redraw that failed on giving it back.
        page.evaluate("window.pkFocus.call(document.getElementById('b'))")
        polled.answer(polled.read(wait), value("three") + button)
    expect(page.locator("#live-status")).to_have_text(FAILING)
    page.evaluate("() => { HTMLElement.prototype.focus = window.pkFocus; }")
    polled.answer(polled.read(6750))
    expect(page.locator("#live-status")).to_have_text("")
    expect(page.locator("#value")).to_have_text("three")


def test_reads_go_on_during_an_update_and_draw_locked_controls(
    polled, page, settings, tmp_path
):
    """UI-R-013: while an update installs, a control a read brings is as
    unavailable as the page's own."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    polled.open()
    polled.answer(
        polled.read(2000),
        '<form method="post" action="/fixture/ping/" data-inplace>'
        '{% csrf_token %}<button id="late" type="submit">Late</button></form>',
    )
    expect(page.locator("#late")).to_have_attribute("aria-disabled", "true")


# --- what the person is doing in the region ------------------------------------

USES = {
    "a text edited": ('<input id="a" type="text" value="x">', "a.value = 'y'"),
    "a text area edited": ('<textarea id="a">x</textarea>', "a.value = 'y'"),
    "a box ticked": ('<input id="a" type="checkbox">', "a.checked = true"),
    "a default unticked": (
        '<input id="a" type="checkbox" checked>',
        "a.checked = false",
    ),
    "a list changed": (
        '<select id="a"><option>1<option>2</select>',
        "a.selectedIndex = 1",
    ),
    "a marked list changed": (
        '<select id="a"><option>1<option selected>2</select>',
        "a.selectedIndex = 0",
    ),
    "a multiple list changed": (
        '<select id="a" multiple><option>1<option>2</select>',
        "a.options[1].selected = true",
    ),
    "focus in a field": ('<input id="a" type="text">', "a.focus()"),
    "focus on a control without a key": (
        '<button type="button">B</button>',
        "document.querySelector('#live button').focus()",
    ),
    "text selected": (
        '<p id="a">words</p>',
        "getSelection().selectAllChildren(a)",
    ),
    "a dialog open": (
        '<dialog id="a"><button id="b" type="button">B</button></dialog>',
        "a.showModal()",
    ),
}
# The person is done: edits taken back, focus gone, nothing selected or open.
DONE = """() => {
  document.querySelectorAll("#live input, #live textarea").forEach((el) => {
    el.value = el.defaultValue;
    el.checked = el.defaultChecked;
  });
  document.querySelectorAll("#live select").forEach((list) => {
    const marked = [...list.options].findIndex((option) => option.defaultSelected);
    list.selectedIndex = marked < 0 && !list.multiple ? 0 : marked;
  });
  document.querySelectorAll("#live dialog[open]").forEach((el) => el.close());
  getSelection().removeAllRanges();
  document.activeElement.blur();
}"""


@pytest.mark.parametrize("use", list(USES))
def test_a_region_in_use_is_drawn_later(polled, page, use):
    """UI-R-012: an answer that would take an edit, a field's focus, focus
    that can't be given back, a selection or a dialog waits; the reads go
    on, and the first one after the person is done is drawn."""
    markup, act = USES[use]
    polled.open(value("one") + markup)
    page.evaluate(f"() => {{ const a = document.getElementById('a'); {act}; }}")
    polled.answer(polled.read(2000), value("two") + markup)
    polled.answer(polled.read(3000))
    assert polled.shown() == ["one"]
    page.evaluate(DONE)
    polled.answer(polled.read(4500))
    assert polled.shown() == ["one", "two"]


def test_a_number_half_typed_is_an_edit(polled, page):
    """The value of a field that holds "1e", no number yet, is empty, as in
    its markup: the browser alone knows that something is typed."""
    field = '<input id="a" type="number">'
    polled.open(value("one") + field)
    page.locator("#a").press_sequentially("1e")
    page.evaluate("document.activeElement.blur()")
    assert page.evaluate("document.getElementById('a').value") == ""
    polled.answer(polled.read(2000), value("two") + field)
    assert polled.shown() == ["one"]
    page.locator("#a").fill("")
    page.evaluate("document.activeElement.blur()")
    polled.answer(polled.read(3000))
    assert polled.shown() == ["one", "two"]


def test_a_newer_answer_that_waits_is_said_once(polled, page):
    """Once a changed answer has waited 10 s, the region's line says so,
    once; the words give way to those of failed reads, come back after
    them, and go when the answer is drawn."""
    page.add_init_script(
        """document.addEventListener("DOMContentLoaded", () => {
          const line = document.getElementById("live-status-outcome");
          window.pkSaid = [];
          new MutationObserver(() => {
            const last = window.pkSaid[window.pkSaid.length - 1] || "";
            if (line.textContent !== last) window.pkSaid.push(line.textContent);
          }).observe(line, { childList: true, subtree: true, characterData: true });
        })"""
    )
    box = '<input id="a" type="checkbox">'
    polled.open(value("one") + box)
    page.locator("#a").check()
    line = page.locator("#live-status")
    height = line.bounding_box()["height"]
    polled.answer(polled.read(2000), value("two") + box)
    polled.answer(polled.read(3000))
    polled.answer(polled.read(4500))
    expect(line).to_have_text("")
    # The next would be 6750 ms on, but the 10 s are over before that.
    polled.answer(polled.read(2500))
    expect(line).to_have_text(WAITING)
    assert line.bounding_box()["height"] == height
    for wait in (10000, 10000):
        polled.answer(polled.read(wait))
    # An action's own words there are left alone.
    page.evaluate(
        "ParishKitSync.say(document.getElementById('live-status'), 'Started.', 'ok')"
    )
    polled.answer(polled.read(10000))
    expect(line).to_have_text("Started.")
    for wait in (10000, 15000, 22500):
        polled.answer(polled.read(wait), status=502, body="Bad Gateway")
    expect(line).to_have_text(FAILING)
    polled.answer(polled.read(30000))
    expect(line).to_have_text(WAITING)
    page.locator("#a").uncheck()
    polled.answer(polled.read(3000))
    expect(page.locator("#value")).to_have_text("two")
    expect(line).to_have_text("")
    said = [WAITING, "Started.", FAILING, WAITING, ""]
    assert page.evaluate("window.pkSaid") == said


def test_what_waits_for_the_person_is_no_news_if_taken_back(polled, page):
    """The server goes back to what the region shows: nothing waits."""
    box = '<input id="a" type="checkbox">'
    polled.open(value("one") + box)
    page.locator("#a").check()
    polled.answer(polled.read(2000), value("two") + box)
    for wait in (3000, 4500, 2500):
        polled.answer(polled.read(wait))
    expect(page.locator("#live-status")).to_have_text(WAITING)
    polled.answer(polled.read(10000), value("one") + box)
    expect(page.locator("#live-status")).to_have_text("")


def test_what_is_no_edit_holds_nothing_back(polled, page):
    """A hidden input a script changed, fields whose type gives them a value
    of its own and lists still on the option the browser picked are no
    edits."""
    markup = (
        '<input type="color"><input type="range"><input type="number" value="abc">'
        '<input id="token" type="hidden" value="x">'
        "<select><option disabled>0<option>1<option>2</select>"
        "<select><option>1<option selected>2</select>"
        "<select size=3><option>1<option>2</select>"
    )
    polled.open(value("one") + markup)
    page.evaluate("document.getElementById('token').value = 'y'")
    polled.answer(polled.read(2000), value("two") + markup)
    assert polled.shown() == ["one", "two"]


@pytest.mark.parametrize(
    "key, after, drawn",
    [
        ('id="b"', 'id="b"', True),
        ('data-focus-key="row-1"', 'data-focus-key="row-1"', True),
        ('id="b"', 'id="c"', False),
        ('id="b"', 'id="b" disabled', False),
        ('id="b"', 'id="b" hidden', False),
        ('id="b"', 'id="b" inert', False),
    ],
)
def test_focus_stays_on_its_control(polled, page, key, after, drawn):
    """UI-R-012: focus on a control the answer has too is there afterwards,
    and nothing scrolled; on one it lacks, or has where it can't take
    focus, the answer waits."""
    button = '<div id="tall"></div><button type="button" {}>B</button>'
    polled.open(value("one") + button.format(key))
    style(page, "#tall { height: 3000px; }")
    page.locator("#live button").focus()
    page.evaluate("window.scrollTo(0, 40)")
    assert page.evaluate("window.scrollY") == 40
    polled.answer(polled.read(2000), value("two") + button.format(after))
    assert polled.shown() == (["one", "two"] if drawn else ["one"])
    expect(page.locator("#live button")).to_be_focused()
    assert page.evaluate("window.scrollY") == 40


@pytest.mark.parametrize(
    "heading, drawn",
    [
        ('<h2 id="top" tabindex="-1">Top</h2>', True),
        ("<h2>Top</h2>", False),
        ('<h2 id="top">Top</h2>', False),
    ],
)
def test_a_region_may_name_what_takes_the_focus(polled, page, heading, drawn):
    """data-poll-focus: once the control that has it is gone, its heading has
    it. An answer without such a heading waits, as in any other region."""
    first = '<h2 id="top" tabindex="-1">Top</h2>'
    polled.open(value("one") + first + '<button type="button" id="b">B</button>')
    page.evaluate(
        "document.getElementById('live').setAttribute('data-poll-focus', 'top')"
    )
    page.locator("#live button").focus()
    polled.answer(polled.read(2000), value("two") + heading)
    assert polled.shown() == (["one", "two"] if drawn else ["one"])
    focused = page.evaluate("document.activeElement.id")
    assert focused == ("top" if drawn else "b")


def test_a_field_is_never_left_for_the_heading(polled, page):
    """What the person types there isn't taken from them."""
    heading = '<h2 id="top" tabindex="-1">Top</h2>'
    polled.open(value("one") + heading + '<input id="b">')
    page.evaluate(
        "document.getElementById('live').setAttribute('data-poll-focus', 'top')"
    )
    page.locator("#b").focus()
    polled.answer(polled.read(2000), value("two") + heading)
    assert polled.shown() == ["one"]


MORE = (
    '<details{}><summary>{}</summary><button id="b" type="button">B</button></details>'
)


@pytest.mark.parametrize("key", [' id="d"', ' data-focus-key="more"'])
def test_what_the_person_opened_stays_open(polled, page, key):
    """A <details> the person opened is open in the next answer, focus
    inside it kept; one the person closed stays closed; one they left alone
    follows the server."""
    more = MORE.format(key, "More")
    untouched = "<details{}><summary>Other</summary><p>Words</p></details>"
    closed = '<details id="c" open><summary>Closed</summary><p>Words</p></details>'
    polled.open(value("one") + more + closed + untouched.format(""))
    page.locator("summary", has_text="More").click()
    page.locator("summary", has_text="Closed").click()
    page.locator("#b").focus()
    for text in ("two", "three"):
        polled.answer(
            polled.read(2000), value(text) + more + closed + untouched.format(" open")
        )
        expect(page.locator("#value")).to_have_text(text)
        expect(page.locator("#b")).to_be_focused()
        opened = "[...document.querySelectorAll('#live details')].map((d) => d.open)"
        assert page.evaluate(opened) == [True, False, True]


@pytest.mark.parametrize("keyed", [True, False])
def test_the_row_that_was_open_stays_open_as_rows_move(polled, page, keyed):
    """Run 13 arrives above run 12, which the person opened: 12 stays open,
    and 13 comes closed. Without keys nothing says which is which, though
    the summaries are alike: the answer waits until 12 is closed."""

    def rows(*runs):
        """A list of runs, each with its details."""
        row = "<li>Run {0}<details{1}><summary>Details</summary>of {0}</details></li>"
        return "".join(
            row.format(run, f' id="run-{run}"' if keyed else "") for run in runs
        )

    polled.open(value("one") + f"<ul>{rows(12, 11)}</ul>")
    page.locator("#live summary").first.click()
    page.evaluate("document.activeElement.blur()")
    opened = (
        "[...document.querySelectorAll('#live details[open]')]"
        ".map((el) => el.lastChild.data)"
    )
    for wait, runs in ((2000, (13, 12, 11)), (2000 if keyed else 3000, (12, 13))):
        polled.answer(polled.read(wait), value(len(runs)) + f"<ul>{rows(*runs)}</ul>")
        assert page.evaluate(opened) == ["of 12"]
    assert polled.shown() == (["one", "3", "2"] if keyed else ["one"])
    if not keyed:
        page.locator("#live summary").first.click()
        page.evaluate("document.activeElement.blur()")
        polled.answer(polled.read(4500))
        assert polled.shown() == ["one", "2"]


@pytest.mark.parametrize(
    "markup, after",
    [
        (MORE.format(' id="d"', "More"), ""),
        (MORE.format("", "More"), None),
        (
            '<button id="t" type="button" data-tip-toggle aria-expanded="false"'
            ' aria-controls="note">?</button><span id="note" hidden>Note</span>',
            None,
        ),
    ],
)
def test_what_cannot_be_kept_open_holds_the_answer_back(polled, page, markup, after):
    """An open <details> that the answer lacks or that has no key, or a
    tip's open note: the answer waits until it is closed."""
    after = markup if after is None else after
    polled.open(value("one") + markup)
    page.add_script_tag(url="/static/parishkit/toggletip.js")
    opener = page.locator("#live summary, #live [data-tip-toggle]")
    opener.click()
    page.evaluate("document.activeElement.blur()")
    polled.answer(polled.read(2000), value("two") + after)
    assert polled.shown() == ["one"]
    opener.click()
    page.evaluate("document.activeElement.blur()")
    polled.answer(polled.read(3000))
    assert polled.shown() == ["one", "two"]


def test_focus_in_something_closed_holds_the_answer_back(polled, page):
    """The answer has the focused control, but inside a closed <details>."""
    button = '<button id="b" type="button">B</button>'
    polled.open(value("one") + button)
    page.locator("#b").focus()
    polled.answer(polled.read(2000), value("two") + MORE.format("", "More"))
    assert polled.shown() == ["one"]
    expect(page.locator("#b")).to_be_focused()


@pytest.mark.parametrize("end", ["keyup", "blur"])
def test_a_key_held_down_is_a_press(polled, page, end):
    """A key pressed on a control holds the answer back too, until it comes
    up or the window loses focus."""
    button = '<button id="b" type="button">B</button>'
    polled.open(value("one") + button)
    page.locator("#b").focus()
    page.keyboard.down("Space")
    polled.answer(polled.read(2000), value("two") + button)
    assert polled.shown() == ["one"]
    if end == "keyup":
        page.keyboard.up("Space")
    else:
        page.evaluate("window.dispatchEvent(new Event('blur'))")
    polled.answer(polled.read(3000))
    assert polled.shown() == ["one", "two"]


def test_a_selection_beside_the_region_holds_nothing_back(polled, page):
    """A triple click on the paragraph before the region selects up to the
    region's edge, and nothing in it."""
    polled.open()
    page.evaluate(
        """() => {
          const p = document.createElement("p");
          p.id = "before";
          p.textContent = "some words";
          document.getElementById("live").before(p);
        }"""
    )
    page.locator("#before").click(click_count=3)
    assert "some words" in page.evaluate("getSelection().toString()")
    polled.answer(polled.read(2000), value("two"))
    assert polled.shown() == ["one", "two"]


def test_a_press_under_way_is_not_lost(polled, page):
    """An answer that comes between a button's press and its release waits,
    so the click still happens."""
    button = '<button id="b" type="button">B</button>'
    polled.open(value("one") + button)
    page.evaluate(
        "document.addEventListener('click', (e) => { window.pkClicked = e.target.id; })"
    )
    page.locator("#b").hover()
    page.mouse.down()
    polled.answer(polled.read(2000), value("two") + button)
    assert polled.shown() == ["one"]
    page.mouse.up()
    assert page.evaluate("window.pkClicked") == "b"
    polled.answer(polled.read(3000))
    assert polled.shown() == ["one", "two"]


def test_a_refused_saves_errors_stay(polled, page):
    """The summary a refusal drew in the region stays through the reads,
    which don't know of it, until the next action's answer."""
    polled.open()
    press(page, "#refused", "Not saved.")
    page.locator("#refused").focus()
    polled.answer(polled.read(), value("two"))
    expect(page.locator("#live .error-summary")).to_be_visible()
    polled.state["next"] = value("saved")
    press(page, "#act")
    expect(page.locator("#live .error-summary")).to_have_count(0)
    polled.one_chain(0)


LINE = (
    '<p class="status-line" id="row-status" data-line-parts>'
    '<span class="status-words"><span id="row-status-outcome"'
    ' data-line-part="outcome" role="status">{}</span>'
    '<span id="row-status-reason" data-line-part="reason">{}</span></span></p>'
)
ROW = '<button id="row" type="button" data-reason-line="row-status"{}>Run now</button>'


def test_an_outcome_said_in_the_region_stays(polled, page):
    """An action's outcome on a line in the region is still there after an
    answer that doesn't know of it, before the reason its control now has;
    the server's own words on the line are replaced."""
    polled.open(value("one") + ROW.format("") + LINE.format("", ""))
    line = page.locator("#row-status")
    page.evaluate(
        "ParishKitSync.say(document.getElementById('row-status'), 'Started.', 'ok')"
    )
    polled.answer(
        polled.read(2000), value("two") + ROW.format("") + LINE.format("", "")
    )
    expect(line).to_have_text("Started.")
    expect(line).to_have_class(re.compile("status-ok"))
    locked = ROW.format(' aria-disabled="true" data-unavailable="prerequisite"')
    polled.answer(
        polled.read(2000), value("three") + locked + LINE.format("", "It runs now.")
    )
    expect(line).to_have_text("Started. It runs now.")
    expect(line).to_have_class(re.compile("status-ok"))
    expect(page.locator("#row")).to_have_accessible_description("It runs now.")
    polled.answer(polled.read(2000), ROW.format("") + LINE.format("Finished.", ""))
    expect(line).to_have_text("Finished.")
    # The helper draws the line again, for a reason of its control's.
    page.evaluate(
        """() => {
          const row = document.getElementById("row");
          ParishKitSync.addReason(row, "wait");
          ParishKitSync.removeReason(row, "wait");
        }"""
    )
    expect(line).to_have_text("Finished.")
    polled.answer(polled.read(2000), ROW.format("") + LINE.format("", ""))
    expect(line).to_have_text("")


MARK = "document.getElementById('value').dataset.mark"


@pytest.mark.parametrize("extra", ["", "<pre>\n\nlog</pre>"])
def test_the_same_answer_again_is_no_news(polled, page, extra):
    """After an outcome was kept in the region, and with a text that starts
    with a blank line, identical answers still draw nothing, and slow
    down."""
    body = ROW.format("") + LINE.format("", "") + extra
    polled.open(value("one") + body)
    page.evaluate(MARK + " = 'kept'")
    polled.answer(polled.read(2000))
    assert page.evaluate(MARK) == "kept"
    page.evaluate(
        "ParishKitSync.say(document.getElementById('row-status'), 'Started.', 'ok')"
    )
    polled.answer(polled.read(3000), value("two") + body)
    expect(page.locator("#row-status")).to_have_text("Started.")
    page.evaluate(MARK + " = 'kept'")
    for wait in (2000, 3000, 4500):
        polled.answer(polled.read(wait))
        assert page.evaluate(MARK) == "kept"


def test_times_of_all_shapes_share_their_formatters(polled, page):
    """UI-R-018: each time of an answer has its own shape (the seconds, the
    year), and the many rows of a region make one formatter per shape, not
    one per time: making one is slow."""
    shape = '<time data-local-time="{}" datetime="{}-06-15T17:30:05Z"></time>'
    kinds = [("compact", 2026), ("compact", 2025), ("full", 2026), ("seconds", 2026)]
    times = "".join(shape.format(*kind) for kind in kinds * 5)
    polled.open()
    page.evaluate(
        """() => {
          const Real = Intl.DateTimeFormat;
          window.pkFormat = (at, more) => new Real(undefined, {
            month: "short", day: "numeric", hour: "numeric", minute: "2-digit", ...more,
          }).format(new Date(at));
          window.pkMade = 0;
          Intl.DateTimeFormat = function (...options) {
            window.pkMade += 1;
            return new Real(...options);
          };
        }"""
    )
    polled.answer(polled.read(2000), times)
    expected = page.evaluate(
        """() => [
          pkFormat("2026-06-15T17:30:05Z", {}),
          pkFormat("2025-06-15T17:30:05Z", { year: "numeric" }),
          pkFormat("2026-06-15T17:30:05Z", { year: "numeric" }),
          pkFormat("2026-06-15T17:30:05Z", { second: "2-digit" }),
        ]"""
    )
    assert len(set(expected)) == 4
    shown = "[...document.querySelectorAll('#live time')].map((el) => el.textContent)"
    assert page.evaluate(shown) == expected * 5
    assert page.evaluate("window.pkMade") == 3


def test_a_region_that_may_not_shrink_keeps_its_height(polled, page):
    """A shorter answer moves nothing below a data-inplace-hold region."""
    polled.open(value("one") + '<div class="tall"></div>')
    style(page, ".tall { height: 300px; }")
    page.evaluate(
        "document.getElementById('live').setAttribute('data-inplace-hold', '')"
    )
    height = page.locator("#live").bounding_box()["height"]
    polled.answer(polled.read(2000), value("two"))
    assert polled.shown() == ["one", "two"]
    assert page.locator("#live").bounding_box()["height"] == height


def test_page_scripts_hear_of_each_redraw(polled, page):
    """One event for each answer drawn, when the region is ready; none for
    an answer that changed nothing."""
    polled.open()
    page.evaluate(
        """() => {
          window.pkDrawn = [];
          document.addEventListener("parishkit:drawn", (event) => {
            const shown = document.getElementById("value").textContent;
            window.pkDrawn.push([event.target.id, shown]);
          });
        }"""
    )
    polled.answer(polled.read(2000))
    polled.answer(polled.read(3000), value("two"))
    assert page.evaluate("window.pkDrawn") == [["live", "two"]]


@pytest.mark.parametrize("action", [True, False])
def test_a_box_outside_the_region_still_gates_its_control(polled, page, action):
    """UI-R-013: the server renders a gated control unavailable; its box,
    outside the region and ticked, makes the new one available."""
    gated = (
        '<button id="b" type="button" aria-disabled="true"'
        ' data-unavailable="prerequisite" data-reason-prerequisite="Tick first."'
        ' data-reason-line="row-status">Go</button>' + LINE.format("", "Tick first.")
    )
    polled.open(value("one") + gated)
    page.evaluate(
        """() => {
          const box = document.createElement("input");
          box.type = "checkbox";
          box.id = "gate";
          box.setAttribute("data-gates", "b");
          document.getElementById("outer").after(box);
        }"""
    )
    page.locator("#gate").check()
    expect(page.locator("#b")).not_to_have_attribute("aria-disabled", "true")
    if action:
        polled.state["next"] = value("two") + gated
        press(page, "#act")
    else:
        polled.answer(polled.read(2000), value("two") + gated)
    assert polled.shown() == ["one", "two"]
    expect(page.locator("#b")).not_to_have_attribute("aria-disabled", "true")
    page.locator("#gate").uncheck()
    expect(page.locator("#b")).to_have_attribute("aria-disabled", "true")


@pytest.mark.parametrize("key", ['id="frame"', 'data-focus-key="frame"', ""])
def test_a_box_with_a_key_stays_scrolled(polled, page, key):
    """A wide table's frame stays where the person scrolled it, though
    another comes before it; neither is scrolled when it has no key."""
    box = '<div class="table-frame" {}><p class="wide">words</p></div>'
    polled.open(value("one") + box.format(key))
    style(page, ".table-frame { width: 100px; overflow: auto } .wide { width: 900px }")
    page.evaluate("document.querySelector('.table-frame').scrollLeft = 120")
    polled.answer(polled.read(2000), value("two") + box.format("") + box.format(key))
    assert polled.shown() == ["one", "two"]
    left = "[...document.querySelectorAll('.table-frame')].map((el) => el.scrollLeft)"
    assert page.evaluate(left) == [0, 120 if key else 0]


def test_an_answer_takes_no_focus_and_opens_nothing(polled, page):
    """What an action's answer may do, a read's may not: focus stays where
    the person is, outside the region, and no dialog opens."""
    polled.open()
    page.locator("#ping").focus()
    polled.answer(
        polled.read(2000),
        value("two") + '<p data-inplace-focus tabindex="-1">Look</p>'
        "<dialog data-dialog-show><p>Hello</p></dialog>",
    )
    assert polled.shown() == ["one", "two"]
    expect(page.locator("#ping")).to_be_focused()
    expect(page.locator("dialog")).not_to_be_visible()
