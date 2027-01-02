"""The generated module pages in a browser, and their states under axe
(#2216 tasks 2.1 to 2.3, against the fake module).

Sync UI spec, "Configuration form" and "Common states"; UI-R-004, UI-R-010,
UI-R-011, UI-R-013, UI-R-015, UI-R-016, UI-R-032, UI-A-002.
"""

import re

import pytest
from playwright.sync_api import expect

from parishkit.sync.modules import storage, upgrades
from parishkit.sync.modules.views import UPGRADED_RELOAD as RELOAD

from ..revisions import plant_revision, rewrite_revision
from .conftest import ENGINES, axe_violations, refill, visit
from .test_settings_browser import MAINTENANCE, MARK, MARKED, flag, hold_posts, record

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

NAME = "fake-module"
MODULE = f"/modules/{NAME}/"
ADMIN = "admin@example.org"


def add_rule(group="lectors@example.org", **fields):
    """Add a rule through storage; return its id."""
    _, record_id = storage.add_record(
        NAME, "rules", {"group": group, **fields}, actor=ADMIN
    )
    return record_id


def save(**fields):
    """Save module-level fields as someone else would."""
    return storage.save(NAME, fields, actor=ADMIN, base=storage.module_base(NAME))


def history_tab(page):
    """Shows the History tab."""
    page.get_by_role("tab", name="History").click()
    expect(page.locator("#panel-history")).to_be_visible()


# ---- The Modules list and its switch (2.1) ---------------------------------


def test_the_switch_saves_on_change_in_place(page, app):
    """UI-R-016: choosing On saves at once, says so, keeps focus on the
    choice and never reloads (UI-R-010)."""
    visit(page, app.url("/modules/"))
    page.evaluate(MARK)
    posts = record(page, "POST", "/enabled/")
    # The keyboard, not a click: WebKit does not focus a clicked radio, and
    # the point here is that focus survives the region swap.
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    status = page.locator(f"#switch-status-{NAME}")
    expect(status).to_have_text("Saved: Fake module is on.")
    expect(page.locator(f"#switch-{NAME}-on")).to_be_checked()
    expect(page.locator(f"#switch-{NAME}-on")).to_be_focused()
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1
    assert storage.is_enabled(NAME)


def test_the_modules_switch_ends_where_its_page_does(page, app):
    """Beside the title, before and after it is used: its words don't move it."""
    page.set_viewport_size({"width": 1440, "height": 900})
    visit(page, app.url(f"/modules/{NAME}/"))
    header = page.locator(".page-header").bounding_box()
    choices = page.locator(".page-header .segmented")
    before = choices.bounding_box()
    assert before["x"] + before["width"] == pytest.approx(
        header["x"] + header["width"], abs=1
    )
    choices.get_by_text("On", exact=True).click()
    expect(page.locator(f"#switch-status-{NAME}")).to_contain_text("Saved")
    assert choices.bounding_box() == pytest.approx(before, abs=0.5)


# Records, for the status line ``id``, the words each new copy of it held
# when first seen after a swap (window.firstWords): a screen reader may
# not announce words a live region is born with, so a new line's are
# announced again (sync.js's announce), and a line kept is never new.
WATCH_NEW_LINE = """id => {
  window.firstWords = [];
  new MutationObserver(records => {
    records.forEach(record => record.addedNodes.forEach(node => {
      const line = node.nodeType === 1 &&
        (node.id === id ? node : node.querySelector("#" + id));
      if (line) window.firstWords.push(line.textContent.trim());
    }));
  }).observe(document.body, { childList: true, subtree: true });
}"""


def announced(page):
    """What the page's polite announcer says (sync.js's announce)."""
    return page.evaluate(
        "() => { const el = document.getElementById('pk-announcer');"
        " return el ? el.textContent : null; }"
    )


def test_outcomes_on_a_new_status_line_are_announced(page, app):
    """The outcome of a switch and of a save is said on a status line the
    swap just put on the page: the line has it at once, and the page's
    polite announcer says it a moment later, as a screen reader may not
    announce the words a live region is born with; only the outcome,
    never the reason after it on the line (Save's "No changes to save.",
    which is Save's description, not news)."""
    visit(page, app.url("/modules/"))
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(
        "Saved: Fake module is on."
    )
    until(page, lambda: announced(page) == "Saved: Fake module is on.")
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    status = page.locator("#cf-status")
    expect(status).to_contain_text("Saved as revision 2")
    expect(status).to_contain_text("No changes to save.")
    outcome = page.locator("#cf-status-outcome")
    until(page, lambda: announced(page) == outcome.text_content())
    assert "Saved as revision 2" in announced(page)
    assert "No changes to save." not in announced(page)


def test_an_edit_right_after_save_never_brings_old_words_back(page, app):
    """Editing at once after Save's answer makes Save available, its line
    then empty; nothing writes the saved outcome and "No changes to save."
    back afterwards (audit M2: no replay of a line's words)."""
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    status = page.locator("#cf-status")
    expect(status).to_contain_text("Saved as revision 2")
    page.locator("#f-retries").fill("5")
    expect(page.locator("#cf-save")).not_to_have_attribute("aria-disabled", "true")
    expect(status).to_have_text("")
    page.wait_for_timeout(200)
    expect(status).to_have_text("")
    expect(page.locator("#cf-save")).not_to_have_attribute("aria-disabled", "true")


def test_a_refused_switch_goes_back_and_says_why(page, app, monkeypatch):
    """Turning on (by keyboard) while the configuration upgrade still
    fails: the reason on the switch's line, the switch back on Off, and
    focus back on the radio chosen (UI-R-010)."""
    from parishkit.sync.modules.models import ModuleState

    ModuleState.objects.create(module=NAME, upgrade_error="step 2 failed")
    monkeypatch.setattr(upgrades, "attempt", lambda manifest: "step 2 still fails")
    visit(page, app.url("/modules/"))
    expect(page.locator(f"#switch-error-{NAME}")).to_contain_text("step 2 failed")
    on = page.locator(f"#switch-{NAME}-on")
    on.focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_contain_text(
        "its configuration upgrade still fails (step 2 still fails)"
    )
    expect(page.locator(f"#switch-{NAME}-off")).to_be_checked()
    expect(on).to_be_focused()
    assert not storage.is_enabled(NAME)


def failed_upgrade():
    """Config one version behind, with its upgrade's failure recorded (as a
    restart, or another session, would leave it): turning on retries the
    upgrade, which now works."""
    from parishkit.sync.modules.models import ModuleState

    revision = storage.newest(NAME)
    revision.config_version = 2
    rewrite_revision(revision)
    ModuleState.objects.create(module=NAME, upgrade_error="step 2 failed")


