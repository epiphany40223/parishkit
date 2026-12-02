"""The Credentials page's actions in a browser, and their states under axe.

#2213 slice 5b; Sync UI spec "Credentials". Rules: UI-R-004 (out of date),
UI-R-010 (in place), UI-R-013 (unavailable with a reason), UI-R-015 (field
errors), UI-R-017 (secret fields, Show/Hide), UI-R-030 (no sideways page
scroll), UI-R-032 (dialogs), UI-A-002 (axe) and UI-A-005 (focus).
"""

import contextlib
import dataclasses
import json
import re
import time

import pytest
from playwright.sync_api import expect

from parishkit.sync import secrets as store
from parishkit.sync.accounts import sessions
from parishkit.sync.core import credential_actions, credentials_page
from parishkit.sync.modules import storage
from parishkit.sync.secrets import credentials, kinds, slots

from ..fake_module.slots import PATHS
from .conftest import ENGINES, axe_violations, visit
from .test_axe import SCHEMES, WIDTHS
from .test_credentials_browser import MARK, MARKED, record
from .test_inplace_browser import rotate_csrf_cookie

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

ME = "admin@example.org"
KEY = "ps-api-key-1111aaaa"
NEW_KEY = "ps-api-key-9999zzzz"
SLACK = "xoxb-1234-5678-AbCdEfGhIjKlMnOp"
SERVICE_ACCOUNT = {
    "type": "service_account",
    "client_email": "sync@parish-project.iam.gserviceaccount.com",
    "private_key": (
        "-----BEGIN PRIVATE KEY-----\nMIIEnotArealKey==\n-----END PRIVATE KEY-----\n"
    ),
    "private_key_id": "abc123def456",
}


def save(kind, fields, label):
    """Store a credential as the page would; return its name."""
    name, errors = credentials.save(kind, fields, label=label, actor=ME)
    assert errors == {}
    return name


@pytest.fixture(autouse=True)
def no_checks(monkeypatch):
    """No provider checks unless a test registers one."""
    monkeypatch.setattr(kinds, "CHECKS", {})


@pytest.fixture
def stored(settings):
    """The made-up slot modules; an API key in the core slot, a service
    account in Google Groups' slot (off), and an unused Slack token."""
    settings.SYNC_MODULES = PATHS
    key = save("api_key", {"key": KEY}, "ParishSoft key")
    account = save(
        "google_service_account",
        {"key_json": json.dumps(SERVICE_ACCOUNT), "subject": "admin@parish.org"},
        "Workspace account",
    )
    slack = save("slack_token", {"token": SLACK}, "Slack alerts")
    slots.bind("core", "parishsoft", key, actor=ME)
    slots.bind("groups", "google.directory", account, actor=ME)
    return {"key": key, "account": account, "slack": slack}


def ids(name):
    """The opener, dialog and confirm button selectors of ``name``'s Delete."""
    element = credentials_page.escape_id(name)
    return (
        f"#delete-{element}",
        f"#delete-dialog-{element}",
        f"#delete-confirm-{element}",
    )


def step_up(context, seconds_ago=0.0, *, unconfirmed=False):
    """Record a step-up sign-in in the browser's session, as its return
    from the provider would (``sessions.step_up``): a fresh authentication
    ``seconds_ago``, or, ``unconfirmed``, one the provider didn't confirm."""
    from django.conf import settings
    from django.contrib.sessions.backends.db import SessionStore

    key = next(
        c["value"]
        for c in context.cookies()
        if c["name"] == settings.SESSION_COOKIE_NAME
    )
    session = SessionStore(session_key=key)
    if unconfirmed:
        session.pop(sessions.REAUTH_AT, None)
        session[sessions.REAUTH_UNCONFIRMED] = True
    else:
        session[sessions.REAUTH_AT] = time.time() - seconds_ago
    session[sessions.ACTIVE_AT] = time.time()
    session.save()


# Whether anything of ``secret`` is in the page: its HTML (attributes and
# text) or any field's live value.
HOLDS = """(secret) => document.documentElement.outerHTML.includes(secret)
  || Array.from(document.querySelectorAll("input, textarea"))
       .some((el) => el.value.includes(secret))"""
# What the browser fires on leaving a page for the back/forward cache and
# on coming back from it.
LEAVE_AND_RETURN = """() => {
  window.dispatchEvent(new PageTransitionEvent("pagehide", {persisted: true}));
  window.dispatchEvent(new PageTransitionEvent("pageshow", {persisted: true}));
}"""


