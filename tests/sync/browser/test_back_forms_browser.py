"""After the browser's Back a page shows what is saved (UI-R-027, #4510).

Something is typed, chosen or ticked, the page is left without saving, and
Back or Reload is pressed. Every engine loads the page anew then, and none may
put the old values in. ``../test_back_forms.py`` checks that every form asks
for that.
"""

import pytest
from playwright.sync_api import expect

from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import storage

from .conftest import ENGINES, visit
from .test_modules_browser import ADMIN, MODULE, NAME, add_rule, save
from .test_modules_table_browser import IDLE, available, tick
from .test_settings_browser import REFILLED, settings_page  # noqa: F401
from .test_setup_browser import claimed

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

# Chromium puts values back between ``load`` and ``pageshow``: a test waits for
# the task after ``pageshow``.
SETTLED = """addEventListener("pageshow", (event) => setTimeout(() => {
    document.documentElement.dataset.shown = event.persisted ? "kept" : "anew"; }));"""
# The fields that aren't as the server drew them, by name.
CHANGED = """() => [...document.querySelectorAll("input, select, textarea")]
  .filter((field) => {
    if (["checkbox", "radio"].includes(field.type)) {
      return field.checked !== field.defaultChecked;
    }
    if (field instanceof HTMLSelectElement) {
      const drawn = [...field.options].findIndex((each) => each.defaultSelected);
      return field.selectedIndex !== Math.max(drawn, 0);
    }
    return field.type !== "hidden" && field.value !== field.defaultValue;
  }).map((field) => field.name || field.id)"""
TEXTS = ["display_name", "retries", "notes", "keywords"]


@pytest.fixture
def page(page):
    """The page, which leaves without asking and says when it is shown."""
    page.add_init_script(SETTLED)
    page.on("dialog", lambda dialog: dialog.accept())
    return page


def anew(page):
    """The page was loaded anew, and every field is as it was drawn."""
    expect(page.locator("html")).to_have_attribute("data-shown", "anew")
    assert page.evaluate(CHANGED) == []


def away_and_back(page, app, meanwhile=lambda: None):
    """Open another page, let something happen, and press Back."""
    address = page.url
    visit(page, app.url("/logs/"))
    meanwhile()
    page.go_back()
    expect(page).to_have_url(address)
    anew(page)


def edit(page):
    """Change a field of every kind on the made-up module's page."""
    for name in TEXTS:
        page.locator(f"#f-{name}").fill("7")
    page.locator("label", has=page.locator("#f-notify-off")).click()
    page.locator("label", has=page.locator("#f-digest-on")).click()
    page.locator("#f-delivery--type").select_option("folder")
    assert len(page.evaluate(CHANGED)) >= len(TEXTS) + 3


def nothing_to_save(page):
    """Save is unavailable, and says so."""
    expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status-reason")).to_have_text("No changes to save.")


def test_a_tick_never_lands_on_another_row(page, app):
    """A rule was ticked, and another stands in its place meanwhile: it isn't
    ticked, and can't be turned off or deleted by mistake."""
    add_rule("lectors@example.org", enabled=True)
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    assert any(available(page))
    away_and_back(page, app, lambda: add_rule("acolytes@example.org", enabled=True))
    expect(page.locator(".ct-check")).to_have_count(2)
    expect(page.locator(".ct-check:checked")).to_have_count(0)
    expect(page.locator("#ct-selected-rules")).to_have_text("0 selected")
    expect(page.locator("#ct-reason-rules")).to_have_text(IDLE)
    assert not any(available(page))


def test_every_ticked_row_and_the_pages_own_tick_are_gone(page, app):
    """The tickbox over the rows has no name, and belongs to the form of the
    table's actions."""
    for name in ("lectors", "ushers"):
        add_rule(f"{name}@example.org")
    visit(page, app.url(MODULE))
    page.locator("#ct-page-rules").check()
    expect(page.locator("#ct-selected-rules")).to_contain_text("2 selected")
    away_and_back(page, app)
    expect(page.locator("#ct-page-rules")).not_to_be_checked()
    assert not any(available(page))


def test_an_edit_that_was_not_saved_is_gone(page, app):
    """In every kind of field."""
    visit(page, app.url(MODULE))
    edit(page)
    away_and_back(page, app)
    expect(page.locator("#f-display_name")).to_have_value("Example Parish")
    nothing_to_save(page)


