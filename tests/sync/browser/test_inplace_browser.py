"""The in-place helper in a browser, against the real middleware.

Sync UI spec, "The in-place helper"; UI-R-010, UI-R-012, UI-S-003.
"""

import re
import time

import pytest
from django.contrib.sessions.models import Session
from playwright.sync_api import expect

from .conftest import ENGINES, visit

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

PAGESHOW = (
    "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
)
MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"


def record(page, method, part):
    """Collect every ``method`` request whose address contains ``part``."""
    seen = []
    page.on(
        "request",
        lambda request: (
            seen.append(request)
            if request.method == method and part in request.url
            else None
        ),
    )
    return seen


def test_save_swaps_the_region_in_place(page, app):
    """UI-R-010: one request, the region replaced, the status line filled,
    focus back on the button, no navigation."""
    visit(page, app.url("/fixture/"))
    page.evaluate(MARK)
    posts = record(page, "POST", "/fixture/")
    page.locator("#note").fill("hello")
    page.locator("#save").click()
    expect(page.locator("#saved-count")).to_have_text("Saved 1 notes")
    expect(page.locator("#save-status")).to_have_text("Saved.")
    expect(page.locator("#save")).to_be_focused()
    assert page.evaluate(MARKED) == "kept"
    assert page.url == app.url("/fixture/")
    assert len(posts) == 1
    assert posts[0].headers.get("x-parishkit-region") == "saved"
    assert "x-parishkit-read" not in posts[0].headers
    assert page.locator("#save").get_attribute("aria-busy") is None


def test_an_ended_session_is_reported_in_place(page, app, fixture_urls):
    """UI-S-003: a 401 signed_out (here on the page's re-check) pins the
    warning; edits stay; a Save says it was not saved and stays available."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("kept text")
    # The server side ends the session: the next passive read gets 401.
    Session.objects.all().delete()
    page.evaluate(PAGESHOW)
    notice = page.locator(".session-notice")
    expect(notice).to_be_visible(timeout=10000)
    expect(notice).to_contain_text("Your session ended. Sign in again to continue.")
    expect(notice).to_contain_text("This page stopped updating at")
    link = notice.get_by_role("link", name="Sign in again (opens a new tab)")
    expect(link).to_have_attribute("href", "/sign-in/")
    expect(link).to_have_attribute("target", "_blank")
    # Pinned to the bottom of the window, over the content.
    assert (
        page.evaluate(
            "getComputedStyle(document.querySelector('.session-notice')).position"
        )
        == "sticky"
    )
    assert page.evaluate(
        "document.querySelector('.session-notice').getBoundingClientRect().bottom"
        " <= window.innerHeight"
    )
    expect(page.locator("#note")).to_have_value("kept text")
    # A Save meanwhile sends nothing (no token can be had), is told, and
    # stays available.
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Not saved: sign in again first.")
    assert page.locator("#save").get_attribute("aria-disabled") is None
    expect(page.locator("#note")).to_have_value("kept text")
    assert page.url == app.url("/fixture/")


def test_a_409_with_the_region_shows_the_out_of_date_summary(page, app):
    """UI-R-004: the refused form re-renders with the error summary, which
    takes focus; the edits stay."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("conflict")
    page.locator("#save").click()
    summary = page.locator("#saved .error-summary")
    expect(summary).to_be_visible()
    expect(summary).to_contain_text("This page is out of date")
    expect(summary).to_be_focused()
    expect(page.locator("#note")).to_have_value("conflict")