# ---- Add and Replace ---------------------------------------------------------------


def test_add_saves_in_place_and_says_where_it_went(page, app, stored):
    """UI-R-010: Add credential, then a kind, then Save: one request, no
    reload, the notice takes focus and the status line names it; the
    secret field was masked and Show/Hide works."""
    posts = record(page, "POST", "/credentials/add/")
    visit(page, app.url("/credentials/"))
    page.get_by_role("link", name="Add credential").click()
    page.get_by_role("link", name="API key").click()
    expect(page.locator("main h1")).to_have_text("Add an API key")
    page.evaluate(MARK)
    page.locator("#cf-label").fill("Second key")
    secret = page.locator("#cf-key")
    secret.fill(NEW_KEY)
    expect(secret).to_have_attribute("type", "password")
    toggle = page.locator('[data-secret-toggle="cf-key"]')
    expect(toggle).to_have_accessible_name("Show api key")
    toggle.click()
    expect(secret).to_have_attribute("type", "text")
    expect(toggle).to_have_attribute("aria-pressed", "true")
    expect(toggle).to_have_accessible_name("Hide api key")
    page.locator("#cf-save").click()
    expect(page.locator("#form-status")).to_have_text("Added “Second key”.")
    notice = page.locator("#form-region .notice-success")
    expect(notice).to_be_focused()
    expect(notice).to_contain_text("Added “Second key”")
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1
    assert {item.label for item in credentials.listing()} >= {"Second key"}


def test_a_failed_provider_check_keeps_the_old_value(page, app, stored, monkeypatch):
    """Replace with a check that refuses: the summary takes focus with the
    provider's words, the secret field is empty again, the name typed
    stays, and the stored key is unchanged."""

    def refuse(value):
        """ParishSoft says no."""
        raise kinds.CheckFailed("ParishSoft refused this key.")

    monkeypatch.setitem(kinds.CHECKS, "api_key", refuse)
    name = stored["key"]
    visit(page, app.url(f"/credentials/{name}/replace/"))
    expect(page.locator("#cf-label")).to_have_value("ParishSoft key")
    page.locator("#cf-label").fill("Renamed key")
    page.locator("#cf-key").fill(NEW_KEY)
    page.locator("#cf-save").click()
    summary = page.locator("#form-region .error-summary")
    expect(summary).to_be_focused()
    expect(summary).to_contain_text("ParishSoft refused this key.")
    expect(page.locator("#form-status")).to_contain_text("Not saved")
    expect(page.locator("#cf-key")).to_have_value("")
    expect(page.locator("#cf-label")).to_have_value("Renamed key")
    assert credentials.stored(name).label == "ParishSoft key"
    monkeypatch.setitem(kinds.CHECKS, "api_key", lambda value: None)
    page.locator("#cf-key").fill(NEW_KEY)
    page.locator("#cf-save").click()
    expect(page.locator("#form-status")).to_contain_text("Replaced. New fingerprint")
    expect(page.locator("#cf-save")).to_be_focused()
    expect(page.locator("#cf-key")).to_have_value("")
    assert credentials.stored(name).label == "Renamed key"


# ---- Delete ----------------------------------------------------------------------


def test_the_delete_dialog_names_the_slots_and_cancels(page, app, stored):
    """UI-R-032: the dialog names the off module's slot it would empty;
    Cancel and Escape close it with nothing sent and focus on the row's
    button."""
    posts = record(page, "POST", "/delete/")
    opener, dialog, _confirm = ids(stored["account"])
    visit(page, app.url("/credentials/"))
    page.locator(opener).click()
    expect(page.locator(dialog)).to_be_visible()
    expect(page.locator(dialog).get_by_role("heading")).to_have_text(
        "Delete “Workspace account”?"
    )
    expect(page.locator(dialog)).to_contain_text(
        "Google Groups (off), slot google.directory"
    )
    page.keyboard.press("Escape")
    expect(page.locator(dialog)).to_be_hidden()
    expect(page.locator(opener)).to_be_focused()
    page.locator(opener).click()
    page.locator(dialog).get_by_role("button", name="Cancel").click()
    expect(page.locator(dialog)).to_be_hidden()
    expect(page.locator(opener)).to_be_focused()
    page.wait_for_timeout(300)
    assert posts == []


