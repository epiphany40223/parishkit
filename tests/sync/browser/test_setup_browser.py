"""The first-run setup wizard in a browser, and its pages under axe.

Sync UI spec, "First-run setup wizard" and "Common states"; UI-R-013,
UI-R-014, UI-R-015, UI-R-017, UI-R-023, UI-R-040, UI-A-002.

The browser holds a claimed setup code: the test's Django client claims a
code and completes the steps a test starts after, then its session cookie
goes into the browser (as ``App.sign_in`` does for a signed-in session), so
each test opens its step at once.
"""

import re

import pytest
from django.conf import settings as django_settings
from playwright.sync_api import expect

from parishkit.sync import secrets
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.setup import tokens
from parishkit.sync.setup.models import IDENTITY, SETUP

from ..wizard_client import WizardClient
from .conftest import ENGINES, LOST, PAGESHOW, axe_violations, refill, visit
from .test_modules_browser import until

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.setup_unfinished,
]

WIDE = {"width": 1440, "height": 900}
NARROW = {"width": 320, "height": 640}
STEPS = ["provider", "administrator", "escrow", "timezone", "finish"]
POSTS = {
    "provider": {
        "kind": "google",
        "client_id": "client-id.apps.googleusercontent.com",
        "client_secret": "client-secret-value",
    },
    "administrator": {"address": "pat.rivera@example.org"},
    "escrow": {"key_saved": "yes"},
    "timezone": {"timezone": "America/Chicago"},
}
KEY = secrets.EscrowKey("k1", "/etc/parishkit-sync/keys/k1.key", "3f9a 61c2 0be4 7d18")
# Keeps the wizard's form on the page: a listener added after the app's own
# (sync.js and wizard.js run theirs first) stops the native submission, so
# the working state stays to be checked (a held route would hang the page).
HOLD_SUBMIT = """() => {
  document.addEventListener('submit', e => e.preventDefault());
}"""


# Counts the submissions that would send a request, then holds every one,
# so a test can press twice and see how many got through. Added after the
# app's own listeners, it sees whether they refused the submission.
COUNT_SUBMITS = """() => {
  window.__sent = 0;
  document.addEventListener('submit', e => {
    if (!e.defaultPrevented) { window.__sent += 1; }
    e.preventDefault();
  });
}"""
RESTORE = "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"


@pytest.fixture
def page(context):
    """A page with no session: setup comes before anyone can sign in."""
    return context.new_page()


@pytest.fixture
def with_key(monkeypatch):
    """A master key to save (the seam has none until #2213)."""
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [KEY])


def claimed(context, app, upto):
    """Give ``context`` a session that claimed a code and did every step
    before ``upto``; return the step's address."""
    client = WizardClient()
    assert client.post("/setup/", {"code": tokens.issue(SETUP)}).status_code == 302
    for name in STEPS[: STEPS.index(upto)]:
        assert client.post(f"/setup/{name}/", POSTS[name]).status_code == 302, name
    cookie = client.cookies[django_settings.SESSION_COOKIE_NAME]
    context.add_cookies(
        [{"name": cookie.key, "value": cookie.value, "url": app.origin}]
    )
    return app.url(f"/setup/{upto}/")


def new_context(browser_engine, width, scheme="light", **options):
    """A context at ``width`` in ``scheme``, with motion reduced."""
    return browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
        **options,
    )


def no_sideways_scroll(page):
    """No page scrolls sideways at any width."""
    return page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


# --- every page under axe, at both widths, in both schemes (UI-A-002) ---------


def open_step(browser_engine, app, name, width, scheme):
    """A context on step ``name``."""
    context = new_context(browser_engine, width, scheme)
    url = claimed(context, app, name)
    page = context.new_page()
    visit(page, url)
    return context, page