def test_a_409_in_json_goes_to_the_status_line(page, app):
    """A JSON refusal is shown beside the control, in the server's words."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("refuse")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Someone else saved.")
    expect(page.locator("#save")).to_be_focused()


def test_a_maintenance_refusal_goes_to_the_status_line(page, app, settings, tmp_path):
    """The barrier's in-place answer: the spec's words, with the reason."""
    visit(page, app.url("/fixture/"))
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    page.locator("#note").fill("later")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text(
        "Changes are paused while Sync is being updated or repaired "
        "(Updating to 1.4.0)."
    )
    expect(page.locator("#saved-count")).to_have_text("Saved 0 notes")


def test_a_csrf_failure_in_place_says_the_page_is_out_of_date(page, app):
    """A save without its token is refused with the out-of-date words."""
    visit(page, app.url("/fixture/"))
    # The fixture form's own token: the sidebar foot's forms carry theirs.
    page.evaluate(
        "document.querySelector('#save').form"
        ".querySelector('[name=csrfmiddlewaretoken]').remove()"
    )
    page.locator("#note").fill("x")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_contain_text(
        "page changed after you opened it"
    )
    expect(page.locator("#saved-count")).to_have_text("Saved 0 notes")


def test_controls_are_unavailable_during_maintenance(page, app, settings, tmp_path):
    """UI-R-013: while an update installs every change control is unavailable
    with the reason beside it (its description); a click or Enter sends
    nothing."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    visit(page, app.url("/fixture/"))
    posts = record(page, "POST", "/fixture/")
    reason = (
        "Changes are paused while Sync is being updated or repaired "
        "(Updating to 1.4.0)."
    )
    for button, line in (("#save", "#save-status"), ("#ping", "#ping-status")):
        expect(page.locator(button)).to_have_attribute("aria-disabled", "true")
        expect(page.locator(line)).to_have_text(reason)
        assert line[1:] in page.locator(button).get_attribute("aria-describedby")
    page.locator("#note").fill("later")
    # Playwright waits for an enabled element; aria-disabled needs force.
    page.locator("#save").click(force=True)
    page.locator("#note").press("Enter")
    page.locator("#ping").click(force=True)
    page.wait_for_timeout(500)
    assert posts == []
    expect(page.locator("#saved-count")).to_have_text("Saved 0 notes")


def test_a_get_form_keeps_its_query_despite_a_fragment(page, app):
    """A GET in-place form whose action ends in #fragment still sends its
    fields as the query."""
    visit(page, app.url("/fixture/"))
    gets = record(page, "GET", "/fixture/?q=")
    page.locator("#q").fill("abc")
    page.locator("#search").click()
    expect(page.locator("#query")).to_have_text("Query: abc")
    assert [r.url for r in gets] == [app.url("/fixture/?q=abc")]
    assert page.url == app.url("/fixture/")


def test_an_unavailable_submitter_sends_nothing(page, app):
    """UI-R-013: an aria-disabled Save is refused on click and on Enter, and
    stays unavailable."""
    visit(page, app.url("/fixture/"))
    posts = record(page, "POST", "/fixture/")
    page.evaluate(
        "document.getElementById('save').setAttribute('aria-disabled', 'true')"
    )
    page.locator("#note").fill("x")
    page.locator("#save").click(force=True)  # aria-disabled: Playwright needs force
    page.locator("#note").press("Enter")
    page.wait_for_timeout(500)
    assert posts == []
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#saved-count")).to_have_text("Saved 0 notes")


def test_a_regionless_action_answers_in_place(page, app, fixture_urls):
    """A data-inplace form without a region: a 204 fills the status line,
    and after the session ends it gets the JSON refusal, never a redirect."""
    visit(page, app.url("/fixture/"))
    page.locator("#ping").click()
    expect(page.locator("#ping-status")).to_have_text("Pinged.")
    expect(page.locator("#ping")).to_be_focused()
    assert fixture_urls.STATE["pings"] == 1
    Session.objects.all().delete()
    page.locator("#ping").click()
    expect(page.locator("#ping-status")).to_contain_text(
        "Not saved: your session ended."
    )
    assert page.url == app.url("/fixture/")
    assert fixture_urls.STATE["pings"] == 1


BLURS = """() => {
  window.pkBlurs = 0;
  document.getElementById("save").addEventListener("blur", () => {
    window.pkBlurs += 1;
  });
}"""


