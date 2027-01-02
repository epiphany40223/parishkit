"""The questions of a module's switch in a browser, when it needs another module
or others need it, and their states under axe (modules spec, "Modules that need
one another"), against the planned modules.

UI-R-010, UI-R-011, UI-R-016, UI-R-032, UI-A-002.
"""

import pytest
from playwright.sync_api import expect

from parishkit.sync.modules import needs, storage

from ..fake_module.planned import PATHS
from .conftest import ENGINES, axe_violations, visit
from .test_modules_browser import SCHEMES, WIDTHS
from .test_settings_browser import MARK, MARKED

ME = "admin@example.org"
DOWNLOAD, GROUPS, ROSTERS = "parishsoft", "google-groups", "rosters"
PAGES = {"list": "/modules/", "module": f"/modules/{GROUPS}/"}

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules."""
    settings.SYNC_MODULES = PATHS


def turn(name, on, *told):
    """Turn a module on or off, as somebody else would."""
    storage.set_module_enabled(name, on, actor=ME, told=told)


def choose(page, name, choice):
    """Chooses On or Off with the keyboard (WebKit doesn't focus a clicked
    radio), and returns the question's dialog, once it is open."""
    page.locator(f"#switch-{name}-{choice}").focus()
    page.keyboard.press("Space")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    return dialog


@pytest.mark.parametrize("where", PAGES)
def test_one_press_turns_both_on(page, app, where):
    """From either page. The focus is on On again, and the page wasn't loaded
    anew. On the Modules page the other switch follows at once."""
    visit(page, app.url(PAGES[where]))
    page.evaluate(MARK)
    dialog = choose(page, GROUPS, "on")
    expect(dialog.get_by_role("heading")).to_have_text("Turn both on?")
    assert needs.enabled() == set()
    dialog.get_by_role("button", name="Turn both on").click()
    expect(dialog).to_have_count(0)
    expect(page.locator(f"#switch-status-{GROUPS}")).to_have_text(
        "Turned on, and ParishSoft download too."
    )
    expect(page.locator(f"#switch-{GROUPS}-on")).to_be_checked()
    expect(page.locator(f"#switch-{GROUPS}-on")).to_be_focused()
    assert needs.enabled() == {DOWNLOAD, GROUPS}
    assert page.evaluate(MARKED) == "kept"
    if where == "list":
        expect(page.locator(f"#switch-{DOWNLOAD}-on")).to_be_checked()
        # Drawn anew with the answer, it works: it asks in its turn.
        choose(page, DOWNLOAD, "off")


@pytest.mark.parametrize("width", WIDTHS)
def test_an_answer_moves_no_switch_sideways(page, app, width):
    """However long its line is."""
    page.set_viewport_size({"width": width, "height": 900})
    visit(page, app.url("/modules/"))
    switch = page.locator(f"#switch-{ROSTERS}")
    before = switch.bounding_box()
    dialog = choose(page, GROUPS, "on")
    dialog.get_by_role("button", name="Turn both on").click()
    expect(page.locator(f"#switch-status-{GROUPS}")).to_contain_text("too.")
    after = switch.bounding_box()
    assert (after["x"], after["width"]) == (before["x"], before["width"])


@pytest.mark.parametrize("how", ["Cancel", "Escape"])
def test_to_cancel_changes_nothing(page, app, how):
    """The switch is at Off again and has the focus, and it asks again."""
    visit(page, app.url("/modules/"))
    dialog = choose(page, GROUPS, "on")
    if how == "Escape":
        page.keyboard.press("Escape")
    else:
        dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(page.locator(f"#switch-{GROUPS}-off")).to_be_checked()
    expect(page.locator(f"#switch-{GROUPS}-off")).to_be_focused()
    expect(page.locator(f"#switch-status-{GROUPS}")).to_have_text("")
    assert needs.enabled() == set()
    choose(page, GROUPS, "on")


def test_one_that_others_need_asks_before_it_goes_off(page, app):
    turn(GROUPS, True, DOWNLOAD)
    visit(page, app.url(f"/modules/{DOWNLOAD}/"))
    dialog = choose(page, DOWNLOAD, "off")
    expect(dialog).to_contain_text("Google Groups needs it. It stays on")
    dialog.get_by_role("button", name="Turn off").click()
    expect(page.locator(f"#switch-status-{DOWNLOAD}")).to_have_text(
        "Saved: ParishSoft download is off."
    )
    expect(page.locator(f"#switch-{DOWNLOAD}-off")).to_be_focused()
    assert needs.enabled() == {GROUPS}


def test_two_people_at_once(page, app):
    """Somebody turns on another module while the question is open. It comes
    again with both, says so, and can be answered."""
    turn(GROUPS, True, DOWNLOAD)
    visit(page, app.url("/modules/"))
    dialog = choose(page, DOWNLOAD, "off")
    turn(ROSTERS, True)
    dialog.get_by_role("button", name="Turn off").click()
    expect(page.locator(f"#switch-ask-status-{DOWNLOAD}")).to_have_text(needs.CHANGED)
    dialog = page.get_by_role("dialog")
    expect(dialog).to_have_count(1)
    expect(dialog).to_contain_text("Google Groups and Ministry rosters need it.")
    assert DOWNLOAD in needs.enabled()
    dialog.get_by_role("button", name="Turn off").click()
    expect(dialog).to_have_count(0)
    expect(page.locator(f"#switch-{DOWNLOAD}-off")).to_be_focused()
    assert needs.enabled() == {GROUPS, ROSTERS}


def test_a_refusal_is_said_in_the_dialog(page, app, maintenance_flag):
    """An update that began meanwhile."""
    visit(page, app.url("/modules/"))
    dialog = choose(page, GROUPS, "on")
    maintenance_flag.write_text("Updating to 1.4.0\n")
    dialog.get_by_role("button", name="Turn both on").click()
    expect(page.locator(f"#switch-ask-status-{GROUPS}")).not_to_have_text("")
    expect(dialog).to_be_visible()
    assert needs.enabled() == set()


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("where", PAGES)
def test_the_questions_have_no_violations(page, app, axe_source, where, width, scheme):
    """Open, on both pages, and no wider than the page."""
    page.set_viewport_size({"width": width, "height": 900})
    page.emulate_media(color_scheme=scheme)
    visit(page, app.url(PAGES[where]))
    dialog = choose(page, GROUPS, "on")
    assert axe_violations(page, axe_source) == []
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