def open_replaced(browser_engine, app, width, scheme):
    """A context whose code host recovery replaced: "no longer works"."""
    context = new_context(browser_engine, width, scheme)
    claimed(context, app, "provider")
    tokens.issue(SETUP)
    page = context.new_page()
    visit(page, app.url("/setup/"))
    expect(page.locator("main h1")).to_have_text("This setup code no longer works")
    return context, page


def open_plain(browser_engine, app, path, width, scheme, status=200):
    """A context with no claim on ``path``."""
    tokens.issue(SETUP)
    context = new_context(browser_engine, width, scheme)
    page = context.new_page()
    visit(page, app.url(path), status)
    return context, page


PAGES = [
    ("step-provider", lambda b, a, w, s: open_step(b, a, "provider", w, s)),
    ("step-administrator", lambda b, a, w, s: open_step(b, a, "administrator", w, s)),
    ("step-escrow", lambda b, a, w, s: open_step(b, a, "escrow", w, s)),
    ("step-timezone", lambda b, a, w, s: open_step(b, a, "timezone", w, s)),
    ("step-finish", lambda b, a, w, s: open_step(b, a, "finish", w, s)),
    ("code-no-longer-works", open_replaced),
    ("enter-code", lambda b, a, w, s: open_plain(b, a, "/setup/", w, s)),
    ("left", lambda b, a, w, s: open_plain(b, a, "/setup/left/", w, s)),
    ("unfinished", lambda b, a, w, s: open_plain(b, a, "/runs/", w, s)),
]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1440, 320])
@pytest.mark.parametrize("name, opener", PAGES, ids=[p[0] for p in PAGES])
def test_setup_pages_have_no_axe_violations(
    browser_engine, app, axe_source, with_key, name, opener, width, scheme
):
    """Each wizard step and setup page, at 1440 and 320 px, light and dark,
    passes axe with no sideways scroll."""
    context, page = opener(browser_engine, app, width, scheme)
    try:
        assert page.locator("main").is_visible()
        expect(page.locator("#sidebar")).to_have_count(0)
        expect(page.locator(".wizard-top")).to_be_visible()
        assert no_sideways_scroll(page)
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


@pytest.mark.parametrize("width", [1440, 320])
def test_refused_states_have_no_axe_violations(browser_engine, app, axe_source, width):
    """A refused step (marks and summary) and a refused code pass axe."""
    context = new_context(browser_engine, width)
    try:
        page = context.new_page()
        visit(page, claimed(context, app, "provider"))
        page.locator("#w-client-id").fill("")
        page.locator("[data-next]").click()
        page.wait_for_load_state()
        expect(page.locator("[data-error-summary]")).to_be_visible()
        assert axe_violations(page, axe_source) == []
        other = context.new_page()
        visit(other, app.url("/setup/left/"))
        assert axe_violations(other, axe_source) == []
    finally:
        context.close()


# --- the stepper (UI-R-040) ----------------------------------------------------


def test_the_step_list_is_beside_the_form_wide_and_collapsed_narrow(
    browser_engine, app
):
    """At 64rem and wider the step list is beside the form; below, it is a
    closed "All steps" disclosure that opens to the same list."""
    context = new_context(browser_engine, 1440)
    try:
        page = context.new_page()
        visit(page, claimed(context, app, "administrator"))
        wide = page.locator(".wizard-steps-wide")
        narrow = page.locator(".wizard-steps-narrow")
        expect(wide).to_be_visible()
        expect(narrow).to_be_hidden()
        form = page.locator("[data-wizard-form]").bounding_box()
        assert wide.bounding_box()["x"] + wide.bounding_box()["width"] <= form["x"]
        page.set_viewport_size({"width": 1000, "height": 900})  # below 64rem
        expect(wide).to_be_hidden()
        expect(narrow).to_be_visible()
        expect(narrow).not_to_have_attribute("open", "")
        expect(narrow.locator("summary")).to_contain_text("1 of 5 completed")
        narrow.locator("summary").click()
        items = narrow.locator(".wizard-steplist li")
        expect(items).to_have_count(5)
        expect(items.nth(0)).to_contain_text("Done")
        expect(items.nth(1)).to_contain_text("Current step")
        expect(items.nth(2)).to_contain_text("Opens after step 2")
    finally:
        context.close()


