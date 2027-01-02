"""The Credentials page in a browser, and its states under axe.

#2213 slice 5a; Sync UI spec "Credentials" and "The in-place helper".
Rules: UI-R-010 (in place), UI-R-004 (out of date), UI-R-018 (times in the
browser's zone), UI-R-030 (no sideways page scroll), UI-R-032 (dialogs),
UI-A-002 (axe) and UI-A-005 (focus).
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import expect

from parishkit.sync import audit
from parishkit.sync.secrets import credentials, keyring, slots

from ..fake_module.slots import PATHS
from .conftest import (
    ENGINES,
    LOST,
    PAGESHOW,
    axe_violations,
    back_from_cache,
    visit,
    where,
)
from .test_axe import SCHEMES, WIDTHS
from .test_settings_browser import hold_posts

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

MARK = "document.querySelector('.page-header h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('.page-header h1').dataset.mark"
ME = "admin@example.org"
OPENER = "#bind-core--parishsoft"
DIALOG = "#bind-dialog-core--parishsoft"
# A key ID later than the fixture key's, so an added key sorts newest.
LATER = datetime(2099, 1, 1, tzinfo=UTC)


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


def api_key(label, key):
    """Store an API key credential; return its name."""
    name, errors = credentials.save("api_key", {"key": key}, label=label, actor=ME)
    assert errors == {}
    return name


@pytest.fixture
def stored(settings):
    """The made-up slot modules, and two API keys, the first in the core slot."""
    settings.SYNC_MODULES = PATHS
    first = api_key("Key one", "ps-api-key-1111aaaa")
    second = api_key("Key two", "ps-api-key-2222bbbb")
    slots.bind("core", "parishsoft", first, actor=ME)
    return first, second


def test_the_dialog_opens_and_escape_returns_to_the_row(page, app, stored):
    """UI-R-032, UI-A-005: the row's button opens its dialog; Escape closes
    it with nothing sent, the choice put back and focus on the button."""
    posts = record(page, "POST", "/credentials/bind/")
    visit(page, app.url("/credentials/"))
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading")).to_have_text(
        "Change credential for parishsoft"
    )
    dialog.get_by_label("Key two").check()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator(OPENER)).to_be_focused()
    page.locator(OPENER).click()
    expect(dialog.get_by_label("Key one")).to_be_checked()
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(page.locator(OPENER)).to_be_focused()
    page.wait_for_timeout(300)
    assert posts == []


def test_save_binds_the_slot_in_place(page, app, stored):
    """UI-R-010: one request; the Slots region and the Stored credentials
    table are swapped, the outcome is on the Slots line, focus is back on
    the row's button, and the page did not reload."""
    _first, second = stored
    posts = record(page, "POST", "/credentials/bind/")
    visit(page, app.url("/credentials/"))
    page.evaluate(MARK)
    page.locator(OPENER).click()
    page.locator(DIALOG).get_by_label("Key two").check()
    page.locator(DIALOG).get_by_role("button", name="Save").click()
    expect(page.locator("#slots-status")).to_have_text(
        "Saved. The slot parishsoft uses “Key two” now."
    )
    expect(page.locator(DIALOG)).to_be_hidden()
    expect(page.locator(OPENER)).to_be_focused()
    expect(page.locator("#slots-table tr", has_text="parishsoft")).to_contain_text(
        "Key two"
    )
    expect(
        page.locator("#stored-table tr", has_text="Key two").locator(".cell-sub").first
    ).to_have_text("Slot parishsoft")
    expect(page.locator("template")).to_have_count(0)
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1
    assert posts[0].headers.get("x-parishkit-region") == "slots-region"
    assert slots.bindings() == {("core", "parishsoft"): second}