@pytest.mark.parametrize("outcome", ["refused", "saved"])
def test_after_a_clicked_save_the_keyboard_carries_on_from_it(
    page, app, fixture_urls, outcome
):
    """UI-R-010: after a save clicked with the mouse, focus is back on Save
    and Shift+Tab reaches the field before it, whether the save was refused
    (its status line) or saved (the region swapped; Save is outside it). In
    WebKit focus() on the already-active button did nothing and left
    Shift+Tab stuck on Save."""
    visit(page, app.url("/fixture/"))
    if outcome == "refused":
        page.route(
            "**/fixture/",
            lambda route: (
                route.fulfill(status=500, body="Server Error")
                if route.request.method == "POST"
                else route.continue_()
            ),
        )
    page.locator("#note").fill("kept")
    page.locator("#save").click()
    if outcome == "refused":
        expect(page.locator("#save-status")).to_contain_text("couldn't finish")
    else:
        expect(page.locator("#save-status")).to_have_text("Saved.")
        assert fixture_urls.STATE["notes"] == ["kept"]
    expect(page.locator("#save")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#note")).to_be_focused()


@pytest.mark.parametrize("how", ["enter", "assistive click"])
def test_a_save_pressed_without_a_pointer_keeps_its_focus(page, app, fixture_urls, how):
    """Pressed with Enter, or clicked by assistive technology (a click with
    no pointer press, detail 0), Save is never blurred to put focus back:
    focus is already there, and a blur and focus would make a screen reader
    read the button and its status line, the outcome, a second time. The
    assistive click follows a mouse click on the same Save, which must not
    linger."""
    visit(page, app.url("/fixture/"))
    page.evaluate(BLURS)
    if how == "assistive click":
        page.locator("#note").fill("clicked")
        page.locator("#save").click()
        expect(page.locator("#save-status")).to_have_text("Saved.")
        expect(page.locator("#save")).to_be_focused()
    page.locator("#note").fill("typed")
    page.locator("#save").focus()
    # Empty the line, so "Saved." below is this save's outcome: through
    # sync.js, its one writer (a write of its own would take the line's
    # two parts away, and the outcome would have nowhere to go).
    page.evaluate(
        "window.pkBlurs = 0;"
        " window.ParishKitSync.say(document.getElementById('save-status'), '')"
    )
    if how == "enter":
        page.keyboard.press("Enter")
    else:
        page.evaluate("document.getElementById('save').click()")
    expect(page.locator("#save-status")).to_have_text("Saved.")
    expect(page.locator("#save")).to_be_focused()
    assert fixture_urls.STATE["notes"][-1] == "typed"
    assert page.evaluate("window.pkBlurs") == 0


def rotate_csrf_cookie(context, app):
    """Give the browser a new CSRF secret, as signing in again does, so the
    token already in the page's forms is stale.

    The server rotates it and sends the usual ``Set-Cookie`` to a second
    page in the same context (the other tab). ``context.add_cookies`` would
    be simpler, but Firefox keeps the server's HttpOnly cookie, and the
    token never goes stale there. The secret the browser sends is checked
    before and after, so a rotation that didn't happen fails here.
    """
    other = context.new_page()
    try:
        before = cookie_sent(other, app)
        visit(other, app.url("/fixture/rotate-csrf/"))
        after = cookie_sent(other, app)
    finally:
        other.close()
    assert before and after and after != before, "the CSRF secret didn't rotate"


def cookie_sent(page, app):
    """The CSRF secret ``page``'s browser sends, as the server received it."""
    visit(page, app.url("/fixture/csrf-cookie/"))
    return page.locator("body").inner_text().strip()


def test_edits_are_saved_after_signing_in_again(page, context, app, fixture_urls):
    """The ended-session promise: sign in again in another tab (a new session
    and a rotated CSRF secret), select Save, and the edits are saved."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("kept text")
    Session.objects.all().delete()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)
    # Signing in again elsewhere: a new session cookie and a new CSRF secret.
    app.sign_in(context)
    rotate_csrf_cookie(context, app)
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Saved.")
    expect(page.locator("#saved-count")).to_have_text("Saved 1 notes")
    assert fixture_urls.STATE["notes"] == ["kept text"]


def test_a_stale_token_is_refreshed_and_the_save_retried_once(
    page, context, app, fixture_urls
):
    """A page that never learned the session changed gets the CSRF refusal,
    refreshes its token and sends once more."""
    visit(page, app.url("/fixture/"))
    rotate_csrf_cookie(context, app)
    posts = record(page, "POST", "/fixture/")
    page.locator("#note").fill("retried")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Saved.")
    assert fixture_urls.STATE["notes"] == ["retried"]
    assert len(posts) == 2


def test_reads_stay_available_during_maintenance(page, app, settings, tmp_path):
    """UI-R-013: only changes are paused; the GET Search form still works."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    visit(page, app.url("/fixture/"))
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    assert page.locator("#search").get_attribute("aria-disabled") is None
    page.locator("#q").fill("still")
    page.locator("#search").click()
    expect(page.locator("#query")).to_have_text("Query: still")


def test_a_plain_post_form_sends_nothing_during_maintenance(
    page, app, settings, tmp_path, fixture_urls
):
    """An ordinary (not in-place) POST form is unavailable too, and a click
    on its button leaves the page where it is."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    visit(page, app.url("/fixture/"))
    posts = record(page, "POST", "/fixture/plain/")
    expect(page.locator("#plain")).to_have_attribute("aria-disabled", "true")
    page.locator("#plain").click(force=True)
    page.wait_for_timeout(500)
    assert posts == [] and page.url == app.url("/fixture/")
    assert fixture_urls.STATE["pings"] == 0


def test_availability_is_rechecked_when_the_page_is_shown_again(
    page, app, settings, tmp_path
):
    """UI-R-013: pageshow from the back/forward cache asks the server and
    marks or unmarks the controls with the reason."""
    visit(page, app.url("/fixture/"))
    assert page.locator("#save").get_attribute("aria-disabled") is None
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    pageshow = (
        "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
    )
    page.evaluate(pageshow)
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#save-status")).to_contain_text("Changes are paused")
    assert page.locator("#search").get_attribute("aria-disabled") is None
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(pageshow)
    expect(page.locator("#save")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#save-status")).to_have_text("")


def wait_for_ping_started(fixture_urls, seconds=5):
    """Wait until the slow save's request has reached the server, so a
    barrier raised next cannot refuse it (the server sleeps after the check)."""
    deadline = time.monotonic() + seconds
    while fixture_urls.STATE["pings_started"] == 0 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert fixture_urls.STATE["pings_started"] == 1


def flag(settings, tmp_path):
    """Raise the maintenance barrier."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")