def test_a_step_that_cannot_open_is_unavailable_with_its_reason(page, app):
    """A locked step's segment does nothing and shows why when selected."""
    visit(page, claimed(page.context, app, "administrator"))
    locked = page.locator(".stepbar-seg").nth(3)
    expect(locked).to_have_attribute("aria-disabled", "true")
    locked.click(force=True)  # aria-disabled: Playwright waits otherwise
    assert page.url.endswith("/setup/administrator/")
    tip = page.locator(".stepbar li").nth(3).locator(".stepbar-tip")
    expect(tip).to_be_visible()
    expect(tip).to_have_text("Time zone and ParishSoft: opens after step 2")


def test_the_primary_says_save_once_the_step_changes(page, app):
    """UI-R-040: "Continue to …" while unchanged, "Save and continue" once
    changed, and back again when the change is undone; one cell, so the
    button keeps its size (UI-R-011)."""
    visit(page, claimed(page.context, app, "administrator"))
    button = page.locator("[data-next]")
    expect(button).to_have_accessible_name("Continue to Save the master key")
    size = button.bounding_box()
    field = page.locator("#w-admin")
    field.fill("someone@example.org")
    expect(button).to_have_accessible_name("Save and continue")
    assert button.bounding_box() == size
    field.fill("")
    expect(button).to_have_accessible_name("Continue to Save the master key")


@pytest.mark.parametrize("viewport", [WIDE, NARROW], ids=["1440", "320"])
def test_back_with_unsaved_changes_asks_first(page, app, viewport):
    """Back never saves; with changes it asks. Stay keeps the edits and
    puts focus back on Back; Discard goes back without saving."""
    page.set_viewport_size(viewport)
    visit(page, claimed(page.context, app, "escrow"))
    page.goto(app.url("/setup/administrator/"))
    field = page.locator("#w-admin")
    field.fill("typed@example.org")
    back = page.get_by_role("link", name="Back")
    back.click()
    dialog = page.locator("[data-discard-dialog]")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading")).to_have_text(
        "Discard your changes and go back?"
    )
    expect(dialog).to_contain_text("Your changes to First administrator are not saved.")
    dialog.get_by_role("button", name="Stay").click()
    expect(dialog).to_be_hidden()
    expect(back).to_be_focused()
    expect(field).to_have_value("typed@example.org")
    back.click()
    dialog.get_by_role("button", name="Discard and go back").click()
    page.wait_for_url(app.url("/setup/provider/"))
    page.goto(app.url("/setup/administrator/"))
    expect(page.locator("#w-admin")).to_have_value("pat.rivera@example.org")


def test_leave_setup_with_changes_asks_then_leaves(page, app):
    """Leave setup is explicit, asks about changes, and lands on a page
    that says saved steps are kept."""
    visit(page, claimed(page.context, app, "administrator"))
    page.locator("#w-admin").fill("typed@example.org")
    page.get_by_role("link", name="Leave setup").click()
    dialog = page.locator("[data-discard-dialog]")
    expect(dialog.get_by_role("heading")).to_have_text(
        "Discard your changes and leave setup?"
    )
    dialog.get_by_role("button", name="Discard and leave").click()
    page.wait_for_url(app.url("/setup/left/"))
    expect(page.locator("main h1")).to_have_text("You left setup")
    expect(page.locator("main")).to_contain_text("To carry on from First administrator")


def test_leaving_without_changes_does_not_ask(page, app):
    """With nothing changed, Back and the step links just go."""
    visit(page, claimed(page.context, app, "administrator"))
    page.get_by_role("link", name="Back").click()
    page.wait_for_url(app.url("/setup/provider/"))
    expect(page.locator("[data-discard-dialog]")).to_be_hidden()