def test_delete_removes_the_row_and_the_binding_in_place(page, app, stored):
    """UI-R-010: the row goes, the Slots region shows the slot empty, focus
    goes to the table, the outcome is on the line below it, no reload."""
    opener, dialog, confirm = ids(stored["account"])
    visit(page, app.url("/credentials/"))
    page.evaluate(MARK)
    page.locator(opener).click()
    page.locator(confirm).click()
    expect(page.locator("#stored-status")).to_have_text(
        "Deleted “Workspace account”. These slots have no credential now: "
        "google.directory."
    )
    expect(page.locator("#stored-table")).to_be_focused()
    expect(page.locator("#stored-table")).not_to_contain_text("Workspace account")
    expect(page.locator("#slots-table")).not_to_contain_text("Workspace account")
    expect(page.locator(dialog)).to_have_count(0)
    expect(page.locator("template")).to_have_count(0)
    assert page.evaluate(MARKED) == "kept"
    assert slots.bindings() == {("core", "parishsoft"): stored["key"]}


def test_a_delete_refused_meanwhile_stays_open_with_the_reason(page, app, stored):
    """The module is turned on while the dialog is open: Delete is refused,
    the dialog stays open with the reason, Delete credential unavailable
    (UI-R-013); closing it returns to the row's button, now unavailable."""
    opener, dialog, confirm = ids(stored["account"])
    visit(page, app.url("/credentials/"))
    page.locator(opener).click()
    storage.set_module_enabled("groups", True, actor=ME)
    page.locator(confirm).click()
    found = page.locator(dialog)
    expect(found.locator(".error-summary")).to_be_focused()
    expect(found.locator(".error-summary")).to_contain_text(
        "Nothing was deleted: Google Groups (on) uses it now."
    )
    expect(page.locator(confirm)).to_have_attribute("aria-disabled", "true")
    expect(found.locator(".cred-dialog-status")).to_contain_text("Not deleted.")
    expect(found.locator(".cred-dialog-status")).to_contain_text(
        "Can't delete: Google Groups (on) uses it."
    )
    found.get_by_role("button", name="Cancel").click()
    expect(found).to_be_hidden()
    expect(page.locator(opener)).to_be_focused()
    expect(page.locator(opener)).to_have_attribute("aria-disabled", "true")
    assert credentials.stored(stored["account"]) is not None


def test_a_core_credential_cannot_be_deleted(page, app, stored):
    """UI-R-013: unavailable, focusable, with the reason in words; a click
    opens nothing."""
    opener, dialog, _ = ids(stored["key"])
    visit(page, app.url("/credentials/"))
    button = page.locator(opener)
    expect(button).to_have_attribute("aria-disabled", "true")
    reason = page.locator(f"#{button.get_attribute('aria-describedby')}")
    expect(reason).to_contain_text("Sync itself (the ParishSoft connection) uses it")
    button.click(force=True)
    expect(page.locator(dialog)).to_have_count(0)


# ---- Reveal ------------------------------------------------------------------------


def test_reveal_after_signing_in_again_shows_then_hides(page, context, app, stored):
    """With no fresh step-up, the page offers "Sign in again to reveal", a
    link to the sign-in page's step-up that comes back here; after it,
    Reveal shows the value masked with Show/Hide. The page's HTML never
    holds it, and leaving the page (and coming back) leaves nothing."""
    app.configure_provider()
    name = stored["key"]
    back = f"/credentials/{name}/"
    visit(page, app.url(back))
    expect(page.get_by_role("button", name="Reveal API key")).to_be_hidden()
    page.get_by_role("link", name="Sign in again to reveal").click()
    expect(page).to_have_url(re.compile(r"/sign-in/\?"))
    form = page.locator("form[data-signin]")
    expect(form.locator('input[name="next"]')).to_have_value(back)
    expect(form.locator('input[name="reauth"]')).to_have_value("1")
    expect(form.get_by_role("button", name="Sign in with Google")).to_be_visible()

    step_up(context)  # as the step-up's return to this page would
    visit(page, app.url(back))
    page.get_by_role("button", name="Reveal API key").click()
    value = page.locator("#reveal-value")
    expect(value).to_have_value(KEY)
    expect(value).to_have_attribute("type", "password")
    expect(page.locator("#reveal-status")).to_contain_text("Revealed.")
    toggle = page.locator('[data-secret-toggle="reveal-value"]')
    expect(toggle).to_have_accessible_name("Show API key")
    expect(toggle).to_be_focused()
    toggle.click()
    expect(value).to_have_attribute("type", "text")
    assert KEY not in page.content()

    visit(page, app.url("/credentials/"))
    page.go_back()
    expect(page.locator("#reveal-value")).to_have_value("")
    expect(page.locator('[data-reveal-step="shown"]')).to_be_hidden()
    expect(page.get_by_role("button", name="Reveal API key")).to_be_visible()
    assert page.evaluate(HOLDS, KEY) is False


