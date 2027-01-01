"""A page goes on only for the account it was made for.

Sync UI spec, "The in-place helper" (Ended session): every answer carries
an opaque mark of the account it was made for, and a page made for another
one draws nothing of it, saves nothing as it and ends, whatever the page
asked. Sign out alone works whoever is signed in.
"""

import re
from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync.accounts.models import AllowlistEntry
from parishkit.sync.logbook.models import LogRecord

from .conftest import ENGINES, PAGESHOW, visit
from .test_modules_browser import until

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

WORDS = "You are signed in differently now. Reload this page."
NOT_SAVED = "Not saved: you are signed in differently now. Reload this page."
NO_ANSWER = "The server didn't answer. Check the page, then try again in a moment."


def other_person(page, app, *, old_token=False):
    """Another person signs in, as in another tab of the same browser. With
    ``old_token`` the browser keeps the CSRF cookie from before, as when the
    answer to its request for the page's icon sets it again: the page's
    token is still good."""
    if not old_token:
        page.context.clear_cookies()
    app.sign_in(page.context, other=True)


def assert_ended(page):
    """The page shows, once, that it is signed in differently."""
    notice = page.locator(".session-notice")
    expect(notice).to_have_count(1)
    expect(notice).to_contain_text(WORDS)
    expect(notice).to_contain_text("This page stopped updating at")
    expect(notice).to_contain_text("Your unsaved changes here were not saved.")
    expect(notice.get_by_role("link", name="Reload this page")).to_be_visible()


@pytest.mark.parametrize("learned", [True, False])
def test_sign_out_works_whoever_is_signed_in(page, app, learned):
    """Sign out on the old page signs out the person who is signed in now,
    whether or not the page knew of them."""
    app.configure_provider()
    visit(page, app.url("/"))
    other_person(page, app)
    if learned:
        page.evaluate(PAGESHOW)
        assert_ended(page)
    page.get_by_role("button", name="Sign out").click()
    page.wait_for_url(app.url("/sign-in/"))
    expect(page).to_have_title("Signed out · ParishKit Sync")
    visit(page, app.url("/runs/"), 200)
    assert page.url.startswith(app.url("/sign-in/"))


def logs(page, app):
    """The Logs page with 30 records, its second page a click away."""
    for n in range(30):
        LogRecord.objects.create(
            at=timezone.now() - timedelta(minutes=30 - n),
            level=20,
            message=f"r{n}",
            logger="t",
            source="web",
        )
    visit(page, app.url("/logs/?size=25"))


# What a person can ask of the Logs page in place: the press, and the line
# that answers it.
READS = {
    "filter": ("#lf-apply", "#lf-status", WORDS),
    "pager": ("#logs-next", "#logs-page-status", WORDS),
    "newer": (
        "#logs-newer",
        "#logs-newer-status",
        "Not shown: you are signed in differently now. Reload this page.",
    ),
    "export": (
        "#logs-export-csv",
        "#logs-export-status",
        "Export failed: you are signed in differently now. Reload this page.",
    ),
}


@pytest.mark.parametrize("read", list(READS))
def test_another_accounts_answer_is_not_drawn(page, app, read):
    """A filter, a pager, Newer records and an export's check are answered
    for the person signed in now: nothing of the answer is shown, the page
    stays as it was and says why. Nothing is downloaded."""
    button, line, words = READS[read]
    logs(page, app)
    address = page.url
    rows = page.locator("td.logs-message").all_inner_texts()
    downloads = []
    page.on("download", lambda download: downloads.append(download))
    other_person(page, app)
    LogRecord.objects.create(
        at=timezone.now(), level=20, message="late", logger="t", source="web"
    )
    page.locator(button).click()
    expect(page.locator(line)).to_contain_text(words)
    assert_ended(page)
    assert page.locator("td.logs-message").all_inner_texts() == rows
    assert page.url == address and downloads == []


@pytest.mark.parametrize("old_token", [True, False])
def test_a_save_is_not_made_as_another_account(page, app, fixture_urls, old_token):
    """A save's stale token isn't replaced by the other account's, and one
    that is still good saves nothing either, then or on a second try. The
    edit stays."""
    visit(page, app.url("/fixture/"))
    token = "document.getElementById('note').form.csrfmiddlewaretoken.value"
    own = page.evaluate(token)
    page.locator("#note").fill("mine")
    other_person(page, app, old_token=old_token)
    for _ in range(2):
        page.locator("#save").click()
        expect(page.locator("#save-status")).to_contain_text(NOT_SAVED)
        expect(page.locator("#save")).not_to_have_attribute("aria-busy", "true")
        assert_ended(page)
    assert fixture_urls.STATE["notes"] == []
    assert page.evaluate(token) == own
    expect(page.locator("#note")).to_have_value("mine")