def test_saving_is_busy_and_locks_the_ways_off(page, app):
    """UI-R-023 and UI-R-010: the pressed primary is busy with "Saving…",
    and Back, the step links and Leave setup are unavailable meanwhile."""
    visit(page, claimed(page.context, app, "administrator"))
    page.evaluate(HOLD_SUBMIT)
    button = page.locator("[data-next]")
    button.click()
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#wizard-status")).to_have_text("Saving…")
    expect(page.locator("#wizard-status .spinner")).to_have_count(1)
    expect(page.get_by_role("link", name="Back")).to_have_attribute(
        "aria-disabled", "true"
    )
    expect(page.locator("[data-leave]")).to_have_attribute("aria-disabled", "true")
    # sync.js's quiet reason: no words and no line of their own (the
    # primary says "Saving…"), the locked steps the server drew left as
    # they are.
    expect(page.locator("[data-leave]")).to_have_attribute("data-unavailable", "quiet")
    assert (
        page.evaluate("document.querySelectorAll('[id^=unavailable-reason-]').length")
        == 0
    )


def test_a_save_is_native_and_the_page_back_from_the_cache_is_usable(page, app):
    """The wizard's save is a native submission, never in place, so no
    request of sync.js's is out when the page comes back and nothing says
    it didn't finish: wizard.js's own pageshow makes the page usable
    again, its ways off available, the locked steps still locked."""
    visit(page, claimed(page.context, app, "administrator"))
    assert (
        page.evaluate(
            "document.querySelector('form[data-wizard-form]').hasAttribute('data-inplace')"
        )
        is False
    )
    locked = page.locator('[data-step-link][aria-disabled="true"]').count()
    page.evaluate(HOLD_SUBMIT)
    page.locator("[data-next]").click()
    expect(page.locator("[data-leave]")).to_have_attribute("aria-disabled", "true")
    page.evaluate(PAGESHOW)
    expect(page.locator("[data-leave]")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("[data-leave]")).not_to_have_attribute(
        "data-unavailable", "quiet"
    )
    expect(page.locator("[data-next]")).not_to_have_attribute("aria-busy", "true")
    assert page.locator('[data-step-link][aria-disabled="true"]').count() == locked
    assert LOST not in page.locator("body").inner_text()


# --- fields (UI-R-014, UI-R-015, UI-R-017) -------------------------------------


def test_a_refused_step_focuses_its_summary_and_clears_marks(page, app):
    """UI-R-015: the summary takes focus and links to the field; editing
    the field clears its mark and greys its entry out in place."""
    visit(page, claimed(page.context, app, "provider"))
    page.locator("#w-client-id").fill("")
    page.locator("[data-next]").click()
    page.wait_for_url(app.url("/setup/provider/"))
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    field = page.locator("#w-client-id")
    expect(field).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#w-client-id-error")).to_contain_text("Enter the client ID")
    top = "el => el.getBoundingClientRect().top + window.scrollY"
    before = (summary.evaluate(top), field.evaluate(top))
    field.fill("x")
    expect(field).not_to_have_attribute("aria-invalid", "true")
    expect(page.locator("#w-client-id-error")).to_have_text("")
    expect(summary.locator("li").first).to_have_class("is-cleared")
    assert (summary.evaluate(top), field.evaluate(top)) == before


def test_only_the_chosen_providers_fields_show(page, app):
    """UI-R-014: Entra shows the tenant field and its own labels and
    redirect address; Google hides and disables the tenant field."""
    visit(page, claimed(page.context, app, "provider"))
    tenant = page.locator("#w-tenant")
    redirect = page.locator("#w-redirect")
    expect(tenant).to_be_hidden()
    expect(tenant).to_be_disabled()
    expect(redirect).to_have_value(app.url("/sign-in/google/callback/"))
    page.locator("label", has_text="Microsoft Entra").click()
    expect(tenant).to_be_visible()
    expect(tenant).to_be_enabled()
    expect(page.get_by_label("Application (client) ID")).to_be_visible()
    expect(redirect).to_have_value(app.url("/sign-in/entra/callback/"))
    page.locator("label", has_text="Google").click()
    expect(tenant).to_be_disabled()