def notice_the_update(page):
    """While a save is out, let the page learn that an update started: the
    note's Save, sent meanwhile, is refused for it, and the page then reads
    the barrier. (Not a pageshow: a page back from the back/forward cache
    ends the requests it had out.)"""
    page.locator("#note").fill("meanwhile")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_contain_text("Changes are paused")


def test_a_stale_read_of_the_barrier_never_undoes_a_newer_one(
    page, app, settings, tmp_path
):
    """Reads of the update barrier can cross: one sent while it was up
    answers after a newer one that found it lifted. Only the newest read
    decides, so the page stays unlocked (UI-R-013)."""
    flag(settings, tmp_path)
    visit(page, app.url("/fixture/"))
    save = page.locator("#save")
    expect(save).to_have_attribute("aria-disabled", "true")
    held = []

    def hold_first(route):
        """Answer the first read now (barrier up) but deliver it later."""
        if held:
            route.continue_()
        else:
            held.append((route, route.fetch()))

    page.route("**/session/state", hold_first)
    shown = (
        "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
    )
    page.evaluate(shown)
    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert held, "the first read never went out"
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(shown)
    expect(save).not_to_have_attribute("aria-disabled", "true")
    route, stale = held[0]
    route.fulfill(response=stale)
    page.wait_for_timeout(500)
    expect(save).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#save-status")).to_have_text("")


