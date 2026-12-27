"""The Family form while it loads: it says so, for a minute at most.

The real page and scripts, with the form's own request held, lost or late
(#4005; the parishioner-portal spec, "Form state and navigation"; UI-R-011,
UI-R-013, UI-R-023).
"""

from contextlib import contextmanager, suppress
from datetime import timedelta

import pytest

from .conftest import NOW
from .test_components import axe_violations
from .test_family_response import expect, form_payload
from .test_family_status_screens import box, console_lines, fits
from .waits import recorded

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WORDS = "Opening your form…"
LEAVING = "Signing out…"
FAILED = "The form didn't load"
LIMIT = 61_000


@contextmanager
def held_routes():
    """A list for held routes; what is still held at the end is let go."""
    from playwright.sync_api import Error

    held = []
    try:
        yield held
    finally:
        for route in held:
            # Already answered, or abandoned by the page.
            with suppress(Error):
                route.abort()


def give_form(route):
    """Answer a load with the form."""
    route.fulfill(json={"form": form_payload()})


def late(page, route):
    """Answer a load that the page has abandoned, with time to do harm."""
    from playwright.sync_api import Error

    # An engine may refuse to answer a request that is gone.
    with suppress(Error):
        give_form(route)
    page.wait_for_timeout(100)


def line(page):
    """The line that says the form is loading."""
    return page.locator("#family-loading")


def title(page):
    """The screen's one h1."""
    return page.get_by_role("heading", level=1)


def retry(page):
    """The failure screen's button."""
    return page.locator("#family-start")


def cancel(page):
    """Cancel and sign out."""
    return page.locator("#family-cancel button")


def stopped(page, origin, load):
    """Open the page with its clock standing still, so that only the test
    lets time pass."""
    page.clock.install(time=NOW)
    page.clock.pause_at(NOW + timedelta(seconds=1))
    page.route("**/family/form", lambda route: load(route))
    page.route(
        "**/family/presence", lambda route: route.fulfill(json={"recorded": True})
    )
    page.goto(origin + "/family")


def test_a_quick_load_shows_no_words(page, component_origin):
    """The form is there before the words are due, and they never come."""
    stopped(page, component_origin, give_form)
    expect(title(page)).to_have_text("Welcome")
    expect(title(page)).to_be_focused()
    page.clock.run_for(2_000)
    expect(page.get_by_text(WORDS)).to_have_count(0)