def test_the_secret_shows_and_masks_again(page, app):
    """UI-R-017: Show/Hide toggles the field; it is masked again on submit."""
    visit(page, claimed(page.context, app, "provider"))
    secret = page.locator("#w-secret")
    expect(secret).to_have_attribute("type", "password")
    expect(secret).to_have_value("")
    secret.fill("typed-secret")
    toggle = page.locator('[data-reveal="w-secret"]')
    toggle.click()
    expect(secret).to_have_attribute("type", "text")
    expect(toggle).to_have_accessible_name("Hide client secret")
    page.evaluate(HOLD_SUBMIT)
    page.locator("[data-next]").click()
    expect(secret).to_have_attribute("type", "password")


def test_the_master_key_step_waits_for_its_tickbox(page, app, with_key):
    """Continue is unavailable, with the reason beside it, until "I saved
    the key in our password manager" is ticked; the key is never shown."""
    visit(page, claimed(page.context, app, "escrow"))
    button = page.locator("[data-next]")
    status = page.locator("#wizard-status")
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(status).to_have_text(
        "Tick “I saved the key in our password manager” to continue."
    )
    button.click(force=True)  # aria-disabled: Playwright waits otherwise
    assert page.url.endswith("/setup/escrow/")
    page.get_by_label("I saved the key in our password manager").check()
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(status).to_have_text("")
    expect(page.locator(".wizard-keybox")).to_contain_text(KEY.path)
    expect(page.locator(".wizard-keybox")).to_contain_text(KEY.fingerprint)
    button.click()
    page.wait_for_url(app.url("/setup/timezone/"))


def test_the_key_step_follows_a_tickbox_refilled_as_the_page_shows(page, app, with_key):
    """The box that the browser ticks or clears without an event on Back:
    Continue follows it both ways, and so do its words."""
    visit(page, claimed(page.context, app, "escrow"))
    button = page.locator("[data-next]")
    save = page.locator('[data-next] [data-label="save"]')
    expect(button).to_have_attribute("aria-disabled", "true")
    refill(page, "#w-key-saved", True)
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(save).not_to_have_attribute("data-inactive", "")
    refill(page, "#w-key-saved", False)
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#wizard-status")).to_contain_text("to continue.")
    expect(save).to_have_attribute("data-inactive", "")


def test_the_key_step_follows_a_box_ticked_before_its_script(page, app, with_key):
    """The box ticked while the page's script is still on its way: Continue
    is available once the script runs."""
    url = claimed(page.context, app, "escrow")
    held = []
    page.route("**/wizard*.js*", lambda route: held.append(route))
    page.goto(url, wait_until="commit")
    page.locator("#w-key-saved").check()
    until(page, lambda: held)
    held[0].continue_()
    page.wait_for_load_state("load")  # no script has run before
    expect(page.locator("[data-next]")).not_to_have_attribute("aria-disabled", "true")


def test_without_a_usable_key_the_step_stays_shut(page, app, monkeypatch):
    """No key, so no box: as the page shows, Continue keeps the server's own
    reason."""
    url = claimed(page.context, app, "escrow")
    monkeypatch.setattr(secrets, "escrow_keys", lambda: [])
    visit(page, url)
    page.evaluate(PAGESHOW)
    expect(page.locator("#w-key-saved")).to_have_count(0)
    expect(page.locator("[data-next]")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#wizard-status")).to_have_text(
        "Fix the master key problem above to continue."
    )