def test_a_switch_whose_retry_upgrades_asks_for_a_reload(page, app):
    """The page loaded healthy, with unsaved edits, on History's second
    view; then the upgrade failed elsewhere. Turning on saves the retried
    upgrade: the answer is only the switch (the page is not replaced), its
    line says so with a Reload link to the page as it now is (tab and
    History view kept), and every action is unavailable with that reason
    (UI-R-013) while the edits stay. Reload still asks before discarding
    them, then shows the upgraded page."""
    save(retries=6)
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    field = page.locator("#f-display_name")
    field.fill("Unsaved")
    history_tab(page)
    page.locator("#rev-rows").select_option("50")
    expect(page).to_have_url(re.compile(r"rows=50"))
    here = page.url
    assert "tab=history" in here
    failed_upgrade()
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(f"Turned on. {RELOAD}")
    reload = page.get_by_role("link", name="Reload")
    assert reload.evaluate("a => a.href") == here
    add = page.locator("a[data-cf-action]", has_text="Add rule")
    for action in (page.locator("#cf-save"), page.locator("#revert-1"), add):
        expect(action).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status")).to_have_text(RELOAD)
    expect(page.locator("#rev-reload-reason")).to_have_text(RELOAD)
    line = add.get_attribute("aria-describedby").split()[0]
    expect(page.locator(f"#{line}")).to_have_text(RELOAD)
    expect(field).to_have_value("Unsaved")
    assert page.evaluate(MARKED) == "kept"  # no swap of the page
    # The actions do nothing: Revert opens no dialog, Add goes nowhere.
    page.locator("#revert-1").click(force=True)
    expect(page.locator("#revert-dialog")).to_be_hidden()
    page.get_by_role("tab", name="Settings").click()
    add.click(force=True)
    page.wait_for_timeout(200)
    expect(page).to_have_url(app.url(f"{MODULE}?rows=50"))
    assert reload.evaluate("a => a.href") == page.url  # follows the tab
    history_tab(page)
    here = page.url
    assert reload.evaluate("a => a.href") == here
    assert "tab=history" in here and "rows=50" in here
    reload.click()
    expect(page.locator("#leave-dialog")).to_be_visible()
    page.get_by_role("button", name="Discard changes").click()
    expect(page.locator("#f-display_name")).to_have_value("Example Parish")
    assert page.evaluate(MARKED) is None  # reloaded
    expect(page).to_have_url(here)
    expect(page.locator("#tab-history")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#rev-rows")).to_have_value("50")
    expect(page.locator("#compare-3")).to_be_attached()  # the upgrade
    expect(page.locator(f"#switch-error-{NAME}")).to_have_count(0)
    expect(page.locator("#cf-save")).not_to_have_attribute(
        "data-unavailable", re.compile("reload")
    )
    assert storage.newest(NAME).number == 3


def test_add_and_duplicate_wait_for_the_upgrade(page, app):
    """A module page one version behind: Add is unavailable with the
    reason beside it (UI-R-013) and goes nowhere, and so is a record's
    Duplicate."""
    rule = add_rule()
    revision = storage.newest(NAME)
    revision.config_version = 2
    rewrite_revision(revision)
    visit(page, app.url(MODULE))
    add = page.locator("#ct-add-rules")
    expect(add).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#ct-reason-rules")).to_have_text(storage.NOT_UPGRADED)
    add.click(force=True)
    page.wait_for_timeout(200)
    expect(page).to_have_url(app.url(MODULE))
    visit(page, app.url(f"{MODULE}rules/{rule}/"))
    duplicate = page.locator("#cf-duplicate")
    expect(duplicate).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status")).to_have_text(storage.NOT_UPGRADED)
    duplicate.click(force=True)
    page.wait_for_timeout(200)
    expect(page).to_have_url(app.url(f"{MODULE}rules/{rule}/"))


def test_a_history_page_in_flight_lands_after_the_switch_upgrades(page, app):
    """A page of History out while the switch's retry saves an upgrade:
    the switch calls it off and answers only itself; History is asked
    again, its answer lands where it is shown, and its Revert buttons come
    unavailable with the reason."""
    save(retries=6)
    visit(page, app.url(f"{MODULE}?tab=history"))
    failed_upgrade()
    history = hold_history(page)
    page.locator("#compare-2").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Loading…")
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(f"Turned on. {RELOAD}")
    # The switch called the page of History off; it is asked again.
    until(page, lambda: len(history) == 2)
    history[1].continue_()
    expect(page.locator(".cf-diff-panel")).to_be_visible()
    expect(page.locator("#cf-history-status")).to_have_text(
        "Showing the changes in revision 2."
    )
    expect(page.locator("#revert-1")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#rev-reload-reason")).to_have_text(RELOAD)


def pageshow(page):
    """The page coming back from the back/forward cache, as far as its
    scripts can tell (sync.js reads the barrier again)."""
    page.evaluate(
        "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))"
    )


@pytest.mark.parametrize("where", ["/modules/", MODULE])
def test_the_switch_says_it_is_unavailable_before_anyone_tries(
    page, app, settings, tmp_path, where
):
    """UI-R-013: under the update barrier the choices are marked
    unavailable and the reason is on the switch's line at once; when the
    barrier lifts (or rises again) the switch follows."""
    flag(settings, tmp_path)
    visit(page, app.url(where))
    on, off = (page.locator(f"#switch-{NAME}-{choice}") for choice in ("on", "off"))
    status = page.locator(f"#switch-status-{NAME}")
    for radio in (on, off):
        expect(radio).to_have_attribute("aria-disabled", "true")
    expect(status).to_have_text(MAINTENANCE)
    settings.SYNC_MAINTENANCE_FILE.unlink()
    pageshow(page)
    expect(on).not_to_have_attribute("aria-disabled", "true")
    expect(status).to_have_text("")
    flag(settings, tmp_path)
    pageshow(page)
    expect(off).to_have_attribute("aria-disabled", "true")
    expect(status).to_have_text(MAINTENANCE)


def test_the_switch_is_unavailable_during_an_update(page, app, settings, tmp_path):
    """UI-R-013: choosing anyway (the choice is marked unavailable, so the
    click is forced) sends nothing; the choice stays and the reason shows."""
    flag(settings, tmp_path)
    visit(page, app.url("/modules/"))
    posts = record(page, "POST", "/enabled/")
    page.locator("label").filter(has_text="On").click(force=True)
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(MAINTENANCE)
    expect(page.locator(f"#switch-{NAME}-off")).to_be_checked()
    page.wait_for_timeout(300)
    assert posts == []


def test_the_sidebar_lists_the_module(page, app):
    """The module's page is under Modules in the sidebar, marked current."""
    visit(page, app.url(MODULE))
    link = page.locator("nav.nav a", has_text="Fake module")
    expect(link).to_have_attribute("aria-current", "page")


# ---- The form (2.2) --------------------------------------------------------


def test_save_is_unavailable_until_something_changes(page, app):
    """Save says "No changes to save" until the form changes, and again
    once it is changed back. Preview is available all the while: it also
    shows what a run would do with what is saved."""
    visit(page, app.url(MODULE))
    save_button, preview = page.locator("#cf-save"), page.locator("#cf-preview")
    expect(save_button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status")).to_have_text("No changes to save.")
    expect(preview).not_to_have_attribute("aria-disabled", "true")
    field = page.locator("#f-display_name")
    field.fill("Another Parish")
    expect(save_button).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status")).to_have_text("")
    field.fill("Example Parish")
    expect(save_button).to_have_attribute("aria-disabled", "true")
    expect(preview).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-preview-reason")).to_have_text("")


def test_the_form_saves_in_place(page, app):
    """UI-R-010: one request into cf-region, the outcome on the line, focus
    back on Save, the new revision in History, no reload."""
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    posts = record(page, "POST", MODULE)
    page.locator("#f-display_name").fill("Another Parish")
    page.locator("#f-keywords").fill("one\ntwo")
    page.locator("#f-options--tone").select_option("warm")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text(
        "Saved as revision 2; the next run uses it."
    )
    expect(page.locator("#cf-save")).to_be_focused()
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1
    assert posts[0].headers.get("x-parishkit-region") == "cf-region"
    document = storage.newest(NAME).document
    assert document["display_name"] == "Another Parish"
    assert document["keywords"] == ["one", "two"]
    history_tab(page)
    expect(page.locator("#revert-1")).to_be_visible()


def test_saving_keeps_values_their_inputs_cannot_show(page, app):
    """A save never alters what the person didn't touch: a one-line field
    holding a line break is read-only and kept; a multi-line field whose
    text starts with a line break (and is sent back with CRLF) is kept
    exactly; only the field edited changes."""
    save(display_name="first\nsecond", notes="\nlead\nnext")
    visit(page, app.url(MODULE))
    expect(page.locator("#f-display_name-note")).to_contain_text("more than one line")
    expect(page.locator("#f-notes")).to_have_value("\nlead\nnext")
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision 3")
    document = storage.newest(NAME).document
    assert (document["display_name"], document["notes"], document["retries"]) == (
        "first\nsecond",
        "\nlead\nnext",
        4,
    )


def test_a_stored_choice_that_is_no_option_is_shown_and_kept(page, app):
    """A stored choice that is none of the options is shown, selected, as
    not valid (never the first option in its place), Save waits for a real
    change, and a save of another field keeps it as it is."""
    stored_invalid(tone="loud")
    visit(page, app.url(MODULE))
    tone = page.locator("#f-options--tone")
    expect(tone).to_have_value("loud")
    expect(tone.locator("option:checked")).to_have_text("Loud (not a valid choice)")
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision 3")
    expect(page.locator("#f-options--tone")).to_have_value("loud")
    assert storage.newest(NAME).document["options"]["tone"] == "loud"


def stored_invalid(**options):
    """A newest revision whose options fail today's checks (written as
    config from an older release could be: not through storage)."""
    revision = storage.newest(NAME)
    document = {**revision.document}
    document["options"] = {**document["options"], **options}
    plant_revision(
        module=NAME,
        number=revision.number + 1,
        actor=ADMIN,
        config_version=revision.config_version,
        document=document,
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )


HELD = "el => el.inert || el.closest('[inert]') !== null || el.readOnly"


def test_everything_a_save_replaces_waits_for_it(page, app):
    """While a save is out, every control in the region its answer
    replaces is held (the switch, the tabs, History's rows and Compare),
    so no other request starts that the swap would leave unanswered; then
    the new page works."""
    visit(page, app.url(MODULE))
    held = hold_posts(page, MODULE)
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    controls = (f"#switch-{NAME}-on", "#tab-history", "#rev-rows", "#f-retries")
    for selector in controls:
        assert page.locator(selector).evaluate(HELD), selector
    held[0].continue_()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision 2")
    for selector in controls:
        assert not page.locator(selector).evaluate(HELD), selector


def test_the_switch_holds_what_would_replace_it(page, app):
    """While the switch's request is out, Save and Revert (whose answer
    would replace the switch) wait for it: they are unavailable with the
    reason (one layer: the coordinator's lock, never also inert), and
    Enter in a field sends nothing. Then they work again."""
    save(retries=6)
    visit(page, app.url(MODULE))
    held = hold_posts(page, "/enabled/")
    saves = record(page, "POST", MODULE)
    page.locator("#f-retries").fill("4")
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_contain_text("Saving…")
    for selector in ("#cf-save", "#revert-1"):
        assert waiting_for_change(page, selector), selector
    page.locator("#f-retries").press("Enter")
    page.wait_for_timeout(200)
    assert [post.url for post in saves if "/enabled/" not in post.url] == []
    held[0].continue_()
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(
        "Saved: Fake module is on."
    )
    for selector in ("#cf-save", "#revert-1"):
        assert not page.locator(selector).evaluate(HELD), selector
        assert not waiting_for_change(page, selector), selector
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision 3")
    expect(page.locator(f"#switch-{NAME}-on")).to_be_checked()


def test_a_page_of_history_leaves_save_and_revert_available(page, app):
    """While a page of History is loading, Save and Revert stay available
    (a read never holds a change: one would call it off), and Rows per
    page chosen meanwhile goes at once in its place (the answer would
    replace the select chosen), as chosen."""
    save(retries=6)
    visit(page, app.url(f"{MODULE}?tab=history"))
    held = hold_history(page)
    page.get_by_role("tab", name="Settings").click()
    page.locator("#f-retries").fill("4")  # Save has a change to save
    page.get_by_role("tab", name="History").click()
    page.locator("#compare-2").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Loading…")
    for selector in ("#cf-save", "#revert-1"):
        assert not page.locator(selector).evaluate(HELD), selector
        expect(page.locator(selector)).not_to_have_attribute("aria-disabled", "true")
    page.locator("#rev-rows").select_option("50")
    expect(page.locator("#rev-rows")).to_have_value("50")
    until(page, lambda: len(held) == 2)
    assert "rows=50" in held[1].request.url
    held[1].continue_()
    expect(page.locator("#cf-history-status")).not_to_contain_text("Loading")
    expect(page.locator("#rev-rows")).to_have_value("50")


def until(page, check, timeout=5000):
    """Wait (letting the page run) until ``check()`` is true; fail after
    ``timeout`` ms."""
    for _ in range(timeout // 50):
        if check():
            return
        page.wait_for_timeout(50)
    assert check()


def hold_history(page):
    """Hold every request for History's region (paging, Compare) until the
    test continues it; other requests go through."""
    held = []

    def handler(route):
        """Keep History's request; pass anything else on (to another
        route's handler, if one matches)."""
        if route.request.headers.get("x-parishkit-region") == "history-region":
            held.append(route)
        else:
            route.fallback()

    page.route(f"**{MODULE}**", handler)
    return held


def waiting_for_change(page, selector) -> bool:
    """Whether a change control is unavailable while another change is
    out: marked with the wait reason and aria-disabled, never inert."""
    return page.locator(selector).evaluate(
        """el => el.getAttribute("aria-disabled") === "true"
          && (el.getAttribute("data-unavailable") || "").split(" ").includes("wait")
          && !el.inert && el.closest("[inert]") === null"""
    )


def held_back(page) -> bool:
    """Whether Revert waits for the change out (Save, with nothing to save,
    keeps that reason), neither of them inert."""
    return waiting_for_change(page, "#revert-1") and not page.locator(
        "#cf-save"
    ).evaluate(HELD)


@pytest.mark.parametrize("first", ["history", "switch"])
def test_the_switch_and_a_page_of_history(page, app, first):
    """The switch is a change: it goes at once, a page of History out is
    called off and asked again once the switch is answered, and one asked
    while the switch is out waits for its answer. Save and Revert wait
    only while the switch is out."""
    save(retries=6)
    visit(page, app.url(f"{MODULE}?tab=history"))
    switch = hold_posts(page, "/enabled/")
    history = hold_history(page)
    if first == "history":
        page.locator("#compare-2").click()
        expect(page.locator("#cf-history-status")).to_contain_text("Loading…")
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    if first == "switch":
        page.locator("#compare-2").click()
    page.wait_for_timeout(200)
    assert held_back(page)
    assert len(history) == (1 if first == "history" else 0)
    switch[0].continue_()
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(
        "Saved: Fake module is on."
    )
    wanted = 2 if first == "history" else 1
    until(page, lambda: len(history) == wanted)
    history[-1].continue_()
    expect(page.locator(".cf-diff-panel")).to_be_visible()
    assert not page.locator("#cf-save").evaluate(HELD)
    assert not page.locator("#revert-1").evaluate(HELD)
    assert not held_back(page)
    assert not page.locator("#cf-form").get_attribute("data-unavailable")


# Counts blur events on the control with ``id`` (on the document, so a
# control an answer drew again counts too), from now.
BLURS = """(id) => {
  window.pkBlurs = 0;
  document.addEventListener("blur", (event) => {
    if (event.target.id === id) window.pkBlurs += 1;
  }, true);
}"""


def refuse_posts(page):
    """Answer every POST to the module's page with a server error."""
    page.route(
        f"**{MODULE}",
        lambda route: (
            route.fulfill(status=500, body="Server Error")
            if route.request.method == "POST"
            else route.continue_()
        ),
    )


@pytest.mark.parametrize("outcome", ["refused", "saved"])
def test_after_a_clicked_save_the_keyboard_carries_on_from_it(page, app, outcome):
    """UI-R-010, as sync.js's refocus gives it: after Save clicked with the
    mouse, refused or saved (the page region drawn again), focus is on Save
    and Shift+Tab reaches the field before it. In WebKit focus() on the
    already-active button did nothing and Shift+Tab stayed on Save."""
    visit(page, app.url(MODULE))
    if outcome == "refused":
        refuse_posts(page)
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    words = "couldn't finish" if outcome == "refused" else "Saved as revision"
    expect(page.locator("#cf-status")).to_contain_text(words)
    expect(page.locator("#cf-save")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#f-delivery--type")).to_be_focused()


@pytest.mark.parametrize("how", ["enter", "assistive click"])
def test_a_save_pressed_without_a_pointer_keeps_its_focus(page, app, how):
    """Pressed with Enter, or clicked by assistive technology (no pointer
    press, detail 0), Save is never blurred to put focus back: a blur and
    focus would make a screen reader read it and its outcome again. The
    assistive click follows a mouse click on Save, which must not linger.
    The saves are refused, so Save stays the same element (an answer
    drawing it again would blur it by removing it)."""
    visit(page, app.url(MODULE))
    refuse_posts(page)
    page.locator("#f-retries").fill("4")
    if how == "assistive click":
        page.locator("#cf-save").click()
        expect(page.locator("#cf-status")).to_contain_text("couldn't finish")
        expect(page.locator("#cf-save")).to_be_focused()
    page.locator("#cf-save").focus()
    # Empty the line, so the outcome below is this save's: through sync.js,
    # its one writer (a write of its own would take the line's two parts
    # away, and the outcome would have nowhere to go).
    page.evaluate("window.ParishKitSync.say(document.getElementById('cf-status'), '')")
    page.evaluate(BLURS, "cf-save")
    if how == "enter":
        page.keyboard.press("Enter")
    else:
        page.evaluate("document.getElementById('cf-save').click()")
    expect(page.locator("#cf-status")).to_contain_text("couldn't finish")
    expect(page.locator("#cf-save")).to_be_focused()
    assert page.evaluate("window.pkBlurs") == 0


def test_after_a_clicked_revert_the_keyboard_carries_on_from_history(page, app):
    """A Revert confirmed with the mouse in History: its outcome focuses
    the revision table (its dialog is gone), and Shift+Tab reaches the
    control before it."""
    save(retries=6)
    visit(page, app.url(f"{MODULE}?tab=history"))
    page.locator("#revert-1").click()
    page.locator("#revert-go").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Reverted to revision 1")
    expect(page.locator("#history-table")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#tab-history")).to_be_focused()


def test_a_page_of_history_read_again_keeps_reverts_outcome(page, app):
    """Compare out when Revert's dialog opens is called off and read again
    once Revert is answered; it lands, but says nothing on History's
    line, where Revert's newer outcome stays."""
    save(retries=6)
    visit(page, app.url(f"{MODULE}?tab=history"))
    history = hold_history(page)
    page.locator("#compare-2").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Loading…")
    page.locator("#revert-1").click()
    page.locator("#revert-go").click()
    line = page.locator("#cf-history-status")
    expect(line).to_contain_text("Reverted to revision 1")
    until(page, lambda: len(history) == 2)
    assert "compare=2" in history[1].request.url
    expect(line).to_contain_text("Reverted to revision 1")
    history[1].continue_()
    expect(page.locator(".cf-diff-panel")).to_be_visible()
    page.wait_for_timeout(200)
    expect(line).to_contain_text("Reverted to revision 1")


def test_history_rows_that_waited_for_a_change_go_back_when_it_fails(page, app):
    """Rows per page chosen while the switch is out waits for it; when that
    read then gets no answer, the select and the page go back to what
    History shows (cleanup is the request's, whenever it went)."""
    for retries in range(30):
        save(retries=retries % 10)
    visit(page, app.url(f"{MODULE}?tab=history&page=2"))
    switch = hold_posts(page, "/enabled/")
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_contain_text("Saving…")
    page.locator("#rev-rows").select_option("50")
    expect(page.locator("[data-history-page]")).to_have_value("1")

    def fail(route):
        """No answer for History; anything else goes on."""
        if route.request.headers.get("x-parishkit-region") == "history-region":
            route.abort()
        else:
            route.fallback()

    page.route(f"**{MODULE}**", fail)
    switch[0].continue_()
    expect(page.locator("#cf-history-status")).to_contain_text("didn't answer")
    expect(page.locator("#rev-rows")).to_have_value("25")
    expect(page.locator("[data-history-page]")).to_have_value("2")


def test_rows_per_page_called_off_by_a_change_is_read_again(page, app):
    """Rows per page 50, then the switch before History answers: the
    switch calls the read off, which is no refusal (nothing puts the 50
    back), and History is read again with 50 once the switch is
    answered."""
    for retries in range(30):
        save(retries=retries % 10)
    visit(page, app.url(f"{MODULE}?tab=history"))
    held = hold_history(page)
    page.locator("#rev-rows").select_option("50")
    until(page, lambda: len(held) == 1)
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(
        "Saved: Fake module is on."
    )
    until(page, lambda: len(held) == 2)
    assert "rows=50" in held[1].request.url
    held[1].continue_()
    expect(page).to_have_url(re.compile(r"rows=50"))
    expect(page.locator("#rev-rows")).to_have_value("50")


def test_rows_per_page_goes_back_when_its_request_fails(page, app):
    """A Rows per page request that gets no answer leaves History as it
    was: the select shows the size shown, and the pager its page, so
    Next never pairs the old page with the new size."""
    for retries in range(30):
        save(retries=retries % 10)
    visit(page, app.url(f"{MODULE}?tab=history&page=2"))
    page.route(
        f"**{MODULE}**",
        lambda route: (
            route.abort()
            if route.request.headers.get("x-parishkit-region") == "history-region"
            else route.continue_()
        ),
    )
    page.locator("#rev-rows").select_option("50")
    expect(page.locator("#cf-history-status")).to_contain_text("didn't answer")
    expect(page.locator("#rev-rows")).to_have_value("25")
    assert page.locator("[data-history-page]").input_value() == "2"


def test_a_held_choice_cannot_change_through_its_label(page, app):
    """While a save is out, clicking an On/Off's other label changes
    nothing (its labels are held with it): the choice sent is the choice
    kept, and the page shows it."""
    visit(page, app.url(MODULE))
    held = hold_posts(page, MODULE)
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    page.locator("label", has=page.locator("#f-notify-off")).click(force=True)
    expect(page.locator("#f-notify-on")).to_be_checked()
    body = held[0].request.post_data
    assert re.search(r'name="cfg:notify"\r\n\r\non\r\n', body), body
    held[0].continue_()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision 2")
    expect(page.locator("#f-notify-on")).to_be_checked()
    assert storage.newest(NAME).document["notify"] is True


def test_words_on_a_status_line_never_move_focus(page, app, settings, tmp_path):
    """Only a swapped region puts focus back: words written on the
    switch's line (here, an update starting) leave it where it is."""
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision 2")
    page.evaluate("document.activeElement.blur()")
    flag(settings, tmp_path)
    pageshow(page)
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(MAINTENANCE)
    page.wait_for_timeout(100)
    assert page.evaluate("document.activeElement === document.body")


def test_a_refused_save_marks_fields_and_clears_marks_on_edit(page, app):
    """UI-R-015: the summary takes focus and links to the field; editing
    it clears its mark and its summary entry (which keeps its space)."""
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("lots")
    page.locator("#cf-save").click()
    summary = page.locator("#cf-region .error-summary")
    expect(summary).to_be_focused()
    expect(summary).to_contain_text("Retries: Enter a whole number.")
    field = page.locator("#f-retries")
    expect(field).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#f-retries-error")).to_contain_text("Enter a whole number.")
    expect(page.locator("#cf-save")).not_to_have_attribute("aria-disabled", "true")
    summary.get_by_role("link").click()
    expect(field).to_be_focused()
    field.fill("4")
    expect(field).not_to_have_attribute("aria-invalid", "true")
    expect(page.locator("#f-retries-error")).to_have_text("")
    expect(summary).to_have_class("notice notice-danger error-summary is-cleared")


def test_two_sessions_saving_the_same_settings(page, app, context):
    """UI-R-004 across two sessions: the second save is refused out of
    date, naming who saved and when; the edits stay; Save waits."""
    other = context.browser.new_context(reduced_motion="reduce")
    try:
        app.sign_in(other)
        second = other.new_page()
        visit(page, app.url(MODULE))
        visit(second, app.url(MODULE))
        second.locator("#f-retries").fill("6")
        second.locator("#cf-save").click()
        expect(second.locator("#cf-status")).to_contain_text("Saved as revision 2")
        page.locator("#f-display_name").fill("Mine")
        page.locator("#cf-save").click()
        summary = page.locator("#cf-region .error-summary")
        expect(summary).to_be_focused()
        expect(summary).to_contain_text("This page is out of date")
        expect(summary).to_contain_text(f"{ADMIN} saved a change at")
        expect(page.locator("#f-display_name")).to_have_value("Mine")
        expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
        expect(page.locator("#cf-status")).to_contain_text(
            "Reload the page to save again."
        )
        assert storage.newest(NAME).document["display_name"] == "Example Parish"
    finally:
        other.close()


def test_every_change_is_unavailable_during_an_update(page, app, settings, tmp_path):
    """UI-R-013: Save and the module switch show the update's reason."""
    flag(settings, tmp_path)
    visit(page, app.url(MODULE))
    page.locator("#f-display_name").fill("Another Parish")
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status")).to_have_text(MAINTENANCE)
    posts = record(page, "POST", MODULE)
    # The keyboard, not a forced click: Firefox can report the forced
    # click's target outside the viewport.
    page.locator("#cf-save").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    page.wait_for_timeout(300)
    assert posts == []


def test_a_record_page_shows_what_it_cant_edit_and_adds_in_place(page, app):
    """Add: the record is added and the page becomes its page (address and
    title); its linked list is a summary not editable yet."""
    visit(page, app.url(f"{MODULE}rules/new/"))
    expect(page.locator("#cf-save")).to_have_text("Add rule")
    expect(page.locator("#f-link")).to_have_text("None yet")
    expect(page.locator("#f-link-note")).to_contain_text("Not editable here yet")
    page.locator("#f-group").fill("new@example.org")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Added as revision 2")
    (rule,) = storage.newest(NAME).document["rules"]
    expect(page).to_have_url(app.url(f"{MODULE}rules/{rule['id']}/"))
    expect(page).to_have_title("new@example.org · ParishKit Sync")
    expect(page.get_by_role("heading", level=1)).to_have_text("new@example.org")


def test_duplicate_leaves_the_unique_field_empty(page, app):
    """Duplicate opens a new record copied from this one, its group address
    (marked unique) empty."""
    record_id = add_rule(priority=8)
    visit(page, app.url(f"{MODULE}rules/{record_id}/"))
    page.get_by_role("link", name="Duplicate").click()
    expect(page.locator("#f-group")).to_have_value("")
    expect(page.locator("#f-priority")).to_have_value("8")


# ---- History (2.3) --------------------------------------------------------


def test_history_pages_and_compares_in_place(page, app):
    """The tab and the rows per page are kept in the address; Compare shows
    only the fields that changed, without a reload."""
    save(retries=7)
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    history_tab(page)
    expect(page).to_have_url(app.url(f"{MODULE}?tab=history"))
    page.locator("#rev-rows").focus()
    page.locator("#rev-rows").select_option("50")
    expect(page.locator("#cf-history-status")).to_have_text(
        "Showing revisions 1–2 of 2."
    )
    expect(page).to_have_url(app.url(f"{MODULE}?tab=history&rows=50"))
    expect(page.locator("#rev-rows")).to_be_focused()
    page.locator("#compare-2").click()
    panel = page.locator(".cf-diff-panel")
    expect(panel).to_contain_text("Changes from revision 1 to revision 2")
    expect(panel.locator("h4")).to_have_text(["Retries"])
    expect(page.locator("#cf-history-status")).to_have_text(
        "Showing the changes in revision 2."
    )
    expect(page).to_have_url(app.url(f"{MODULE}?tab=history&rows=50&compare=2"))
    assert page.evaluate(MARKED) == "kept"
    page.reload()
    expect(page.locator("#panel-history")).to_be_visible()
    expect(page.locator(".cf-diff-panel")).to_be_visible()


def test_revert_waits_in_its_dialog_then_updates_the_page(page, app):
    """The dialog names the revision; while the request is out it stays
    open (Escape and Cancel do nothing); then the page updates in place
    and says what was restored as what."""
    save(retries=7)
    visit(page, app.url(f"{MODULE}?tab=history"))
    held = hold_posts(page, "/revert/")
    page.locator("#revert-1").click()
    dialog = page.locator("#revert-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading")).to_have_text(
        "Revert Fake module to revision 1?"
    )
    expect(dialog).to_contain_text("as a new revision 3. The next run uses them.")
    page.locator("#revert-go").click()
    expect(dialog.get_by_role("button", name="Cancel")).to_have_attribute(
        "aria-disabled", "true"
    )
    # Twice: Chromium closes a modal on a second Escape whatever "cancel"
    # said; the dialog opens again while the request is out.
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    dialog.get_by_role("button", name="Cancel").click(force=True)
    expect(dialog).to_be_visible()
    expect(page.locator("#cf-revert-status")).to_contain_text("Reverting…")
    held[0].continue_()
    expect(page.locator("#cf-history-status")).to_have_text(
        "Reverted to revision 1. Saved as revision 3; the next run uses it."
    )
    expect(page.locator("#revert-dialog")).to_be_hidden()
    expect(page.locator("#history-table")).to_be_focused()
    expect(page.locator("#f-retries")).to_have_value("3")
    assert storage.newest(NAME).number == 3


def test_a_refused_revert_says_why_in_the_dialog(page, app):
    """A revision that fails today's checks: the reason on the dialog's
    line, the dialog open, and Cancel working again."""
    revision = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=2,
        actor=ADMIN,
        config_version=revision.config_version,
        document={**revision.document, "retries": 99},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    storage.save(NAME, {"retries": 4}, actor=ADMIN, base=2)
    visit(page, app.url(f"{MODULE}?tab=history"))
    page.locator("#revert-2").click()
    page.locator("#revert-go").click()
    expect(page.locator("#cf-revert-status")).to_contain_text(
        "Revision 2 can't be restored"
    )
    dialog = page.locator("#revert-dialog")
    expect(dialog).to_be_visible()
    cancel = dialog.get_by_role("button", name="Cancel")
    expect(cancel).not_to_have_attribute("aria-disabled", "true")
    cancel.click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#revert-2")).to_be_focused()


def test_revert_says_why_it_is_unavailable_during_an_update(
    page, app, settings, tmp_path
):
    """UI-R-013: under the update barrier the dialog's Revert is
    unavailable and its line says why, each time the dialog opens; nothing
    is sent."""
    save(retries=7)
    flag(settings, tmp_path)
    visit(page, app.url(f"{MODULE}?tab=history"))
    posts = record(page, "POST", "/revert/")
    dialog = page.locator("#revert-dialog")
    for _ in range(2):
        page.locator("#revert-1").click()
        expect(dialog).to_be_visible()
        expect(page.locator("#revert-go")).to_have_attribute("aria-disabled", "true")
        expect(page.locator("#cf-revert-status")).to_have_text(MAINTENANCE)
        page.locator("#revert-go").click(force=True)
        dialog.get_by_role("button", name="Cancel").click()
        expect(dialog).to_be_hidden()
    page.wait_for_timeout(300)
    assert posts == []


def test_revert_warns_that_unsaved_edits_are_discarded(page, app):
    """With edits on the form, the dialog says they are discarded and its
    button says so."""
    save(retries=7)
    visit(page, app.url(MODULE))
    page.locator("#f-display_name").fill("Unsaved")
    history_tab(page)
    page.locator("#revert-1").click()
    dialog = page.locator("#revert-dialog")
    expect(dialog).to_contain_text("your unsaved edits on this page are discarded")
    expect(page.locator("#revert-go")).to_have_text("Discard edits and revert")
    page.locator("#revert-go").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Reverted to revision 1")
    page.get_by_role("tab", name="Settings").click()
    expect(page.locator("#f-display_name")).to_have_value("Example Parish")


def test_a_records_history_says_numbers_are_shared(page, app):
    """A rule's History says its revision numbers come from the module."""
    record_id = add_rule()
    visit(page, app.url(f"{MODULE}rules/{record_id}/?tab=history"))
    expect(page.locator("#panel-history")).to_contain_text(
        "Revision numbers are shared by the whole module"
    )


# ---- Leaving with unsaved changes -------------------------------------------


def test_leaving_by_a_link_asks_in_a_dialog(page, app):
    """A link inside Sync with unsaved edits opens the leave dialog: Stay
    keeps the page and returns focus to the link; Discard leaves."""
    visit(page, app.url(MODULE))
    page.locator("#f-display_name").fill("Unsaved")
    link = page.locator("nav.nav a", has_text="Logs")
    link.click()
    dialog = page.locator("#leave-dialog")
    expect(dialog).to_be_visible()
    page.get_by_role("button", name="Stay on this page").click()
    expect(dialog).to_be_hidden()
    expect(link).to_be_focused()
    expect(page).to_have_url(app.url(MODULE))
    link.click()
    page.get_by_role("button", name="Discard changes").click()
    expect(page).to_have_url(app.url("/logs/"))


def test_save_follows_a_field_refilled_as_the_page_shows(page, app):
    """A browser may refill a field on Back after the script first ran,
    without an event, also on a page not kept in the back/forward cache:
    Save follows once the page shows (UI-R-013)."""
    visit(page, app.url(MODULE))
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
    refill(page, "#f-display_name", "Refilled")
    expect(page.locator("#cf-save")).not_to_have_attribute("aria-disabled", "true")


def test_a_discarded_edit_is_gone_after_back(page, app):
    """What "Discard changes" says holds: Back shows what is saved, in every
    engine (UI-R-027; test_back_forms_browser.py has the other fields)."""
    visit(page, app.url(MODULE))
    field = page.locator("#f-notes")
    saved = field.input_value()
    field.fill("Unsaved")
    page.locator("nav.nav a", has_text="Logs").click()
    page.get_by_role("button", name="Discard changes").click()
    expect(page).to_have_url(app.url("/logs/"))
    page.go_back()
    expect(page).to_have_url(app.url(MODULE))
    page.wait_for_timeout(200)  # a browser would fill it in after the load
    expect(field).to_have_value(saved)
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")


def test_a_clean_form_leaves_without_asking(page, app):
    """No edits, no question."""
    visit(page, app.url(MODULE))
    page.locator("nav.nav a", has_text="Logs").click()
    expect(page).to_have_url(app.url("/logs/"))


def closing_prompts(page):
    """Close the page as the person would; return the prompts it raised."""
    seen = []

    def answer(dialog):
        """Note the prompt, then let the page close."""
        seen.append(dialog.type)
        dialog.accept()

    page.on("dialog", answer)
    page.close(run_before_unload=True)
    page.wait_for_event("close")
    return seen


def test_closing_with_unsaved_edits_gets_the_browsers_prompt(page, app):
    """Reloading or closing the tab with edits: the browser's own prompt.
    The click first: Firefox prompts only on a page the person has used
    (user activation), and fill() alone is not that."""
    visit(page, app.url(MODULE))
    page.locator("#f-display_name").click()
    page.locator("#f-display_name").fill("Unsaved")
    assert closing_prompts(page) == ["beforeunload"]


def test_coming_back_after_discarding_still_guards_new_edits(page, app):
    """Discard changes, then Back to the page (from the back/forward
    cache): new edits are guarded again. The cache is not in every engine
    under test, so the leave is answered 204 (the page stays, as it was
    left) and the return is its pageshow event."""
    visit(page, app.url(MODULE))
    page.route(app.url("/logs/"), lambda route: route.fulfill(status=204))
    page.locator("#f-display_name").click()
    page.locator("#f-display_name").fill("Unsaved")
    page.locator("nav.nav a", has_text="Logs").click()
    page.get_by_role("button", name="Discard changes").click()
    page.wait_for_timeout(300)
    expect(page).to_have_url(app.url(MODULE))
    # Closed before leaving, so the cached page doesn't come back with it.
    expect(page.locator("#leave-dialog")).to_be_hidden()
    pageshow(page)
    page.locator("#f-display_name").click()
    page.locator("#f-display_name").fill("Unsaved again")
    assert closing_prompts(page) == ["beforeunload"]


def test_coming_back_with_the_leave_dialog_open_closes_it(page, app):
    """A page that comes back from the back/forward cache with the leave
    dialog open shows it closed, and the next leave asks afresh: Stay
    goes back to the link chosen then."""
    visit(page, app.url(MODULE))
    page.locator("#f-display_name").fill("Unsaved")
    page.locator("nav.nav a", has_text="Logs").click()
    expect(page.locator("#leave-dialog")).to_be_visible()
    pageshow(page)
    expect(page.locator("#leave-dialog")).to_be_hidden()
    crumb = page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Modules"
    )
    crumb.click()
    expect(page.locator("#leave-dialog")).to_be_visible()
    page.get_by_role("button", name="Stay on this page").click()
    expect(page.locator("#leave-dialog")).to_be_hidden()
    expect(crumb).to_be_focused()


def test_a_history_answer_keeps_the_tab_chosen_meanwhile(page, app):
    """Compare sent, then Settings chosen before the answer: the answer
    fills History but the address keeps Settings (UI-R-012), with
    History's own view (compare) kept for its tab."""
    save(retries=6)
    visit(page, app.url(f"{MODULE}?tab=history"))
    held = hold_history(page)
    page.locator("#compare-2").click()
    page.get_by_role("tab", name="Settings").click()
    expect(page).to_have_url(app.url(MODULE))
    held[0].continue_()
    expect(page.locator(".cf-diff-panel")).to_be_attached()
    page.wait_for_timeout(100)
    expect(page).to_have_url(app.url(f"{MODULE}?compare=2"))
    expect(page.locator("#panel-settings")).to_be_visible()


# ---- Damaged config ------------------------------------------------------------


def damaged_config():
    """Store config whose shape is broken (a group stored as a flag), as
    revision 2 after the defaults: Revert to 1 or Reset repairs it."""
    sound = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=sound.number + 1,
        actor=ADMIN,
        config_version=sound.config_version,
        document={**sound.document, "options": True},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )


def show_reset(page):
    """The Reset to defaults dialog, open."""
    page.locator("#reset-open").click()
    expect(page.locator("#reset-dialog")).to_be_visible()


def test_damaged_config_is_reset_from_its_notice(page, app):
    """Damaged config: the notice names the damage, the settings are text
    (no inputs), the rules table has no actions (no Add, no selection),
    and Reset to defaults
    asks first (Cancel
    goes back to the button), stays open while its request is out, then
    repairs the page in place and says so on the form's status line."""
    damaged_config()
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    notice = page.locator(".cf-damaged")
    expect(notice).to_contain_text(
        "Options is stored as On or Off, not a group of fields."
    )
    expect(page.locator("#cf-save")).to_have_count(0)
    expect(page.locator("#ct-add-rules")).to_have_count(0)
    expect(page.locator("[data-ct-bulk], .ct-check")).to_have_count(0)
    show_reset(page)
    expect(page.locator("#reset-dialog")).to_contain_text("(stored now: 0 rules)")
    page.locator("#reset-dialog").get_by_role("button", name="Cancel").click()
    expect(page.locator("#reset-dialog")).to_be_hidden()
    expect(page.locator("#reset-open")).to_be_focused()
    held = hold_posts(page, "/reset/")
    show_reset(page)
    page.locator("#reset-go").click()
    cancel = page.locator("#reset-dialog").get_by_role("button", name="Cancel")
    expect(cancel).to_have_attribute("aria-disabled", "true")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    expect(page.locator("#reset-dialog")).to_be_visible()
    held[0].continue_()
    expect(page.locator("#cf-status")).to_have_text(
        "Reset to the defaults. Saved as revision 3; the next run uses it."
        " No changes to save."
    )
    expect(page.locator(".cf-damaged")).to_have_count(0)
    expect(page.locator("#tab-settings")).to_be_focused()
    assert page.evaluate(MARKED) == "kept"
    assert storage.newest(NAME).kind == "reset"


WAIT = "Wait for the current change to finish."


def test_reset_is_unavailable_while_another_change_is_out(page, app):
    """While the switch (Off) is out, Reset's answer would undo it: its
    opener is unavailable with the reason beside it (UI-R-013), so its
    dialog can't open on a request that wouldn't be sent; then Reset
    works again."""
    storage.set_module_enabled(NAME, True, actor=ADMIN)
    damaged_config()
    visit(page, app.url(f"{MODULE}?tab=history"))
    opener = page.locator("#reset-open")
    held = hold_posts(page, "/enabled/")
    page.locator(f"#switch-{NAME}-off").focus()
    page.keyboard.press("Space")
    expect(opener).to_have_attribute("aria-disabled", "true")
    line = opener.get_attribute("aria-describedby").split()[0]
    expect(page.locator(f"#{line}")).to_have_text(WAIT)
    opener.click(force=True)
    page.wait_for_timeout(100)
    expect(page.locator("#reset-dialog")).to_be_hidden()
    held[0].continue_()
    expect(opener).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator(f"#{line}")).to_have_text("")
    show_reset(page)


def test_reset_opens_while_a_page_of_history_is_out(page, app):
    """A page of History out never holds Reset: its dialog opens at once,
    calling the read off (its answer would land behind the dialog); Cancel
    sends no change and asks for the page again."""
    storage.set_module_enabled(NAME, True, actor=ADMIN)
    damaged_config()
    visit(page, app.url(f"{MODULE}?tab=history"))
    posts = record(page, "POST", MODULE)
    held = hold_history(page)
    page.locator("#compare-2").click()
    expect(page.locator("#cf-history-status")).to_contain_text("Loading…")
    expect(page.locator("#reset-open")).not_to_have_attribute("aria-disabled", "true")
    show_reset(page)
    page.wait_for_timeout(200)
    assert len(held) == 1
    page.locator("#reset-dialog").get_by_role("button", name="Cancel").click()
    until(page, lambda: len(held) == 2)
    held[1].continue_()
    expect(page.locator(".cf-diff-panel")).to_be_visible()
    assert posts == []


def test_reset_says_why_it_is_unavailable_during_an_update(
    page, app, settings, tmp_path
):
    """UI-R-013: under the update barrier the Reset dialog's button is
    unavailable and its line says why, each time the dialog opens (opening
    it never erases the reason); nothing is sent."""
    damaged_config()
    flag(settings, tmp_path)
    visit(page, app.url(MODULE))
    posts = record(page, "POST", "/reset/")
    dialog = page.locator("#reset-dialog")
    for _ in range(2):
        show_reset(page)
        expect(page.locator("#reset-go")).to_have_attribute("aria-disabled", "true")
        expect(page.locator("#cf-reset-status")).to_have_text(MAINTENANCE)
        page.locator("#reset-go").click(force=True)
        dialog.get_by_role("button", name="Cancel").click()
        expect(dialog).to_be_hidden()
    page.wait_for_timeout(300)
    assert posts == []


def test_reset_waits_on_its_own_line_and_the_notice_keeps_its_height(page, app):
    """Damaged config with Reset offered: a Revert out makes Reset wait,
    its words on the notice's own reserved line, and refused twice (out
    of date) leaves no line behind: the notice is as tall as it was and
    no line was invented (audit H1; UI-R-011, UI-R-013)."""
    damaged_config()
    visit(page, app.url(MODULE))
    notice = page.locator(".cf-damaged")
    height = notice.evaluate("el => el.getBoundingClientRect().height")
    lines = page.evaluate("document.querySelectorAll('.status-line').length")
    revision = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=revision.number + 1,
        actor=ADMIN,
        config_version=revision.config_version,
        document=revision.document,
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )
    page.get_by_role("tab", name="History").click()
    held = hold_posts(page, "/revert/")
    page.locator("#revert-1").click()
    for attempt in range(2):
        page.locator("#revert-go").click()
        until(page, lambda n=attempt + 1: len(held) == n)
        expect(page.locator("#reset-open")).to_have_attribute("aria-disabled", "true")
        expect(page.locator("#reset-open-reason")).to_have_text(
            "Wait for the current change to finish."
        )
        held[attempt].continue_()
        expect(page.locator("#cf-revert-status")).to_contain_text("out of date")
        expect(page.locator("#reset-open-reason")).to_have_text("")
    expect(page.locator("#reset-open")).not_to_have_attribute("aria-disabled", "true")
    page.locator("#revert-dialog").get_by_role("button", name="Cancel").click()
    page.get_by_role("tab", name="Settings").click()
    assert notice.evaluate("el => el.getBoundingClientRect().height") == height
    assert page.evaluate("document.querySelectorAll('.status-line').length") == lines
    expect(page.locator("[id^=unavailable-reason-]")).to_have_count(0)


def test_damaged_config_has_nothing_to_type_into_and_leaves_freely(page, app):
    """Damaged config is shown as text: typing changes nothing, and
    leaving never asks to discard edits (there can be none). The rules
    table's only fields are its reads (search, the Show filter, rows per
    page, and the view's sort, page and the state the page shows, hidden),
    which change no settings."""
    damaged_config()
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    panel = page.locator("#panel-settings")
    reads = (
        "[data-ct-search], [data-ct-filter], [data-ct-rows], [name=shown],"
        " [form^=ct-nav-]"
    )
    fields = panel.locator(f":is(input, select, textarea):not({reads})")
    expect(fields).to_have_count(0)
    expect(panel).to_contain_text("can't be shown (stored as On or Off)")
    panel.locator(".cf-readonly-value").first.click()
    page.keyboard.type("typed")
    expect(panel).not_to_contain_text("typed")
    page.locator("nav.nav a", has_text="Logs").click()
    expect(page).to_have_url(app.url("/logs/"))
    expect(page.locator("#leave-dialog")).to_have_count(0)


def test_damaged_config_cant_be_turned_on(page, app):
    """On is unavailable with its reason under the switch before anyone
    tries; choosing it anyway sends nothing, puts the switch back and says
    why. Off stays available."""
    damaged_config()
    visit(page, app.url(MODULE))
    posts = record(page, "POST", "/enabled/")
    on = page.locator(f"#switch-{NAME}-on")
    expect(on).to_have_attribute("aria-disabled", "true")
    expect(page.locator(f"#switch-on-reason-{NAME}")).to_have_text(storage.DAMAGED_ON)
    expect(page.locator(f"#switch-{NAME}-off")).not_to_have_attribute(
        "aria-disabled", "true"
    )
    on.focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(storage.DAMAGED_ON)
    expect(page.locator(f"#switch-{NAME}-off")).to_be_checked()
    page.wait_for_timeout(200)
    assert posts == []
    assert not storage.is_enabled(NAME)


# ---- axe (UI-A-002) ---------------------------------------------------------

WIDTHS = (1440, 320)
SCHEMES = ("light", "dark")


def show_refused(page):
    """A refused save: marks and the error summary, two entries stacked."""
    page.locator("#f-retries").fill("lots")
    page.locator("#f-ratio").fill("inf")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-region .error-summary li a")).to_have_count(2)


def test_error_summary_links_are_full_size_targets(page, app):
    """UI-A-004: the error summary's links, stacked one per line with no
    space between, are each at least 24 px tall."""
    visit(page, app.url(MODULE))
    show_refused(page)
    links = page.locator("#cf-region .error-summary li a")
    heights = links.evaluate_all(
        "links => links.map(a => a.getBoundingClientRect().height)"
    )
    assert len(heights) == 2 and min(heights) >= 23.99, heights


def show_stale(page):
    """An out-of-date save."""
    save(retries=6)
    page.locator("#f-display_name").fill("Mine")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-region .error-summary")).to_contain_text("out of date")


def show_saved(page):
    """A saved form, its outcome on the line."""
    page.locator("#f-display_name").fill("Another Parish")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")


def show_compare(page):
    """History with a comparison (revision 2 saved before the visit)."""
    history_tab(page)
    page.locator("#compare-2").click()
    expect(page.locator(".cf-diff-panel")).to_be_visible()


def show_revert(page):
    """The Revert dialog, open (revision 2 saved before the visit)."""
    history_tab(page)
    page.locator("#revert-1").click()
    expect(page.locator("#revert-dialog")).to_be_visible()


def show_leave(page):
    """The leave dialog, open (by the breadcrumb: on a phone the sidebar
    is a closed drawer)."""
    page.locator("#f-display_name").fill("Unsaved")
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Modules"
    ).click()
    expect(page.locator("#leave-dialog")).to_be_visible()


