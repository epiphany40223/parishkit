"""The sign-in page in a browser: the card, the working button, each
outcome's notice, Sign out and an expired session.

Sync UI spec, "Sign-in"; UI-R-022, UI-R-023.
"""

import pytest
from playwright.sync_api import expect

from .conftest import ENGINES, visit

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

WIDE = {"width": 1440, "height": 900}
NARROW = {"width": 320, "height": 640}

# (outcome, status, page title, notice title) for the fixture route.
OUTCOMES = [
    ("not_allowlisted", 403, "Can't sign in", "This account can't sign in to Sync"),
    (
        "subject_mismatch",
        403,
        "Can't sign in: a different account",
        "This address belongs to a different account now",
    ),
    ("provider_error", 403, "Sign-in didn't finish", "Sign-in didn't finish"),
    ("signed_out", 200, "Signed out", "You're signed out of Sync"),
    ("expired", 200, "Session ended", "Your session ended"),
]


@pytest.fixture
def signed_out_page(context, app):
    """A page in a context with no session, and a provider configured."""
    app.configure_provider()
    return context.new_page()


def test_the_card_is_centred_with_a_full_width_button(signed_out_page, app):
    """The plain page: one centred card, the heading, one primary button as
    wide as the card's content, the introduction and the help line."""
    page = signed_out_page
    page.set_viewport_size(WIDE)
    visit(page, app.url("/sign-in/"))
    expect(page).to_have_title("Sign in · ParishKit Sync")
    card = page.locator(".signin-card")
    expect(card).to_be_visible()
    expect(page.locator("#sidebar")).to_have_count(0)
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Sign in to ParishKit Sync")
    box = card.bounding_box()
    assert abs((box["x"] + box["width"] / 2) - WIDE["width"] / 2) < 16, box
    button = page.get_by_role("button", name="Sign in with Google")
    expect(button).to_be_visible()
    inner = page.evaluate(
        "() => { const c = document.querySelector('.signin-card');"
        " const s = getComputedStyle(c);"
        " return c.clientWidth - parseFloat(s.paddingLeft)"
        " - parseFloat(s.paddingRight); }"
    )
    assert abs(button.bounding_box()["width"] - inner) < 1
    expect(page.locator(".signin-lede")).to_contain_text("Google account")
    expect(page.locator(".signin-help")).to_contain_text("Need access?")
    expect(page.locator(".notice")).to_have_count(0)


# Keeps the sign-in form on the page: a listener added after sync.js's own
# stops the native submission (which would leave for the provider) and
# records whether sync.js had already stopped it (a second press).
HOLD_SUBMIT = """() => {
  window.__submits = [];
  document.querySelector('form[data-signin]').addEventListener('submit', e => {
    window.__submits.push(e.defaultPrevented);
    e.preventDefault();
  });
}"""


def test_pressing_the_button_shows_signing_in_and_sends_once(signed_out_page, app):
    """UI-R-023: the pressed button is busy with the spinner and "Signing
    in…"; a second press sends nothing more."""
    page = signed_out_page
    visit(page, app.url("/sign-in/"))
    page.evaluate(HOLD_SUBMIT)
    button = page.locator(".signin-btn")
    button.click()
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button).to_have_text("Signing in…")
    expect(button.locator(".spinner")).to_have_count(1)
    button.click()
    # The first press was sent (not stopped by sync.js); the second was.
    assert page.evaluate("window.__submits") == [False, True]


@pytest.mark.parametrize("viewport", [WIDE, NARROW], ids=["1440", "320"])
@pytest.mark.parametrize(
    "outcome, status, title, notice", OUTCOMES, ids=[o[0] for o in OUTCOMES]
)
def test_each_outcome_shows_one_notice(
    signed_out_page, app, outcome, status, title, notice, viewport
):
    """UI-R-022: one notice with an icon, a title and a body; the page title
    names the outcome; the card still has its one button."""
    page = signed_out_page
    page.set_viewport_size(viewport)
    visit(page, app.url(f"/fixture/sign-in/{outcome}/"), status)
    expect(page).to_have_title(f"{title} · ParishKit Sync")
    notices = page.locator(".signin-card .notice")
    expect(notices).to_have_count(1)
    expect(notices.locator(".notice-title")).to_have_text(notice)
    expect(notices.locator("svg.icon")).to_have_count(1)
    expect(page.locator(".signin-btn")).to_have_count(1)
    used = page.locator(".signin-address")
    expect(used).to_have_count(1 if outcome == "not_allowlisted" else 0)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def test_refusals_offer_a_different_account(signed_out_page, app):
    """A refused account can pick another one (the chooser is asked for)."""
    page = signed_out_page
    visit(page, app.url("/fixture/sign-in/not_allowlisted/"), 403)
    retry = page.get_by_role("button", name="Sign in with a different account")
    expect(retry).to_be_visible()


def test_sign_out_lands_on_the_signed_out_notice(page, app):
    """Sign out (a POST from the sidebar foot) ends on the sign-in page with
    the signed-out notice, once."""
    app.configure_provider()
    visit(page, app.url("/"))
    page.get_by_role("button", name="Sign out").click()
    page.wait_for_url(app.url("/sign-in/"))
    expect(page).to_have_title("Signed out · ParishKit Sync")
    expect(page.locator(".notice-success .notice-title")).to_have_text(
        "You're signed out of Sync"
    )
    # Signed out for real: a page that needs sign-in is not served.
    visit(page, app.url("/runs/"), 200)
    assert page.url.startswith(app.url("/sign-in/"))
    expect(page.locator(".notice")).to_have_count(0)


def test_an_expired_session_says_so_on_sign_in(context, app):
    """An expired session's next page load lands on sign-in with the
    session-ended notice, keeping the page asked for."""
    app.configure_provider()
    app.sign_in(context, expired=True)
    page = context.new_page()
    visit(page, app.url("/runs/"), 200)
    assert page.url == app.url("/sign-in/?next=/runs/")
    expect(page).to_have_title("Session ended · ParishKit Sync")
    title = page.locator(".notice-info .notice-title")
    expect(title).to_have_text("Your session ended")
    expect(page.locator('input[name="next"]')).to_have_value("/runs/")