def test_a_reload_starts_again_too(page, app):
    """Firefox puts values back after Reload as well."""
    visit(page, app.url(MODULE))
    edit(page)
    page.evaluate("document.documentElement.dataset.shown = 'before'")
    page.reload()
    anew(page)
    nothing_to_save(page)


def test_an_older_choice_never_waits_to_replace_a_newer_one(page, app):
    """Somebody else saved meanwhile: the page shows that, and Save has
    nothing that would undo it. The page's revision is the newest, so the
    check for an out-of-date page couldn't help."""
    visit(page, app.url(MODULE))
    edit(page)
    newer = {"notes": "Newer", "notify": True, "digest": False, "retries": 4}
    away_and_back(page, app, lambda: save(**newer))
    expect(page.locator("#f-notes")).to_have_value("Newer")
    expect(page.locator("#f-retries")).to_have_value("4")
    expect(page.locator("#f-notify-on")).to_be_checked()
    expect(page.locator("#f-digest-off")).to_be_checked()
    nothing_to_save(page)


def test_an_older_visit_shows_the_persons_own_later_save(page, app):
    """A page is left with an edit, opened again further on, and saved there.
    Back, several steps, to the first visit shows that save."""
    visit(page, app.url(MODULE))
    page.locator("#f-notes").fill("First")
    visit(page, app.url("/logs/"))
    visit(page, app.url(MODULE))
    page.locator("#f-notes").fill("Second")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as")
    visit(page, app.url("/logs/"))
    for path in (MODULE, "/logs/", MODULE):
        page.go_back()
        expect(page).to_have_url(app.url(path))
        anew(page)
    expect(page.locator("#f-notes")).to_have_value("Second")
    nothing_to_save(page)


def test_a_rule_shows_its_saved_type(page, app):
    """A union's Type, in an item, and its own fields."""
    rule = add_rule(sources=[{"type": "ministry", "ministries": ["Lectors"]}])
    visit(page, app.url(f"{MODULE}rules/{rule}/"))
    page.locator("#f-sources--0--type").select_option("workgroup")
    page.locator("#f-sources--0--workgroup--workgroup").fill("Ushers")
    away_and_back(page, app)
    expect(page.locator("#f-sources--0--ministry--ministries")).to_be_visible()
    expect(page.locator("#f-sources--0--workgroup--workgroup")).to_be_hidden()
    nothing_to_save(page)


@pytest.mark.parametrize("path", [MODULE, "/modules/"])
def test_the_switch_shows_whether_the_module_is_on(page, app, path):
    """It was turned on and off here, and on again elsewhere."""
    visit(page, app.url(path))
    for choice in ("on", "off"):
        page.locator("label", has=page.locator(f"#switch-{NAME}-{choice}")).click()
        expect(page.locator(f"#switch-status-{NAME}")).to_contain_text(f"is {choice}.")
    away_and_back(
        page, app, lambda: storage.set_module_enabled(NAME, True, actor=ADMIN)
    )
    expect(page.locator(f"#switch-{NAME}-on")).to_be_checked()


@pytest.mark.parametrize("section", list(REFILLED))
def test_a_settings_section_starts_again(page, app, settings_page, section):  # noqa: F811
    """Settings' own form, and its Save."""
    url, field, value, button = REFILLED[section]
    visit(page, app.url(url))
    control = page.locator(f"#{field}")
    saved = control.input_value()
    if section == "parish":
        control.select_option(value)
    else:
        control.fill(value)
    away_and_back(page, app)
    expect(control).to_have_value(saved)
    expect(page.locator(f"#{button}")).to_have_attribute("aria-disabled", "true")


def test_settings_show_what_was_saved_meanwhile(page, app, settings_page):  # noqa: F811
    """An older number doesn't wait to replace the newer one."""
    url, field, value, _ = REFILLED["logs"]
    visit(page, app.url(url))
    page.locator(f"#{field}").fill(value)

    def saved():
        """Somebody else saves another number."""
        CoreSettings.load()
        CoreSettings.objects.update(log_max_age_days=55)

    away_and_back(page, app, saved)
    expect(page.locator(f"#{field}")).to_have_value("55")


def test_the_wizards_provider_starts_again(page, app):
    """The saved provider and its fields, not the other that was chosen."""
    visit(page, claimed(page.context, app, "provider"))
    page.locator("label", has=page.locator("#w-kind-entra")).click()
    expect(page.locator("#w-tenant")).to_be_visible()
    page.goto(app.url("/setup/left/"))
    page.go_back()
    expect(page).to_have_url(app.url("/setup/provider/"))
    anew(page)
    expect(page.locator("#w-tenant")).to_be_hidden()