STATES = {
    "list": ("/modules/", None),
    "clean": (MODULE, None),
    "dirty": (MODULE, lambda page: page.locator("#f-retries").fill("4")),
    "refused": (MODULE, show_refused),
    "out-of-date": (MODULE, show_stale),
    "saved": (MODULE, show_saved),
    "maintenance": (MODULE, None),
    "compare": (MODULE, show_compare),
    "revert-dialog": (MODULE, show_revert),
    "leave-dialog": (MODULE, show_leave),
    "record": ("record", None),
    "new": (f"{MODULE}rules/new/", None),
    "damaged": (MODULE, None),
    "reset-dialog": (MODULE, show_reset),
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_module_page_states_have_no_axe_violations(
    browser_engine, app, axe_source, settings, tmp_path, state, width, scheme
):
    """Each state, at each width, in each scheme."""
    if state == "maintenance":
        flag(settings, tmp_path)
    url, show = STATES[state]
    if state in ("compare", "revert-dialog"):
        save(retries=6)
    if state in ("damaged", "reset-dialog"):
        damaged_config()
    if url == "record":
        url = f"{MODULE}rules/{add_rule(sources=[{'type': 'ministry'}])}/"
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(url))
        if show:
            show(page)
        # No page scrolls sideways (only a table, inside its frame).
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