def test_a_provider_refilled_as_the_page_shows_has_its_own_fields(page, app):
    """Microsoft Entra's radio that the browser restores without an event:
    its fields show and are sent (UI-R-014), and the button says that it
    saves (UI-R-040)."""
    visit(page, claimed(page.context, app, "provider"))
    expect(page.locator("#w-tenant")).to_be_hidden()
    refill(page, "#w-kind-entra", True)
    expect(page.locator("#w-tenant")).to_be_editable()
    expect(page.locator('[data-next] [data-label="save"]')).not_to_have_attribute(
        "data-inactive", ""
    )


def test_coming_back_to_a_discarded_step_names_what_continue_does(page, app):
    """Left with a change that was discarded, and come back to, the step
    shows what is saved in every engine (UI-R-027), so the button says
    "Continue"."""
    visit(page, claimed(page.context, app, "timezone"))
    select = page.locator("select[name=timezone]")
    saved = select.input_value()
    other = "Pacific/Honolulu"
    assert saved != other
    select.select_option(other)
    page.get_by_role("link", name="Leave setup").click()
    page.get_by_role("button", name="Discard and leave").click()
    page.wait_for_url(app.url("/setup/left/"))
    page.go_back()
    expect(page).to_have_url(app.url("/setup/timezone/"))
    page.wait_for_timeout(200)  # a browser would fill it in after the load
    expect(select).to_have_value(saved)
    save = page.locator('[data-next] [data-label="save"]')
    expect(save).to_have_attribute("data-inactive", "")


def test_the_time_zone_starts_as_the_browsers_own(browser_engine, app):
    """Until a zone is saved, the select starts as the browser's zone and
    says so; that is not an edit, so the primary still says Continue."""
    context = new_context(browser_engine, 1440, timezone_id="America/Denver")
    try:
        page = context.new_page()
        visit(page, claimed(context, app, "timezone"))
        expect(page.locator("#w-tz")).to_have_value("America/Denver")
        expect(page.locator("[data-tz-detected]")).to_have_text(
            "Filled in from this browser's time zone."
        )
        expect(page.locator("[data-next]")).to_have_accessible_name(
            "Continue to Review and finish"
        )
    finally:
        context.close()


def test_the_whole_wizard_finishes_and_offers_sign_in(page, app):
    """Through every step in the browser to "Setup is finished"."""
    tokens_code = tokens.issue(SETUP)
    visit(page, app.url("/setup/"))
    page.get_by_label("Setup code").fill(tokens_code)
    page.get_by_role("button", name="Continue").click()
    page.wait_for_url(app.url("/setup/provider/"))
    page.get_by_label("Client ID").fill("client-id.apps.googleusercontent.com")
    page.locator("#w-secret").fill("client-secret-value")
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_url(app.url("/setup/administrator/"))
    page.locator("#w-admin").fill("pat.rivera@example.org")
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_url(app.url("/setup/escrow/"))
    # The test keyring's key is shown; the primary waits for the tickbox,
    # and once ticked the step has a change to save (UI-R-040).
    page.get_by_label("I saved the key in our password manager").check()
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_url(app.url("/setup/timezone/"))
    page.locator("#w-tz").select_option("America/Chicago")
    page.get_by_role("button", name="Save and continue").click()
    page.wait_for_url(app.url("/setup/finish/"))
    expect(page.locator(".wizard-review")).to_contain_text("pat.rivera@example.org")
    page.get_by_role("button", name="Finish setup").click()
    page.wait_for_url(app.url("/setup/"))
    expect(page.locator("main h1")).to_have_text("Setup is finished")
    expect(page.get_by_role("link", name="Sign in with Google")).to_be_visible()