def test_a_prior_unavailable_state_survives_the_maintenance_lock(
    page, app, settings, tmp_path
):
    """UI-R-013: a control unavailable for its own reason shows the update's
    reason while it installs, then gets exactly its own state and reason back."""
    visit(page, app.url("/fixture/"))
    locked = page.locator("#locked")
    expect(page.locator("#locked-status")).to_have_text("Add a note first.")
    flag(settings, tmp_path)
    page.evaluate(PAGESHOW)
    expect(page.locator("#locked-status")).to_contain_text("Changes are paused")
    expect(locked).to_have_attribute("data-unavailable", re.compile(r"\bmaintenance\b"))
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(PAGESHOW)
    expect(page.locator("#locked-status")).to_have_text("Add a note first.")
    expect(locked).to_have_attribute("aria-disabled", "true")
    expect(locked).to_have_attribute("data-unavailable", "prerequisite")
    assert locked.get_attribute("data-shown-reason") == "prerequisite"
    # And a control that was available is simply available again.
    expect(page.locator("#save")).not_to_have_attribute("aria-disabled", "true")
    assert page.locator("#save").get_attribute("data-unavailable") is None


def test_the_page_resumes_after_signing_in_again(page, context, app, fixture_urls):
    """After the session ends and the person signs in again, a save (whose
    token refresh proved the session) clears the warning."""
    visit(page, app.url("/fixture/"))
    Session.objects.all().delete()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)
    app.sign_in(context)
    rotate_csrf_cookie(context, app)
    page.locator("#note").fill("again")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Saved.")
    expect(page.locator(".session-notice")).to_have_count(0)
    assert fixture_urls.STATE["notes"] == ["again"]


def test_external_submitters_are_judged_by_their_own_form(
    page, app, settings, tmp_path, fixture_urls
):
    """A button associated by form="…": the POST form's is locked with the
    reason, the GET form's stays available and still works."""
    flag(settings, tmp_path)
    visit(page, app.url("/fixture/"))
    expect(page.locator("#external")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#external-status")).to_contain_text("Changes are paused")
    assert page.locator("#external-search").get_attribute("aria-disabled") is None
    page.locator("#q").fill("ext")
    page.locator("#external-search").click()
    expect(page.locator("#query")).to_have_text("Query: ext")
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(PAGESHOW)
    expect(page.locator("#external")).not_to_have_attribute("aria-disabled", "true")
    page.locator("#external").click()
    expect(page.locator("#external-status")).to_have_text("Pinged.")
    assert fixture_urls.STATE["pings"] == 1


def test_a_recheck_that_finds_the_session_ended_says_so(page, app):
    """UI-S-003: the pageshow re-check's 401 signed_out ends the page's reads
    and shows the warning, like any other read."""
    visit(page, app.url("/fixture/"))
    Session.objects.all().delete()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)


def test_swapped_in_controls_arrive_locked_during_maintenance(
    page, app, settings, tmp_path, fixture_urls
):
    """An action swap that brings a new POST button while an update installs
    delivers it unavailable, with the reason beside it (here the POST form's
    GET submitter re-renders the saved region)."""
    flag(settings, tmp_path)
    visit(page, app.url("/fixture/"))
    expect(page.locator("#tick-ping")).to_have_attribute("aria-disabled", "true")
    fixture_urls.STATE["late"] = True
    page.locator("#ping-look").click()
    late = page.locator("#late-ping")
    expect(late).to_be_visible(timeout=10000)
    expect(late).to_have_attribute("aria-disabled", "true")
    expect(late).to_have_attribute("data-unavailable", "maintenance")
    described = late.get_attribute("aria-describedby")
    expect(page.locator("#" + described)).to_contain_text("Changes are paused")


def test_a_prerequisite_form_stays_refused_through_maintenance(
    page, app, settings, tmp_path, fixture_urls
):
    """Reasons are independent: a data-inplace form unavailable for its own
    prerequisite is refused before, during and after an update, and shows
    the update's words only while it installs."""
    visit(page, app.url("/fixture/"))
    posts = record(page, "POST", "/fixture/ping/")
    submit = "document.getElementById('prereq-form').requestSubmit()"
    page.locator("#prereq").click(force=True)
    page.evaluate(submit)
    flag(settings, tmp_path)
    page.evaluate(PAGESHOW)
    expect(page.locator("#prereq-status")).to_contain_text("Changes are paused")
    expect(page.locator("#prereq")).to_have_attribute(
        "data-unavailable", re.compile(r"^prerequisite maintenance$")
    )
    page.locator("#prereq").click(force=True)
    page.evaluate(submit)
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(PAGESHOW)
    expect(page.locator("#prereq-status")).to_have_text("Add a note first.")
    expect(page.locator("#prereq")).to_have_attribute(
        "data-unavailable", "prerequisite"
    )
    expect(page.locator("#prereq-form")).to_have_attribute(
        "data-unavailable", "prerequisite"
    )
    page.locator("#prereq").click(force=True)
    page.evaluate(submit)
    page.wait_for_timeout(500)
    assert posts == [] and fixture_urls.STATE["pings"] == 0