# History's reasons and its pager while a change is out (audit L10).
HISTORY_GEOMETRY = """() => {
  const reasons = document.querySelector("#history-region .cf-reasons");
  const footer = document.querySelector("#history-region .table-footer");
  return [reasons.getBoundingClientRect().height,
    footer.getBoundingClientRect().top];
}"""


@pytest.mark.parametrize("width", [320, 1440])
def test_the_wait_words_never_move_historys_pager(page, app, width):
    """While a Revert is out, the other Revert buttons wait, their words
    on History's reason paragraph; the paragraph keeps its height and the
    pager below it stays where it was, at a phone's width as at a desktop's
    (audit L10, UI-R-011)."""
    for retries in (4, 5, 6):
        save(retries=retries)
    page.set_viewport_size({"width": width, "height": 900})
    visit(page, app.url(f"{MODULE}?tab=history"))
    before = page.evaluate(HISTORY_GEOMETRY)
    held = hold_posts(page, "/revert/")
    page.locator("#revert-1").click()
    page.locator("#revert-go").click()
    expect(page.locator("#rev-reload-reason")).to_have_text(WAIT)
    during = page.evaluate(HISTORY_GEOMETRY)
    name = page.context.browser.browser_type.name
    print(f"\nMEASURE L10 {name} {width}px: reasons, pager {before} -> {during}")
    held[0].continue_()
    expect(page.locator("#cf-history-status")).to_contain_text("Reverted")
    assert during == before
