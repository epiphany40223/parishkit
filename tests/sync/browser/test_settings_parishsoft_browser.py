"""Settings' ParishSoft section in a browser (#2219; core spec, "The
ParishSoft connection"), and its states under axe. Nothing reaches
ParishSoft: ``says`` stands in for it.
"""

import pytest
from playwright.sync_api import expect

from parishkit.sync.core import changes
from parishkit.sync.core.settings_sections import parishsoft
from parishkit.sync.modules import lookups

from ..test_settings_parishsoft import ME, OTHER, OURS, choose_key
from .conftest import ENGINES, axe_violations, visit
from .test_settings_browser import SCHEMES, WIDTHS

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

PAGE = "/settings/parishsoft/"
REFUSED = "ParishSoft refused the key. It may have been replaced or withdrawn."


@pytest.fixture
def says(monkeypatch, app):
    """What ParishSoft says of the key that is chosen."""
    app.configure_provider()
    choose_key()
    answer = {"is": dict([OURS])}

    def read(key, ends):
        if isinstance(answer["is"], Exception):
            raise answer["is"]
        return answer["is"]

    monkeypatch.setattr(parishsoft, "import_string", lambda path: read)
    return answer


def check(page):
    """Press Check connection."""
    page.locator("#parishsoft-check").click()


def test_check_then_confirm(page, app, says):
    """What was found takes focus; once saved, the organization does, and the
    line says so. A later check keeps the focus on its button."""
    visit(page, app.url(PAGE))
    line = page.locator("#parishsoft-status")
    check(page)
    expect(page.locator(".settings-found")).to_be_focused()
    expect(line).to_contain_text("Nothing is saved yet.")
    expect(page.locator("#parishsoft-found-h")).to_have_text(
        "This key opens St. Example Parish"
    )
    page.locator("#parishsoft-save").click()
    expect(line).to_contain_text("Saved. Sync reads the records of St. Example")
    expect(page.locator(".settings-organization")).to_be_focused()
    expect(page.locator(".settings-found")).to_have_count(0)
    check(page)
    expect(line).to_contain_text("Connected. The key opens St. Example Parish.")
    expect(page.locator("#parishsoft-check")).to_be_focused()


def test_of_several_the_button_waits_for_a_choice(page, app, says):
    """And then the chosen one is saved."""
    says["is"] = dict([OURS, OTHER])
    visit(page, app.url(PAGE))
    check(page)
    save = page.locator("#parishsoft-save")
    expect(save).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#parishsoft-save-status")).to_have_text(
        "Choose your parish first."
    )
    expect(page.locator("[name=organization]:checked")).to_have_count(0)
    page.get_by_role("radio", name="Another Parish").check()
    expect(save).not_to_have_attribute("aria-disabled", "true")
    save.click()
    expect(page.locator(".settings-organization")).to_contain_text("Another Parish")
    # Checked again, the saved one is chosen, and there is nothing to change.
    check(page)
    expect(page.get_by_role("radio", name="Another Parish")).to_be_checked()
    expect(page.locator("#parishsoft-save-status")).to_have_text(
        "This is the saved one."
    )


def test_a_refused_key_is_said_on_the_line(page, app, says):
    """Nothing else changes, and it can be tried again."""
    says["is"] = lookups.Failed(REFUSED)
    visit(page, app.url(PAGE))
    check(page)
    expect(page.locator("#parishsoft-status")).to_have_text(REFUSED)
    expect(page.locator("#parishsoft-check")).to_be_focused()
    says["is"] = dict([OURS])
    check(page)
    expect(page.locator(".settings-found")).to_be_visible()


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", ["one", "several", "another"])
def test_states_have_no_axe_violations(
    browser_engine, app, axe_source, says, state, width, scheme
):
    """What a check can find, at each width, in each scheme."""
    if state == "several":
        says["is"] = dict([OURS, OTHER])
    if state == "another":
        changes.set_organization(*OTHER, actor=ME)
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(PAGE))
        check(page)
        expect(page.locator(".settings-found")).to_be_visible()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