def test_a_refused_entra_step_links_to_a_visible_tenant(page, app):
    """A refused Entra submission comes back as Entra, with the client ID
    kept and the tenant field shown, so the summary's link focuses a
    visible field (UI-R-015)."""
    visit(page, claimed(page.context, app, "provider"))
    page.locator("label", has_text="Microsoft Entra").click()
    page.locator("#w-client-id").fill("typed-client")
    page.locator("#w-tenant").fill("not-a-tenant")
    page.locator("#w-secret").fill("client-secret-value")
    page.locator("[data-next]").click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    expect(page.locator("#w-kind-entra")).to_be_checked()
    expect(page.locator("#w-client-id")).to_have_value("typed-client")
    expect(page.locator("#w-secret")).to_have_value("")
    # Unsaved: the primary offers to save, not just to continue.
    expect(page.locator("[data-next]")).to_have_accessible_name("Save and continue")
    summary.get_by_role("link").click()
    tenant = page.locator("#w-tenant")
    expect(tenant).to_be_visible()
    expect(tenant).to_be_focused()
    expect(tenant).to_have_value("not-a-tenant")
    expect(tenant).to_have_attribute("aria-invalid", "true")


def test_a_new_code_keeps_the_saved_zone_over_the_browsers(browser_engine, app):
    """A zone saved under an earlier code is shown under a new one; the
    browser's own zone does not replace it."""
    first = WizardClient()
    first.post("/setup/", {"code": tokens.issue(SETUP)})
    for name in STEPS[:4]:
        first.post(f"/setup/{name}/", POSTS[name])  # saves America/Chicago
    context = new_context(browser_engine, 1440, timezone_id="America/Denver")
    try:
        page = context.new_page()
        visit(page, claimed(context, app, "timezone"))
        expect(page.locator("#w-tz")).to_have_value("America/Chicago")
        expect(page.locator("[data-tz-detected]")).to_have_text("")
        expect(page.locator("[data-next]")).to_have_accessible_name(
            "Continue to Review and finish"
        )
    finally:
        context.close()


def test_an_update_ending_unlocks_a_setup_step_in_place(page, app, settings, tmp_path):
    """UI-R-012, UI-R-013: a setup step opened while an update installs is
    locked with the update's reason; when the update ends, the shared watch
    (the setup pages' own passive read) unlocks Continue without a reload."""
    url = claimed(page.context, app, "administrator")
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    reads = []
    page.on(
        "request",
        lambda r: reads.append(r) if r.url.endswith("/setup/state") else None,
    )
    page.clock.install()
    visit(page, url)
    page.evaluate("window.__loaded = true")
    button = page.locator("[data-next]")
    expect(page.locator(".maintenance-notice")).to_be_visible()
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#wizard-status")).to_contain_text("Changes are paused")
    settings.SYNC_MAINTENANCE_FILE.unlink()
    page.clock.run_for(10_000)
    expect(page.locator(".maintenance-notice")).to_have_count(0)
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#wizard-status")).to_have_text("")
    assert reads and all(r.headers.get("x-parishkit-read") == "passive" for r in reads)
    assert page.evaluate("window.__loaded") is True  # no reload


# --- the step bar fits any number of steps --------------------------------------


def claimed_recovery(context, app):
    """Give ``context`` a host recovery code's claim after setup finished
    (it walks the provider step and the review only); return its first
    step's address."""
    CoreSettings.load().finish_setup()
    client = WizardClient()
    assert client.post("/setup/", {"code": tokens.issue(IDENTITY)}).status_code == 302
    cookie = client.cookies[django_settings.SESSION_COOKIE_NAME]
    context.add_cookies(
        [{"name": cookie.key, "value": cookie.value, "url": app.origin}]
    )
    return app.url("/setup/provider/")