def test_a_revealed_value_hides_after_its_time(page, context, app, stored, monkeypatch):
    """The timeout (shortened here, never slept through at full length)
    clears the value, shown or not, leaves nothing of it in the page, and
    says so."""
    monkeypatch.setattr(credential_actions, "REVEAL_SECONDS", 1)
    step_up(context)
    visit(page, app.url(f"/credentials/{stored['key']}/"))
    page.get_by_role("button", name="Reveal API key").click()
    expect(page.locator("#reveal-value")).to_have_value(KEY)
    page.locator('[data-secret-toggle="reveal-value"]').click()
    expect(page.locator("#reveal-status")).to_have_text(
        "Hidden again after 1 seconds. Select Reveal to see it again."
    )
    expect(page.locator("#reveal-value")).to_have_value("")
    expect(page.locator("#reveal-value")).to_have_attribute("type", "password")
    expect(page.locator('[data-reveal-step="shown"]')).to_be_hidden()
    assert page.evaluate(HOLDS, KEY) is False


def test_a_late_reveal_answer_after_leaving_shows_nothing(page, context, app, stored):
    """The Reveal answer is held while the page is left for the
    back/forward cache and comes back: the pending Reveal is abandoned,
    and when the answer is released nothing is shown; another deliberate
    Reveal is needed."""
    step_up(context)
    held = []
    page.route("**/reveal/", lambda route: held.append(route))
    visit(page, app.url(f"/credentials/{stored['key']}/"))
    with page.expect_request("**/reveal/"):
        page.get_by_role("button", name="Reveal API key").click()
    expect(page.locator("#reveal-status")).to_have_text("Revealing…")
    for _ in range(40):  # The route handler runs as Playwright dispatches.
        if held:
            break
        page.wait_for_timeout(50)
    assert len(held) == 1
    page.evaluate(LEAVE_AND_RETURN)
    # The page aborted the request, so releasing it may fail: either way
    # its answer must show nothing.
    with contextlib.suppress(Exception):
        held[0].continue_()
    page.wait_for_timeout(500)
    expect(page.locator("#reveal-value")).to_have_value("")
    expect(page.locator('[data-reveal-step="shown"]')).to_be_hidden()
    expect(page.locator("#reveal-status")).not_to_contain_text("Revealing")
    assert page.evaluate(HOLDS, KEY) is False
    page.unroute("**/reveal/")
    page.get_by_role("button", name="Reveal API key").click()
    expect(page.locator("#reveal-value")).to_have_value(KEY)


# Counts the page's calls of fetch for a Reveal (window.reveals), sent or
# not: a request ended before it is sent must not even be made.
COUNT_REVEALS = """() => {
  const send = window.fetch;
  window.reveals = 0;
  window.fetch = function (url) {
    if (String(url).indexOf("/reveal/") >= 0) {
      window.reveals += 1;
    }
    return send.apply(this, arguments);
  };
}"""


def test_a_token_refresh_after_leaving_sends_no_reveal(page, context, app, stored):
    """A Reveal refused as out of date waits on a token refresh; the page is
    left and comes back meanwhile, abandoning it. When the refresh then
    answers with a token, the Reveal is not sent again (no fetch made at
    all) and nothing is shown."""
    step_up(context)
    refreshes = []
    visit(page, app.url(f"/credentials/{stored['key']}/"))
    page.evaluate(COUNT_REVEALS)
    page.route(
        "**/reveal/",
        lambda route: route.fulfill(
            status=403,
            headers={"Content-Type": "application/json"},
            body='{"error": "out_of_date", "message": "Out of date."}',
        ),
    )
    page.route("**/session/csrf-token**", lambda route: refreshes.append(route))
    page.get_by_role("button", name="Reveal API key").click()
    for _ in range(40):  # The route handler runs as Playwright dispatches.
        if refreshes:
            break
        page.wait_for_timeout(50)
    assert len(refreshes) == 1
    assert page.evaluate("window.reveals") == 1
    page.evaluate(LEAVE_AND_RETURN)
    refreshes[0].fulfill(
        status=200,
        headers={"Content-Type": "application/json"},
        body='{"token": "fresh"}',
    )
    page.wait_for_timeout(300)
    assert page.evaluate("window.reveals") == 1
    expect(page.locator("#reveal-status")).not_to_contain_text("Revealing")
    expect(page.locator('[data-reveal-step="shown"]')).to_be_hidden()
    assert page.evaluate(HOLDS, KEY) is False


