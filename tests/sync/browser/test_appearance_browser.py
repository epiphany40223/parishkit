"""The appearance switch in a browser (UI-V-001 to UI-V-003): a choice
applies at once, saves in place with the status line, and a failed save puts
the stored choice back and says why.
"""

import pytest
from playwright.sync_api import expect

from .conftest import ENGINES, visit
from .test_inplace_browser import PAGESHOW, record, rotate_csrf_cookie

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

# A marker the page keeps only while it is not reloaded or navigated.
MARK = "window.__kept = 'kept'"
MARKED = "window.__kept"


def choose(page, name):
    """Pick an appearance by clicking its label (the radio itself sits
    under the icon, as a person's pointer would find it)."""
    page.locator(".appearance label").filter(has_text=name).click()


def theme(page):
    """The ``data-theme`` attribute on ``<html>``, or ``None``."""
    return page.evaluate("document.documentElement.getAttribute('data-theme')")


def stored(app):
    """The appearance stored on the signed-in administrator's entry."""
    from parishkit.sync.accounts.models import AllowlistEntry

    return AllowlistEntry.objects.get(address="admin@example.org").appearance


def test_a_choice_applies_at_once_and_saves_in_place(page, app):
    """UI-V-003: Dark applies immediately, one POST answers 204, the status
    line says Saved., nothing reloads, and the choice survives a reload
    (UI-V-002: rendered by the server)."""
    visit(page, app.url("/"))
    page.evaluate(MARK)
    posts = []
    page.on("request", lambda r: posts.append(r) if r.method == "POST" else None)
    assert theme(page) is None
    choose(page, "Dark")
    assert theme(page) == "dark"
    status = page.locator("[data-appearance-status]")
    expect(status).to_have_text("Saved.")
    assert page.evaluate(MARKED) == "kept"
    assert page.url == app.url("/")
    assert len(posts) == 1 and posts[0].url == app.url("/account/appearance/")
    assert posts[0].response().status == 204
    assert stored(app) == "dark"

    page.reload()
    assert theme(page) == "dark"
    expect(page.get_by_label("Dark")).to_be_checked()

    choose(page, "Match this device")
    expect(status).to_have_text("Saved.")
    assert theme(page) is None
    assert stored(app) == "device"


ENDED_WORDS = (
    "Not saved: your session ended. Match this device is back; "
    "sign in again in the new tab, then choose again."
)


def test_a_failed_save_puts_the_stored_choice_back(page, context, app):
    """UI-V-003: with every cookie gone, the save is refused (no token); the
    refresh finds no session, so the POST is not replayed, the page returns
    to the stored choice, and it says the session ended (UI-S-003)."""
    visit(page, app.url("/"))
    context.clear_cookies()
    posts = record(page, "POST", "/account/appearance/")
    choose(page, "Light")
    expect(page.locator("[data-appearance-status]")).to_have_text(ENDED_WORDS)
    assert theme(page) is None
    expect(page.get_by_label("Match this device")).to_be_checked()
    assert stored(app) == "device"
    assert len(posts) == 1
    expect(page.locator(".session-notice")).to_be_visible()


def test_an_expired_session_with_a_valid_token_says_the_session_ended(
    page, context, app
):
    """UI-S-003: the session expired by idle time but the CSRF cookie and the
    page's token are still valid. The save gets 401 signed_out: the page
    shows the session-ended notice with its sign-in link and says so on the
    status line, not a generic failure, and the choice goes back."""
    visit(page, app.url("/"))
    app.expire_session(context)
    posts = record(page, "POST", "/account/appearance/")
    choose(page, "Dark")
    notice = page.locator(".session-notice")
    expect(notice).to_be_visible()
    expect(notice.locator(".notice-title")).to_have_text(
        "Your session ended. Sign in again to continue."
    )
    link = notice.get_by_role("link", name="Sign in again (opens a new tab)")
    expect(link).to_have_attribute("href", "/sign-in/")
    expect(page.locator("[data-appearance-status]")).to_have_text(ENDED_WORDS)
    assert theme(page) is None
    expect(page.get_by_label("Match this device")).to_be_checked()
    assert stored(app) == "device"
    assert [post.response().status for post in posts] == [401]


def test_after_signing_in_again_elsewhere_the_foot_still_works(page, context, app):
    """Signing in again in another tab rotates the CSRF secret, so this
    page's tokens are stale. The appearance save is refused once, refreshes
    its token and is sent once more; Sign out refreshes its token before
    submitting, so it signs out instead of being refused."""
    visit(page, app.url("/"))
    rotate_csrf_cookie(context, app)
    posts = record(page, "POST", "/account/appearance/")
    refreshes = record(page, "GET", "/session/csrf-token")
    choose(page, "Dark")
    expect(page.locator("[data-appearance-status]")).to_have_text("Saved.")
    assert stored(app) == "dark"
    assert [post.response().status for post in posts] == [403, 204]
    assert len(refreshes) == 1

    page.get_by_role("button", name="Sign out").click()
    page.wait_for_url(app.url("/sign-in/"))
    expect(page.locator(".notice-success .notice-title")).to_have_text(
        "You're signed out of Sync"
    )
    assert len(refreshes) == 2
    visit(page, app.url("/runs/"), 200)
    assert page.url.startswith(app.url("/sign-in/"))


def test_a_recheck_that_finds_the_session_back_refreshes_every_form(page, context, app):
    """After the session ended and the person signed in again, the page's
    re-check (here on pageshow) finds the session back and refreshes every
    form's token, the native Sign out form's included, so nothing is
    refused for a stale token."""
    visit(page, app.url("/"))
    token = page.locator(".account-signout input[name=csrfmiddlewaretoken]")
    stale = token.input_value()
    refreshes = record(page, "GET", "/session/csrf-token")
    context.clear_cookies()
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_be_visible(timeout=10000)
    app.sign_in(context)
    page.evaluate(PAGESHOW)
    expect(page.locator(".session-notice")).to_have_count(0, timeout=10000)
    expect(token).not_to_have_value(stale)
    assert len(refreshes) == 1
    page.get_by_role("button", name="Sign out").click()
    page.wait_for_url(app.url("/sign-in/"))
    expect(page).to_have_title("Signed out · ParishKit Sync")


def test_the_switch_keeps_working_during_maintenance(page, app, settings, tmp_path):
    """Like Sign out, the switch is exempt from the maintenance lock and the
    server accepts the save while an update installs."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating\n")
    visit(page, app.url("/runs/"))
    expect(
        page.get_by_role("status").filter(has_text="update is in progress")
    ).to_be_visible()
    expect(page.get_by_label("Dark")).to_be_enabled()
    choose(page, "Dark")
    expect(page.locator("[data-appearance-status]")).to_have_text("Saved.")
    assert stored(app) == "dark"
    expect(page.get_by_role("button", name="Sign out")).not_to_have_attribute(
        "aria-disabled", "true"
    )