@pytest.mark.parametrize("size", ["100%", "200%"])
@pytest.mark.parametrize("width", [320, 390, 1366])
def test_a_slow_load_says_so_and_nothing_moves(
    page, component_origin, axe_source, width, size
):
    """After half a second, once, in room that was there; then the form."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": width, "height": 700})
    with held_routes() as held:
        stopped(page, component_origin, lambda route: held.append(route))
        recorded(page, held, 1)
        page.evaluate("(s) => { document.documentElement.style.fontSize = s; }", size)
        page.clock.run_for(400)
        expect(line(page)).to_have_text("")
        before = [box(line(page)), box(cancel(page))]
        page.clock.run_for(200)
        expect(line(page)).to_have_text(WORDS)
        expect(line(page).locator(".spinner")).to_be_visible()
        expect(page.get_by_role("status").filter(has_text=WORDS)).to_have_count(1)
        assert [box(line(page)), box(cancel(page))] == before
        assert fits(page)
        expect(cancel(page)).to_be_enabled()
        page.clock.resume()
        assert axe_violations(page, axe_source) == []
        give_form(held[0])
        expect(title(page)).to_have_text("Welcome")
        expect(title(page)).to_be_focused()
        expect(page.get_by_text(WORDS)).to_have_count(0)
    assert errors == []


def test_a_load_without_an_answer_ends_after_a_minute(page, component_origin):
    """Try again then loads anew, with the same words and limit, on a screen
    that stays as it was; a late answer to an abandoned load changes nothing."""
    told = console_lines(page, "ended the form's load")
    with held_routes() as held:
        stopped(page, component_origin, lambda route: held.append(route))
        recorded(page, held, 1)
        for count in (2, 3):
            page.clock.run_for(59_000)
            expect(line(page)).to_have_text(WORDS)
            page.clock.run_for(2_000)
            expect(title(page)).to_have_text(FAILED)
            expect(title(page)).to_be_focused()
            expect(line(page)).to_have_text("")
            expect(retry(page)).to_be_enabled()
            late(page, held[count - 2])
            expect(title(page)).to_have_text(FAILED)
            parts = [title(page), retry(page), line(page), cancel(page)]
            before = [box(part) for part in parts]
            retry(page).focus()
            page.keyboard.press("Enter")
            expect(retry(page)).to_have_attribute("aria-busy", "true")
            page.clock.run_for(600)
            expect(line(page)).to_have_text(WORDS)
            expect(retry(page)).to_be_focused()
            assert [box(part) for part in parts] == before
            page.keyboard.press("Enter")
            recorded(page, held, count)
        give_form(held[2])
        expect(title(page)).to_have_text("Welcome")
        expect(title(page)).to_be_focused()
        expect(page.get_by_text(WORDS)).to_have_count(0)
    assert len(told) == 2 and all("limit 60000 ms" in words for words in told)


@pytest.mark.parametrize("answered", [True, False])
def test_a_phone_that_slept_gives_the_load_ten_seconds_more(
    page, component_origin, answered
):
    """Its answer may be waiting to be read; without one, the load ends."""
    with held_routes() as held:
        stopped(page, component_origin, lambda route: held.append(route))
        recorded(page, held, 1)
        page.clock.fast_forward(600_000)
        page.clock.run_for(9_000)
        expect(line(page)).to_have_text(WORDS)
        expect(retry(page)).to_be_hidden()
        if answered:
            give_form(held[0])
            expect(title(page)).to_have_text("Welcome")
        else:
            page.clock.run_for(2_000)
            expect(title(page)).to_have_text(FAILED)
            expect(retry(page)).to_be_enabled()


@pytest.mark.parametrize("again", [False, True], ids=["first load", "Try again"])
def test_signing_out_ends_the_load(page, component_origin, again):
    """No form, and no failure, appears beside the sign-out, which goes on."""
    with held_routes() as held, held_routes() as checks:
        page.route("**/family/keepalive", lambda route: checks.append(route))
        page.route("**/family/logout", lambda route: route.fulfill(body="Signed out"))
        stopped(page, component_origin, lambda route: held.append(route))
        recorded(page, held, 1)
        if again:
            page.clock.run_for(LIMIT)
            retry(page).click()
            recorded(page, held, 2)
        page.clock.run_for(600)
        expect(line(page)).to_have_text(WORDS)
        cancel(page).click()
        recorded(page, checks, 1)
        expect(line(page)).to_have_text("")
        expect(page.locator("#family-cancel [role=status]")).to_have_text(LEAVING)
        late(page, held[-1])
        expect(page.get_by_role("heading", name="Welcome")).to_have_count(0)
        if again:
            expect(title(page)).to_have_text(FAILED)
            expect(retry(page)).to_have_attribute("aria-disabled", "true")
            expect(retry(page)).to_have_accessible_description(LEAVING)
            retry(page).click(force=True)
            page.wait_for_timeout(100)
            assert len(held) == 2
        else:
            expect(title(page)).to_have_count(0)
        checks[0].fulfill(json={})
        expect(page.locator("body")).to_have_text("Signed out")


def test_a_session_that_ends_during_a_load_stays_ended(page, component_origin):
    """The load's own limit, later, does not draw its failure over that."""
    told = console_lines(page, "ended the form's load")
    with held_routes() as held:
        stopped(page, component_origin, lambda route: held.append(route))
        recorded(page, held, 1)
        page.route(
            "**/family/presence",
            lambda route: route.fulfill(status=403, json={"error": "session_ended"}),
        )
        page.clock.run_for(31_000)
        expect(title(page)).to_have_text("Your session has ended")
        expect(page.get_by_text(WORDS)).to_have_count(0)
        page.clock.run_for(LIMIT)
        recorded(page, told, 1)
        page.wait_for_timeout(100)
        expect(title(page)).to_have_text("Your session has ended")
        expect(retry(page)).to_have_count(0)