def test_reveal_works_in_place_after_a_refused_delete(page, context, app, stored):
    """A refused Delete on the credential's own page swaps its region,
    Reveal panel included; the new panel reveals in place (UI-R-010)."""
    name = stored["account"]
    opener, dialog, confirm = ids(name)
    step_up(context)
    reveals = record(page, "POST", "/reveal/")
    visit(page, app.url(f"/credentials/{name}/"))
    page.evaluate(MARK)
    page.locator(opener).click()
    storage.set_module_enabled("groups", True, actor=ME)
    page.locator(confirm).click()
    expect(page.locator(dialog).locator(".error-summary")).to_contain_text(
        "Nothing was deleted: Google Groups (on) uses it now."
    )
    page.locator(dialog).get_by_role("button", name="Cancel").click()
    expect(page.locator(dialog)).to_be_hidden()
    page.get_by_role("button", name="Reveal Google service account").click()
    value = page.locator("#reveal-value")
    expect(value).to_have_value(store.get(name))
    expect(page.locator("#reveal-status")).to_contain_text("Revealed.")
    assert page.evaluate(MARKED) == "kept"
    assert len(reveals) == 1


def test_reveal_recovers_from_a_sign_in_in_another_tab(page, context, app, stored):
    """A step-up sign-in in another tab gives a new session and rotates the
    CSRF secret, so this page's token is stale: Reveal's first POST is
    refused as out of date, and Reveal refreshes the token (the helper
    submitInPlace uses) and sends once more, showing the value with no
    reload."""
    step_up(context)
    visit(page, app.url(f"/credentials/{stored['key']}/"))
    page.evaluate(MARK)
    reveals = record(page, "POST", "/reveal/")
    app.sign_in(context)  # the other tab's sign-in: a new session
    step_up(context)  # ... from a step-up, fresh
    rotate_csrf_cookie(context, app)
    page.get_by_role("button", name="Reveal API key").click()
    expect(page.locator("#reveal-value")).to_have_value(KEY)
    expect(page.locator("#reveal-status")).to_contain_text("Revealed.")
    assert page.evaluate(MARKED) == "kept"
    assert len(reveals) == 2


def test_reveal_after_the_step_up_got_old_asks_to_sign_in(page, context, app, stored):
    """The page offered Reveal, but the step-up is older than 5 minutes by
    the time it is selected: refused, the panel turns to "Sign in again to
    reveal", focus on it, nothing shown."""
    step_up(context)
    visit(page, app.url(f"/credentials/{stored['key']}/"))
    step_up(context, seconds_ago=600)
    page.get_by_role("button", name="Reveal API key").click()
    again = page.get_by_role("link", name="Sign in again to reveal")
    expect(again).to_be_focused()
    expect(page.locator("#reveal-status")).to_contain_text("Sign in again to reveal it")
    expect(page.locator("#reveal-value")).to_have_value("")


# ---- Reconnect ------------------------------------------------------------------


def test_reconnect_appears_only_for_a_kind_with_a_connect_flow(
    page, app, settings, monkeypatch
):
    """No real kind connects yet; a made-up OAuth kind with a connect
    address gets Reconnect in its row and on its page."""
    settings.SYNC_MODULES = PATHS
    name = save("oauth", {"client_id": "cc", "client_secret": "cc-secret-1234"}, "CC")
    visit(page, app.url("/credentials/"))
    expect(page.get_by_role("link", name="Reconnect CC")).to_have_count(0)
    hooked = dataclasses.replace(
        kinds.KINDS["oauth"], connect_url=lambda n: f"/connect/{n}/"
    )
    monkeypatch.setitem(kinds.KINDS, "oauth", hooked)
    visit(page, app.url("/credentials/"))
    expect(page.get_by_role("link", name="Reconnect CC")).to_have_attribute(
        "href", f"/connect/{name}/"
    )
    visit(page, app.url(f"/credentials/{name}/"))
    expect(page.get_by_role("link", name="Reconnect")).to_have_attribute(
        "href", f"/connect/{name}/"
    )