def test_a_stale_save_keeps_the_choice_for_a_second_save(page, app, stored):
    """UI-R-004: the binding changes underneath the open dialog. Save is
    refused (409) and nothing is saved; the dialog stays open over the
    current slots with the choice kept, its notice (focused) says what the
    slot holds now, and Save again applies the choice, with no reload."""
    _first, second = stored
    posts = record(page, "POST", "/credentials/bind/")
    visit(page, app.url("/credentials/"))
    page.evaluate(MARK)
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    dialog.get_by_label("Key two").check()
    slots.unbind("core", "parishsoft", actor="other@example.org")
    dialog.get_by_role("button", name="Save").click()
    summary = dialog.locator(".error-summary")
    expect(summary).to_contain_text("This page is out of date")
    expect(summary).to_contain_text("The slot parishsoft has no credential now.")
    expect(summary).to_be_focused()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Key two")).to_be_checked()
    expect(dialog.locator(".cred-dialog-status")).to_have_text(
        "Not saved: this page is out of date."
    )
    # Behind the dialog, the table is current already.
    expect(page.locator("#slots-table tr", has_text="parishsoft")).to_contain_text(
        "None"
    )
    assert slots.bindings() == {}

    dialog.get_by_role("button", name="Save").click()
    expect(page.locator("#slots-status")).to_have_text(
        "Saved. The slot parishsoft uses “Key two” now."
    )
    expect(dialog).to_be_hidden()
    expect(page.locator(OPENER)).to_be_focused()
    assert slots.bindings() == {("core", "parishsoft"): second}
    assert [post.response().status for post in posts] == [409, 200]
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("close", ["Cancel", "Escape"])
def test_closing_an_out_of_date_reopen_discards_the_kept_choice(
    page, app, stored, close
):
    """UI-R-004: after a 409 brings the dialog back with the choice kept,
    Cancel or Escape discards that choice: reopened from its row, the
    dialog shows the current binding, with no out-of-date notice or
    outcome left in it, and nothing was saved."""
    _first, second = stored
    posts = record(page, "POST", "/credentials/bind/")
    visit(page, app.url("/credentials/"))
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    dialog.locator(f'input[value="{second}"]').check()
    slots.unbind("core", "parishsoft", actor="other@example.org")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog.locator(".cred-dialog-notice")).to_be_focused()
    expect(dialog.locator(f'input[value="{second}"]')).to_be_checked()
    if close == "Cancel":
        dialog.get_by_role("button", name="Cancel").click()
    else:
        page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator(OPENER)).to_be_focused()

    page.locator(OPENER).click()
    expect(dialog).to_be_visible()
    expect(dialog.locator('input[value=""]')).to_be_checked()
    expect(dialog.locator(f'input[value="{second}"]')).not_to_be_checked()
    expect(dialog.locator(".cred-dialog-notice")).to_have_count(0)
    expect(dialog.locator(".cred-dialog-status")).to_have_text("")
    assert slots.bindings() == {}
    assert [post.response().status for post in posts] == [409]


def test_the_choices_hold_while_save_is_out(page, app, stored):
    """UI-R-010: while Save's request is out, the dialog's choices cannot
    change (a choice made then would be neither sent nor kept); they are
    given back whatever the answer, here no answer at all, and the next
    Save binds exactly what it sent."""
    first, second = stored
    visit(page, app.url("/credentials/"))
    held = hold_posts(page, "/credentials/bind/")
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    one = dialog.locator(f'input[value="{first}"]')
    two = dialog.locator(f'input[value="{second}"]')
    empty = dialog.locator('input[value=""]')
    two.check()
    save = dialog.get_by_role("button", name="Save")
    save.click()
    expect(save).to_have_attribute("aria-busy", "true")
    expect(one).to_have_js_property("inert", True)
    dialog.locator("label", has_text="Key one").click(force=True)
    expect(two).to_be_checked()
    assert len(held) == 1
    held[0].abort()
    expect(dialog.locator(".cred-dialog-status")).to_contain_text(
        "The server didn't answer."
    )
    expect(one).to_have_js_property("inert", False)
    expect(two).to_be_checked()

    empty.check()
    save.click()
    expect(two).to_have_js_property("inert", True)
    dialog.locator("label", has_text="Key two").click(force=True)
    expect(empty).to_be_checked()
    held[1].continue_()
    expect(page.locator("#slots-status")).to_have_text(
        "Saved. The slot parishsoft has no credential now."
    )
    expect(dialog).to_be_hidden()
    assert slots.bindings() == {}