def test_maintenance_during_a_save_leaves_the_true_prior_state(
    page, app, settings, tmp_path, fixture_urls
):
    """busy and maintenance are separate reasons: an update that starts
    mid-save keeps the button unavailable with its words once the save
    settles, and lifting it returns the button to available, not Saving…"""
    visit(page, app.url("/fixture/"))
    page.locator("#tick-ping").click()  # a 2 s save
    expect(page.locator("#tick-ping-status")).to_contain_text("Saving")
    wait_for_ping_started(fixture_urls)  # past the barrier before it rises
    flag(settings, tmp_path)
    notice_the_update(page)
    expect(page.locator("#tick-ping")).to_have_attribute(
        "data-unavailable", re.compile(r"^busy maintenance$")
    )
    expect(page.locator("#tick-ping-status")).to_contain_text("Saving")  # busy wins
    expect(page.locator("#tick-ping")).to_have_attribute(
        "data-unavailable", "maintenance", timeout=10000
    )
    expect(page.locator("#tick-ping-status")).to_contain_text("Changes are paused")
    assert fixture_urls.STATE["pings"] == 1
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(PAGESHOW)
    expect(page.locator("#tick-ping")).not_to_have_attribute("aria-disabled", "true")
    assert page.locator("#tick-ping").get_attribute("data-unavailable") is None
    assert page.locator("#tick-ping").get_attribute("aria-busy") is None
    expect(page.locator("#tick-ping-status")).to_have_text("")


def test_a_save_while_still_signed_out_sends_nothing(page, context, app, fixture_urls):
    """With the session ended and no new sign-in, Save fetches no token,
    sends no POST, keeps the edits and the warning, and the reads stay
    stopped."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("kept")
    Session.objects.all().delete()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)
    rotate_csrf_cookie(context, app)
    posts = record(page, "POST", "/fixture/")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Not saved: sign in again first.")
    assert posts == []
    expect(page.locator(".session-notice")).to_have_count(1)
    expect(page.locator("#note")).to_have_value("kept")
    assert fixture_urls.STATE["notes"] == []


def test_a_recheck_after_signing_in_again_resumes_the_page(
    page, context, app, fixture_urls
):
    """A persisted pageshow while ended still asks the server; a 200 proves
    the session is back and the warning goes."""
    visit(page, app.url("/fixture/"))
    Session.objects.all().delete()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)
    page.evaluate(PAGESHOW)  # still signed out: nothing changes
    page.wait_for_timeout(500)
    expect(page.locator(".session-notice")).to_have_count(1)
    app.sign_in(context)
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_have_count(0, timeout=10000)


def test_status_words_with_any_characters_reach_the_line(page, app):
    """The percent-encoded status header is decoded: "Saved… it’s done."."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("fancy")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text("Saved… it’s done.")