# ---- axe (UI-A-002) and fit (UI-R-030) ------------------------------------------


def add_form(page, app, stored):
    """The Add form for a service account."""
    visit(page, app.url("/credentials/add/google_service_account/"))


def add_refused(page, app, stored):
    """A refused Add: marks and the summary."""
    visit(page, app.url("/credentials/add/slack_token/"))
    page.locator("#cf-save").click()
    expect(page.locator("#form-region .error-summary")).to_be_visible()


def replace_stale(page, app, stored):
    """An out-of-date Replace."""
    visit(page, app.url(f"/credentials/{stored['slack']}/replace/"))
    credentials.save(
        "slack_token",
        {"token": SLACK},
        label="Theirs",
        actor="o@example.org",
        name=stored["slack"],
    )
    page.locator("#cf-token").fill(SLACK)
    page.locator("#cf-save").click()
    expect(page.locator("#form-region .error-summary")).to_contain_text("out of date")


def delete_dialog(page, app, stored):
    """The Delete dialog naming an off module's slot."""
    visit(page, app.url("/credentials/"))
    opener, dialog, _ = ids(stored["account"])
    page.locator(opener).click()
    expect(page.locator(dialog)).to_be_visible()


def delete_refused(page, app, stored):
    """The Delete dialog back open, refused."""
    delete_dialog(page, app, stored)
    storage.set_module_enabled("groups", True, actor=ME)
    page.locator(ids(stored["account"])[2]).click()
    expect(page.locator(".cred-dialog-notice")).to_be_visible()


def credential_page(page, app, stored):
    """A credential's own page, ready to reveal, with Delete refused."""
    step_up(page.context)
    visit(page, app.url(f"/credentials/{stored['key']}/"))


def revealed(page, app, stored):
    """A value revealed, masked."""
    credential_page(page, app, stored)
    page.get_by_role("button", name="Reveal API key").click()
    expect(page.locator("#reveal-value")).to_have_value(KEY)


def sign_in_step(page, app, stored):
    """The "Sign in again to reveal" step, on a credential Delete allows."""
    visit(page, app.url(f"/credentials/{stored['slack']}/"))
    expect(page.get_by_role("link", name="Sign in again to reveal")).to_be_visible()


def unconfirmed_step(page, app, stored):
    """The step after a step-up whose provider confirmed no fresh sign-in,
    on Microsoft Entra, so the page's auth_time hint is checked too."""
    app.configure_provider("entra")
    step_up(page.context, unconfirmed=True)
    visit(page, app.url(f"/credentials/{stored['slack']}/"))
    expect(page.locator("#reveal-unconfirmed")).to_be_visible()
    expect(page.locator("#reveal-hint")).to_be_visible()


def step_up_page(page, app, stored):
    """The sign-in page's step-up, from "Sign in again to reveal"."""
    app.configure_provider()
    visit(page, app.url(f"/sign-in/?next=/credentials/{stored['slack']}/&reauth=1"))


def oauth_page(page, app, stored):
    """An OAuth client's page: Reveal unavailable, with the reason."""
    name = save("oauth", {"client_id": "cc", "client_secret": "cc-secret-1234"}, "CC")
    visit(page, app.url(f"/credentials/{name}/"))


STATES = {
    "kinds": lambda page, app, stored: visit(page, app.url("/credentials/add/")),
    "add": add_form,
    "add-refused": add_refused,
    "replace-out-of-date": replace_stale,
    "delete-dialog": delete_dialog,
    "delete-refused": delete_refused,
    "credential": credential_page,
    "revealed": revealed,
    "sign-in-again": sign_in_step,
    "step-up-unconfirmed": unconfirmed_step,
    "step-up-sign-in": step_up_page,
    "oauth": oauth_page,
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_action_states_have_no_axe_violations(
    browser_engine, app, axe_source, stored, state, width, scheme
):
    """Each new page and dialog state, at each width, in each scheme; no
    page scrolls sideways (a table scrolls only inside its own frame)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        STATES[state](page, app, stored)
        assert page.evaluate(
            "document.documentElement.scrollWidth"
            " <= document.documentElement.clientWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