@pytest.mark.parametrize("scope", ["recovery", "first-run"])
def test_the_step_bar_spans_the_width_and_keeps_its_tips_on_screen(
    browser_engine, app, scope
):
    """However many steps the code walks (two for a recovery code after
    setup, five for first-run), the bar's segments share its full width,
    and at 320 px every segment's tip stays inside the window."""
    context = new_context(browser_engine, 320)
    try:
        page = context.new_page()
        if scope == "recovery":
            url, count = claimed_recovery(context, app), 2
        else:
            url, count = claimed(context, app, "provider"), 5
        visit(page, url)
        bar = page.locator(".stepbar").bounding_box()
        items = page.locator(".stepbar li")
        expect(items).to_have_count(count)
        first, last = items.first.bounding_box(), items.last.bounding_box()
        assert abs(first["x"] - bar["x"]) < 1
        assert abs(last["x"] + last["width"] - (bar["x"] + bar["width"])) < 1
        for n in range(count):
            item = items.nth(n)
            assert abs(item.bounding_box()["width"] - first["width"]) < 1
            item.hover()
            tip = item.locator(".stepbar-tip")
            expect(tip).to_be_visible()
            box = tip.bounding_box()
            assert box["x"] >= 0, (n, box)
            assert box["x"] + box["width"] <= 320, (n, box)
        assert no_sideways_scroll(page)
    finally:
        context.close()


# --- the setup code is sent once (UI-R-010, UI-R-023) -----------------------------


def test_the_setup_code_form_sends_once_and_recovers_from_the_cache(page, app):
    """A double click and a repeated Enter send the single-use code once;
    the button is busy with "Checking…" meanwhile. Restored from the
    back/forward cache, the button works again."""
    visit(page, app.url("/setup/"))
    page.evaluate(COUNT_SUBMITS)
    page.get_by_label("Setup code").fill(tokens.issue(SETUP))
    button = page.get_by_role("button", name="Continue")
    button.click()
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#w-code-status")).to_have_text("Checking…")
    expect(page.locator("#w-code-status .spinner")).to_have_count(1)
    button.click(force=True)  # aria-disabled: Playwright waits otherwise
    page.get_by_label("Setup code").press("Enter")
    assert page.evaluate("window.__sent") == 1
    page.evaluate(RESTORE)
    expect(button).not_to_have_attribute("aria-busy", "true")
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#w-code-status")).to_have_text("")
    button.click()
    assert page.evaluate("window.__sent") == 2


# --- out of date: another tab saved the step (UI-R-004) ---------------------------


def test_a_step_saved_in_another_tab_is_refused_as_out_of_date(page, app):
    """Two tabs share the claim. The second saves the first administrator;
    the first tab's older form is then refused with a focused "out of date"
    warning, its typed address kept; "See the saved version" asks first and
    then shows the other tab's address."""
    url = claimed(page.context, app, "escrow")
    visit(page, app.url("/setup/administrator/"))
    other = page.context.new_page()
    visit(other, app.url("/setup/administrator/"))
    other.locator("#w-admin").fill("tab-b@example.org")
    other.locator("[data-next]").click()
    other.wait_for_url(url)
    page.locator("#w-admin").fill("tab-a@example.org")
    page.locator("[data-next]").click()
    notice = page.locator("[data-stale-notice]")
    expect(notice).to_be_focused()
    expect(notice.locator(".notice-title")).to_have_text("This page is out of date")
    expect(notice).to_have_class("notice notice-warning")
    expect(notice.locator("use")).to_have_attribute("href", re.compile("#i-warning$"))
    assert page.url == app.url("/setup/administrator/")
    expect(page.locator("#w-admin")).to_have_value("tab-a@example.org")
    expect(page.locator("[data-next]")).to_have_accessible_name("Save and continue")
    notice.get_by_role("link", name="See the saved version").click()
    dialog = page.locator("[data-discard-dialog]")
    expect(dialog.get_by_role("heading")).to_have_text(
        "Discard your changes and see the saved version?"
    )
    dialog.get_by_role("button", name="Discard and see the saved version").click()
    expect(page.locator("[data-stale-notice]")).to_have_count(0)
    expect(page.locator("#w-admin")).to_have_value("tab-b@example.org")