def test_a_page_left_open_notices_the_update_ending(page, app, settings, tmp_path):
    """UI-R-013: while the page shows the barrier it re-reads the state on
    its own; when the update ends the controls unlock and the banner goes."""
    flag(settings, tmp_path)
    visit(page, app.url("/fixture/"))
    expect(page.locator(".maintenance-notice")).to_be_visible()
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    settings.SYNC_MAINTENANCE_FILE.unlink()
    # The watch's first read comes after about 10 s.
    expect(page.locator(".maintenance-notice")).to_have_count(0, timeout=20000)
    expect(page.locator("#save")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#save-status")).to_have_text("")


def test_a_refused_save_brings_the_banner_and_the_lock(
    page, app, settings, tmp_path, fixture_urls
):
    """The opposite direction: an update that started while the page was
    open is noticed on the next action's 503; the banner appears, the
    controls lock, and the watch then notices the update ending."""
    visit(page, app.url("/fixture/"))
    assert page.locator(".maintenance-notice").count() == 0
    flag(settings, tmp_path)
    page.locator("#note").fill("later")
    page.locator("#save").click()
    banner = page.locator(".maintenance-notice")
    expect(banner).to_be_visible()
    expect(banner).to_have_attribute("role", "status")
    expect(banner.locator(".notice-title")).to_have_text(
        "Sync is being updated or repaired. Changes are paused until that is finished."
    )
    expect(banner.locator(".notice-body p").nth(1)).to_have_text("Updating to 1.4.0")
    expect(banner.locator(".spinner")).to_be_visible()
    # The banner is the first thing in the page column, as the server renders it.
    assert page.evaluate(
        "document.querySelector('.page').firstElementChild.className"
    ) == ("notice notice-info maintenance-notice")
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#save-status")).to_contain_text("Changes are paused")
    assert fixture_urls.STATE["notes"] == []
    settings.SYNC_MAINTENANCE_FILE.unlink()
    expect(banner).to_have_count(0, timeout=20000)
    expect(page.locator("#save")).not_to_have_attribute("aria-disabled", "true")


def test_a_get_submitter_of_a_post_form_stays_available(
    page, app, settings, tmp_path, fixture_urls
):
    """Maintenance is judged by the submission's effective method: the POST
    form's GET submitter (formmethod) is not locked and still works, while
    its POST submitter is."""
    flag(settings, tmp_path)
    visit(page, app.url("/fixture/"))
    expect(page.locator("#ping")).to_have_attribute("aria-disabled", "true")
    assert page.locator("#ping-look").get_attribute("aria-disabled") is None
    gets = record(page, "GET", "/fixture/?")
    page.locator("#ping-look").click()
    expect(page.locator("#ping-look")).to_be_focused()
    assert len(gets) == 1 and gets[0].headers.get("x-parishkit-region") == "saved"
    assert fixture_urls.STATE["pings"] == 0


def test_a_refresh_that_finds_the_session_ended_reports_that(
    page, context, app, fixture_urls
):
    """A page that never learned the session changed sends its save, gets
    the CSRF refusal, and its token refresh finds the session gone: the
    outcome is the signed-out one, not the stale "out of date"."""
    visit(page, app.url("/fixture/"))
    page.locator("#note").fill("gone")
    rotate_csrf_cookie(context, app)
    Session.objects.all().delete()
    posts = record(page, "POST", "/fixture/")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_have_text(
        "Not saved: your session ended. Sign in again in the new tab, then select Save."
    )
    expect(page.locator(".session-notice")).to_be_visible()
    assert len(posts) == 1
    expect(page.locator("#note")).to_have_value("gone")
    assert fixture_urls.STATE["notes"] == []


def test_a_save_that_succeeds_during_maintenance_is_still_reported(
    page, app, settings, tmp_path, fixture_urls
):
    """An update starting mid-save never hides the outcome: the line says
    "Pinged." and the maintenance reason, and stays the control's
    description while it is unavailable."""
    visit(page, app.url("/fixture/"))
    page.locator("#tick-ping").click()  # a 2 s save
    wait_for_ping_started(fixture_urls)  # past the barrier before it rises
    flag(settings, tmp_path)
    notice_the_update(page)
    line = page.locator("#tick-ping-status")
    expect(line).to_contain_text("Pinged.", timeout=10000)
    expect(line).to_contain_text("Changes are paused while Sync is being updated")
    expect(page.locator("#tick-ping")).to_have_attribute("aria-disabled", "true")
    assert "tick-ping-status" in page.locator("#tick-ping").get_attribute(
        "aria-describedby"
    )
    assert fixture_urls.STATE["pings"] == 1


def test_a_signed_out_page_never_claims_a_session_ended(browser_engine, app):
    """The sign-in page carries no session addresses, so a persisted pageshow
    asks nothing and shows no warning."""
    context = browser_engine.new_context(reduced_motion="reduce")
    try:
        page = context.new_page()
        visit(page, app.url("/sign-in/"))
        assert page.evaluate("document.body.hasAttribute('data-state-url')") is False
        assert page.evaluate("document.body.hasAttribute('data-csrf-url')") is False
        page.evaluate(PAGESHOW)
        page.wait_for_timeout(1000)
        assert page.locator(".session-notice").count() == 0
    finally:
        context.close()


VISIBLE = "document.dispatchEvent(new Event('visibilitychange'))"


def test_the_watch_survives_failed_state_reads(page, app, settings, tmp_path):
    """A proxy 502 while the portal restarts (or any read that settles
    nothing) never stops the watch: it keeps asking, with its backoff, and
    unlocks the page when the update ends.

    Only the watch's own timer reads here (a controlled clock, no
    visibility re-check), so if a failed read did not re-arm the watch the
    second read would never come and the test would fail.
    """
    flag(settings, tmp_path)
    failures = {"left": 2, "seen": 0, "loaded": False, "early": 0, "answered": 0}

    def gateway(route):
        if not failures["loaded"]:
            # Firefox fires the window's focus event at load, and a page
            # in maintenance re-checks on focus: let that read answer as
            # the server does, and count only the watch's own reads.
            failures["early"] += 1
            route.continue_()
            return
        failures["seen"] += 1
        if failures["left"] > 0:
            failures["left"] -= 1
            route.fulfill(status=502, body="Bad Gateway", content_type="text/html")
        else:
            route.continue_()

    def reads_reach(count):
        # The route handler runs on Playwright's loop, which only a
        # Playwright call pumps: wait with the page, not with time.sleep().
        deadline = time.monotonic() + 5
        while failures["seen"] < count and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert failures["seen"] == count

    def answered(request):
        # A load-time read answered (counted until the watch's own reads).
        if "/session/state" in request.url and not failures["loaded"]:
            failures["answered"] += 1

    page.on("requestfinished", answered)
    page.clock.install()
    page.route("**/session/state", gateway)
    visit(page, app.url("/fixture/"))
    expect(page.locator(".maintenance-notice")).to_be_visible()
    # A load-time read (Firefox) re-arms the watch when it answers: wait
    # until every one sent has been answered, and none more for 300 ms,
    # before counting. (Route handlers run only while Playwright waits.)
    deadline, quiet_since = time.monotonic() + 5, time.monotonic()
    while time.monotonic() - quiet_since < 0.3:
        assert time.monotonic() < deadline, failures
        if failures["answered"] < failures["early"]:
            quiet_since = time.monotonic()
        page.wait_for_timeout(50)
    failures["loaded"] = True
    assert failures["seen"] == 0
    # The watch's first read (10 s) fails, and so must re-arm the watch.
    page.clock.run_for(10_000)
    reads_reach(1)
    # Its second read (after the 1.5x backoff) can only come from that
    # re-arming; it fails too.
    page.clock.run_for(15_000)
    reads_reach(2)
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    settings.SYNC_MAINTENANCE_FILE.unlink()
    # The third read, again from the re-armed timer, finds the update over.
    page.clock.run_for(23_000)
    reads_reach(3)
    expect(page.locator(".maintenance-notice")).to_have_count(0)
    expect(page.locator("#save")).not_to_have_attribute("aria-disabled", "true")


def test_an_ended_session_during_maintenance_recovers_on_return(
    page, context, app, settings, tmp_path
):
    """The session ends while the barrier is up (the watch's 401 stops it);
    the person signs in elsewhere and comes back to the tab: the re-check
    resumes the page, keeps it locked while the update installs, and
    unlocks it once the update ends."""
    flag(settings, tmp_path)
    visit(page, app.url("/fixture/"))
    Session.objects.all().delete()
    page.evaluate(VISIBLE)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)
    expect(page.locator(".maintenance-notice")).to_be_visible()
    app.sign_in(context)
    page.evaluate(VISIBLE)
    expect(page.locator(".session-notice")).to_have_count(0, timeout=10000)
    expect(page.locator("#save")).to_have_attribute("aria-disabled", "true")
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.evaluate(VISIBLE)
    expect(page.locator(".maintenance-notice")).to_have_count(0, timeout=10000)
    expect(page.locator("#save")).not_to_have_attribute("aria-disabled", "true")