@pytest.mark.parametrize("old_token", [True, False])
def test_the_appearance_is_not_saved_for_another_account(page, app, old_token):
    """The switch goes back, and neither account's choice changes."""
    visit(page, app.url("/"))
    other_person(page, app, old_token=old_token)
    page.locator(".appearance label").filter(has_text="Dark").click()
    expect(page.locator("[data-appearance-status]")).to_contain_text(NOT_SAVED)
    expect(page.get_by_label("Match this device")).to_be_checked()
    assert_ended(page)
    assert set(AllowlistEntry.objects.values_list("appearance", flat=True)) == {
        "device"
    }


def test_the_page_goes_on_for_its_own_account(page, app, fixture_urls):
    """The page's own account is back: the warning goes and a save works;
    then another is there again, and the page ends again."""
    visit(page, app.url("/fixture/"))
    other_person(page, app)
    page.evaluate(PAGESHOW)
    assert_ended(page)
    page.context.clear_cookies()
    app.sign_in(page.context)
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_have_count(0)
    page.locator("#note").fill("mine")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_contain_text("Saved.")
    assert fixture_urls.STATE["notes"] == ["mine"]
    other_person(page, app)
    page.evaluate(PAGESHOW)
    assert_ended(page)


def test_another_accounts_old_answer_ends_nothing(page, app):
    """An answer for another account arrives after the page's own account
    is back and proved so: it is old news, and the page goes on."""
    held = []
    visit(page, app.url("/fixture/"))
    # Counts each answer once the page's scripts are done with it.
    page.evaluate(
        """() => {
          const real = window.fetch;
          window.pkAnswered = 0;
          window.fetch = (...sent) => real(...sent).then((response) => {
            setTimeout(() => { window.pkAnswered += 1; }, 0);
            return response;
          });
        }"""
    )
    answered = "window.pkAnswered"
    page.route("**/session/state", lambda route: held.append(route))
    other_person(page, app)
    page.evaluate(PAGESHOW)
    until(page, lambda: held)
    old = held[0].fetch()
    page.context.clear_cookies()
    app.sign_in(page.context)
    page.evaluate(PAGESHOW)
    until(page, lambda: len(held) == 2)
    held[1].continue_()
    until(page, lambda: page.evaluate(answered) == 1)
    held[0].fulfill(response=old)
    until(page, lambda: page.evaluate(answered) == 2)
    expect(page.locator(".session-notice")).to_have_count(0)
    page.unroute("**/session/state")
    other_person(page, app)
    page.evaluate(PAGESHOW)
    assert_ended(page)


def test_an_ended_session_then_another_account(page, app):
    """The page first learns that its session ended, then that another
    account is signed in: one warning, the later one. Its link reloads the
    page, with a #fragment in the address too."""
    visit(page, app.url("/fixture/#note"))
    page.context.clear_cookies()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_contain_text("Your session ended.")
    app.sign_in(page.context, other=True)
    page.evaluate(PAGESHOW)
    assert_ended(page)
    page.evaluate("document.querySelector('h1').dataset.mark = 'old'")
    with page.expect_navigation():
        page.locator(".session-notice a").click()
    assert page.evaluate("document.querySelector('h1').dataset.mark") is None
    expect(page.locator(".session-notice")).to_have_count(0)


def test_the_maintenance_watch_ends_too(page, app, settings, tmp_path):
    """The re-check while an update installs finds another account."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    visit(page, app.url("/"))
    other_person(page, app)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    assert_ended(page)


def strip_mark(page, pattern):
    """Answer requests for ``pattern`` as the server does, without a mark."""

    def answer(route):
        """The server's own answer, its mark taken off."""
        if "x-parishkit-inplace" not in route.request.headers:
            route.continue_()
            return
        response = route.fetch()
        headers = {
            name: value
            for name, value in response.headers.items()
            if name != "x-parishkit-account"
        }
        route.fulfill(response=response, headers=headers)

    page.route(pattern, answer)


def test_an_answer_without_a_mark_counts_as_failed(page, app, fixture_urls):
    """Nobody knows whose it is, so it isn't drawn; the page doesn't claim
    to be signed in differently."""
    visit(page, app.url("/fixture/"))
    strip_mark(page, re.compile("/fixture/"))
    page.locator("#note").fill("hello")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_contain_text(NO_ANSWER)
    expect(page.locator("#saved-count")).to_have_text("Saved 0 notes")
    expect(page.locator(".session-notice")).to_have_count(0)


def test_a_page_without_a_mark_is_as_before(page, app):
    """A page with no mark of its own (one served just before the update
    that brought the marks, its script just after) has nothing to compare:
    it takes its answers, until it is reloaded."""
    visit(page, app.url("/fixture/"))
    page.evaluate("document.body.removeAttribute('data-account')")
    page.locator("#note").fill("hello")
    page.locator("#save").click()
    expect(page.locator("#save-status")).to_contain_text("Saved.")
    expect(page.locator("#saved-count")).to_have_text("Saved 1 notes")