@pytest.mark.parametrize("how", ["mouse", "keyboard"])
def test_a_session_ending_in_the_dialog_offers_sign_in_there(
    page, context, app, stored, how
):
    """The session ends while the dialog is open: Save (401) says so on
    the dialog's own line with the sign-in link, which the keyboard
    reaches (the page's own warning is behind the modal dialog), and the
    dialog stays open with the choice kept. Focus comes back to Save the
    same way whether Save was clicked or pressed with Enter (WebKit left
    the keyboard stuck after a click, until focus really moved back)."""
    first, _second = stored
    visit(page, app.url("/credentials/"))
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    dialog.get_by_label("Key two").check()
    app.expire_session(context)
    save = dialog.get_by_role("button", name="Save")
    if how == "mouse":
        save.click()
    else:
        save.focus()
        page.keyboard.press("Enter")
    line = dialog.locator(".cred-dialog-status")
    expect(line).to_contain_text("Not saved: your session ended.")
    link = line.get_by_role("link", name="Sign in again (opens a new tab)")
    expect(link).to_have_attribute("href", "/sign-in/")
    expect(link).to_have_attribute("target", "_blank")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_label("Key two")).to_be_checked()
    expect(save).to_be_focused()
    # Back from Save: past Cancel to the link, inside the dialog.
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")
    expect(link).to_be_focused()
    assert slots.bindings() == {("core", "parishsoft"): first}


def test_a_linked_slot_takes_focus(page, app, stored):
    """A module page's link (slots.binding_url) lands on its slot's button."""
    visit(page, app.url(slots.binding_url("groups", "google.directory")))
    button = page.locator("#bind-groups--google_2edirectory")
    expect(button).to_be_focused()
    expect(page.locator("tr.cred-row-current")).to_have_attribute(
        "aria-current", "true"
    )


def test_times_show_in_the_browsers_zone(browser_engine, app, stored, monkeypatch):
    """UI-R-018: a UTC time shows in the browser's zone and locale, also in
    a table swapped in place; never labelled UTC."""
    # The page leaves the year out by its own zone's year, which on New Year's
    # Eve begins six hours after UTC's.
    year = datetime.now(ZoneInfo("America/Chicago")).year
    used_at = datetime(year, 6, 15, 17, 30, tzinfo=UTC)
    with monkeypatch.context() as patch:
        # A job reads the core slot at that moment (slots.note_use).
        patch.setattr(slots.timezone, "now", lambda: used_at)
        slots.value_for("core", "parishsoft")
    context = browser_engine.new_context(
        timezone_id="America/Chicago", locale="en-US", reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url("/credentials/"))
        # 17:30 UTC is 12:30 PM in Chicago in June (CDT); this year's date
        # needs no year in a table cell.
        used = page.locator("#stored-table tr", has_text="Key one").locator(
            "time[data-local-time]"
        )
        expect(used.last).to_have_text("Jun 15, 12:30 PM")
        added = page.locator("#keys-region time[data-local-time=full]")
        expect(added).to_contain_text(", 20")
        page.locator(OPENER).click()
        page.locator(DIALOG).get_by_label("No credential").check()
        page.locator(DIALOG).get_by_role("button", name="Save").click()
        expect(page.locator("#slots-status")).to_contain_text("has no credential")
        expect(used.last).to_have_text("Jun 15, 12:30 PM")
        assert "UTC" not in page.locator("main").inner_text()
    finally:
        context.close()


def test_refresh_reads_the_keys_again_in_place(page, app, stored, sync_keyring):
    """Until #2460: Refresh swaps the keys region in place, and the progress
    bar is sized from its values (no style attribute, UI-S-001)."""
    visit(page, app.url("/credentials/"))
    page.evaluate(MARK)
    expect(page.locator("#keys-region")).not_to_contain_text("Re-encrypting")
    new = keyring.create(sync_keyring, LATER)
    api_key("Key three", "ps-api-key-3333cccc")
    audit.record("keyring.reencryption_started", actor="re-encryption", target=new.id)
    page.locator("#keys-refresh").click()
    expect(page.locator("#keys-status")).to_have_text("Updated.")
    expect(page.locator("#keys-region")).to_contain_text("Re-encrypting")
    expect(page.locator("#keys-region")).to_contain_text("1 of 3 credentials")
    width = page.evaluate(
        "document.querySelector('.progress > span').getBoundingClientRect().width"
        " / document.querySelector('.progress').getBoundingClientRect().width"
    )
    assert abs(width - 1 / 3) < 0.02
    expect(page.locator("#keys-refresh")).to_be_focused()
    assert page.evaluate(MARKED) == "kept"


# ---- axe (UI-A-002) and fit (UI-R-030) ------------------------------------------


def show_dialog(page, sync_keyring):
    """A binding dialog, open."""
    page.locator(OPENER).click()
    expect(page.locator(DIALOG)).to_be_visible()


def show_rotation(page, sync_keyring):
    """Re-encryption under way: the badge and the progress bar."""
    new = keyring.create(sync_keyring, LATER)
    api_key("Key three", "ps-api-key-3333cccc")
    audit.record("keyring.reencryption_started", actor="re-encryption", target=new.id)
    page.locator("#keys-refresh").click()
    expect(page.locator("#keys-region .progress")).to_be_visible()


def show_stale(page, sync_keyring):
    """An out-of-date binding save."""
    slots.unbind("core", "parishsoft", actor="other@example.org")
    page.locator(OPENER).click()
    page.locator(DIALOG).get_by_role("button", name="Save").click()
    expect(page.locator("#slots-region .error-summary")).to_be_visible()


STATES = {
    "plain": None,
    "dialog": show_dialog,
    "rotation": show_rotation,
    "out-of-date": show_stale,
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_credentials_states_have_no_axe_violations(
    browser_engine, app, axe_source, stored, sync_keyring, state, width, scheme
):
    """Each state, at each width, in each scheme; no page scrolls sideways
    (a table scrolls only inside its own frame)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url("/credentials/"))
        if STATES[state]:
            STATES[state](page, sync_keyring)
        assert page.evaluate(
            "document.documentElement.scrollWidth"
            " <= document.documentElement.clientWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


def test_a_binding_out_when_the_page_comes_back_says_so_once(page, app, stored):
    """The binding dialog's Save is out when the page comes back: after
    every pageshow listener (sync.js's ends it, and hides any revealed
    value) its line says it didn't finish, once; the dialog stays open
    with its choices available again, focus stays on Save and nothing
    moves."""
    _, second = stored
    visit(page, app.url("/credentials/"))
    held = hold_posts(page, "/credentials/bind/")
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    dialog.locator(f'input[value="{second}"]').check()
    save = dialog.get_by_role("button", name="Save")
    still = [f"{DIALOG} button[type=submit]", f"{DIALOG} [data-dialog-close]"]
    before = where(page, still)
    save.click()
    expect(save).to_have_attribute("aria-busy", "true")
    assert len(held) == 1
    back_from_cache(page, f"{DIALOG} .cred-dialog-status", still, before)
    expect(dialog).to_be_visible()
    expect(save).to_be_focused()
    expect(dialog.locator(f'input[value="{second}"]')).to_have_js_property(
        "inert", False
    )


def test_focus_the_dialogs_hold_took_goes_back_when_the_page_comes_back(
    page, app, stored
):
    """A dialog form's hold on a page with no coordinator (sync.js's own,
    submitInPlace): Save sent while a choice keeps focus (as a script or
    assistive technology presses it) makes the choice inert, so the hold
    took focus; lost to the back/forward cache, focus goes back to that
    choice by sync.js's focus rule (review r9 M2)."""
    _, second = stored
    visit(page, app.url("/credentials/"))
    held = hold_posts(page, "/credentials/bind/")
    page.locator(OPENER).click()
    dialog = page.locator(DIALOG)
    choice = dialog.locator(f'input[value="{second}"]')
    choice.check()
    choice.focus()
    page.evaluate(
        "(id) => document.getElementById(id).querySelector('form')"
        ".requestSubmit(document.getElementById(id).querySelector('[type=submit]'))",
        DIALOG[1:],
    )
    expect(choice).to_have_js_property("inert", True)
    assert len(held) == 1
    expect(page.locator("body")).to_be_focused()
    page.evaluate(PAGESHOW)
    expect(dialog.locator(".cred-dialog-status")).to_contain_text(LOST)
    page.evaluate("() => new Promise((done) => setTimeout(() => setTimeout(done)))")
    expect(choice).to_be_focused()
