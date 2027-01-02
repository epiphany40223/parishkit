"""The Schedule tab in a browser (#2214 task 11): choosing by using a field, what
a choice means, saving one job beside another, and the module's own values.

Sync UI spec, "Configuration form"; UI-R-010 to UI-R-016, UI-A-002.
"""

import pytest
from playwright.sync_api import expect

from parishkit.sync import scheduler
from parishkit.sync.jobs import settings as job_settings
from parishkit.sync.modules.models import ModuleState

from ..planned_jobs import CONTACTS, DOWNLOAD, GROUPS, REPORT, setting
from ..runs_states import FakeLoop
from .conftest import ENGINES, axe_violations, visit
from .test_back_forms_browser import SETTLED, away_and_back

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
TAB = "/modules/google-groups/?tab=schedule"
TWO = "/modules/constant-contact/?tab=schedule"


@pytest.fixture(autouse=True)
def modules_on(planned, monkeypatch):
    """The modules are on, and nothing starts."""
    monkeypatch.setattr(scheduler, "_loop", FakeLoop())
    for key in (DOWNLOAD, GROUPS, CONTACTS):
        ModuleState.objects.create(module=key.module, enabled=True)


def chosen(page, job="sync"):
    """The choice that is made."""
    return page.locator(f'#sched-form-{job} [name="kind"]:checked')


def height_on_page(element):
    """How far down the page it is, however far the page is scrolled."""
    return element.evaluate("(it) => it.getBoundingClientRect().top + scrollY")


def test_a_field_that_is_used_chooses_its_phrase(page, app):
    """And says what that means and when it would run next, moving nothing."""
    setting(GROUPS, schedule="every 4h")
    visit(page, app.url(TAB))
    save = page.locator("#sched-save-sync")
    expect(chosen(page)).to_have_value("hours")
    expect(save).to_have_attribute("aria-disabled", "true")
    top = height_on_page(save)
    page.fill("#sched-sync-daily_at", "06:30")
    expect(chosen(page)).to_have_value("daily")
    expect(page.locator("#sched-means-sync .sched-next")).to_contain_text(
        "If you save this, it runs next"
    )
    expect(page.locator("#sched-means-sync")).to_contain_text("at 6:30 AM")
    expect(save).not_to_have_attribute("aria-disabled", "true")
    assert abs(height_on_page(save) - top) < 0.5


def test_back_to_what_is_saved_by_typing_it(page, app):
    """The phrase is chosen before the form is compared: nothing is left to save."""
    setting(GROUPS, schedule="every 4h")
    visit(page, app.url(TAB))
    save = page.locator("#sched-save-sync")
    page.check("#sched-sync-kind-daily")
    expect(save).not_to_have_attribute("aria-disabled", "true")
    page.fill("#sched-sync-hours", "4")
    expect(chosen(page)).to_have_value("hours")
    expect(save).to_have_attribute("aria-disabled", "true")


def test_back_after_edits_shows_what_is_saved(page, app):
    """And leaves nothing to save, which would turn the job off (UI-R-027)."""
    setting(GROUPS, schedule="every 4h")
    page.add_init_script(SETTLED)
    page.on("dialog", lambda dialog: dialog.accept())
    visit(page, app.url(TAB))
    save = page.locator("#sched-save-sync")
    page.locator("label", has=page.locator("#sched-sync-off")).click()
    page.fill("#sched-sync-daily_at", "06:30")
    page.locator("#sched-sync-day").select_option("fri")
    page.click("#sched-form-sync summary")
    page.fill("#sched-sync-timeout", "20")
    expect(save).not_to_have_attribute("aria-disabled", "true")
    away_and_back(page, app)
    expect(page.locator("#sched-sync-on")).to_be_checked()
    expect(save).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#sched-status-sync-reason")).to_have_text(
        "No changes to save."
    )


@pytest.mark.parametrize("width", [320, 390, 1280])
@pytest.mark.parametrize("enabled", [True, False])
def test_no_choice_moves_save(page, app, width, enabled):
    """What a choice means is longer for some than for others, and longer still
    while the module is off."""
    ModuleState.objects.filter(module=GROUPS.module).update(enabled=enabled)
    page.set_viewport_size({"width": width, "height": 800})
    visit(page, app.url(TAB))
    save, means = page.locator("#sched-save-sync"), page.locator("#sched-means-sync")
    top = height_on_page(save)
    for field, value, told in (
        ("#sched-sync-hours", "4", "8:00 PM"),
        ("#sched-sync-minutes", "50", "1:40 AM"),
        ("#sched-sync-daily_at", "12:30", "at 12:30 PM"),
        ("#sched-sync-weekly_at", "12:35", "at 12:35 PM"),
    ):
        page.fill(field, value)
        expect(means).to_contain_text(told)
        assert abs(height_on_page(save) - top) < 0.5, field
    page.locator("label", has=page.locator("#sched-sync-off")).click()
    expect(means).to_contain_text("it no longer runs")
    assert abs(height_on_page(save) - top) < 0.5


@pytest.mark.parametrize("zone", ["America/New_York", "America/Detroit", "Asia/Tokyo"])
def test_the_parishs_zone_is_named_where_the_browsers_is_another(
    browser_engine, app, zone
):
    """Next to a last run that the browser tells on its own clock. It stays so
    after the job's state was read again."""
    context = browser_engine.new_context(timezone_id=zone)
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(TAB))
        words = page.locator("#sched-state-sync [data-sched-zone]")
        for hours in ("3", "6"):
            expect(words).to_have_text("Eastern (New York)")
            expect(words).to_be_visible(visible=zone == "Asia/Tokyo")
            page.fill("#sched-sync-hours", hours)
            page.click("#sched-save-sync")
            expect(page.locator("#sched-status-sync-outcome")).to_have_text("Saved.")
    finally:
        context.close()


def test_a_schedule_that_an_update_made_unusable(page, app):
    """Save is ready to keep the module's own one, and takes the words away.
    Leaving asks nothing, as nothing was typed."""
    setting(GROUPS, schedule="0 */4 * * *")
    visit(page, app.url(TAB))
    words = page.locator(".sched-unusable")
    save = page.locator("#sched-save-sync")
    expect(words).to_contain_text("The saved schedule can't be used any more")
    expect(save).not_to_have_attribute("aria-disabled", "true")
    visit(page, app.url("/runs/"))
    visit(page, app.url(TAB))
    page.click("#sched-save-sync")
    expect(page.locator("#sched-status-sync-outcome")).to_have_text("Saved.")
    expect(words).to_have_count(0)
    expect(save).to_have_attribute("aria-disabled", "true")


def test_save_in_place(page, app):
    """The next run follows, the focus stays, and nothing is left to save."""
    visit(page, app.url(TAB))
    page.fill("#sched-sync-daily_at", "06:30")
    page.locator("#sched-save-sync").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#sched-status-sync-outcome")).to_have_text("Saved.")
    expect(page.locator("#sched-state-sync")).to_contain_text("at 6:30 AM")
    expect(page.locator("#sched-save-sync")).to_be_focused()
    expect(page.locator("#sched-save-sync")).to_have_attribute("aria-disabled", "true")
    assert job_settings.saved(GROUPS).schedule == "daily 06:30"


def test_a_save_leaves_the_other_jobs_edits(page, app):
    """Each job has its own form."""
    visit(page, app.url(TWO))
    page.fill("#sched-unsubscribed-report-hours", "6")
    page.fill("#sched-sync-hours", "2")
    page.click("#sched-save-sync")
    expect(page.locator("#sched-status-sync-outcome")).to_have_text("Saved.")
    expect(page.locator("#sched-unsubscribed-report-hours")).to_have_value("6")
    expect(chosen(page, "unsubscribed-report")).to_have_value("hours")
    assert job_settings.saved(REPORT).schedule == "weekly mon 06:00"


def test_a_refused_value_and_another_choice(page, app):
    """It is marked. Once another phrase is chosen, the mark counts no more."""
    visit(page, app.url(TAB))
    page.fill("#sched-sync-minutes", "90")
    page.click("#sched-save-sync")
    error = page.locator("#sched-sync-minutes-error")
    expect(error).to_contain_text("from 1 to 59")
    expect(page.locator("#sched-sync-minutes")).to_have_value("90")
    page.check("#sched-sync-kind-daily")
    expect(error).to_be_empty()
    expect(chosen(page)).to_have_value("daily")
    page.click("#sched-save-sync")
    expect(page.locator("#sched-status-sync-outcome")).to_have_text("Saved.")


def test_the_modules_own_values(page, app):
    """They are filled in, a mark goes, and only Save stores them."""
    setting(GROUPS, schedule="daily 07:00", timeout=1200)
    visit(page, app.url(TAB))
    page.fill("#sched-sync-minutes", "90")
    page.click("#sched-save-sync")
    expect(page.locator("#sched-sync-minutes-error")).not_to_be_empty()
    page.click("#sched-own-sync")
    line = page.locator("#sched-status-sync-outcome")
    expect(line).to_have_text("Filled in. Save to use them.")
    expect(chosen(page)).to_have_value("hours")
    expect(page.locator("#sched-sync-hours")).to_have_value("1")
    expect(page.locator("#sched-sync-timeout")).to_have_value("10")
    expect(page.locator("#sched-sync-minutes-error")).to_be_empty()
    assert job_settings.saved(GROUPS).schedule == "daily 07:00"
    page.click("#sched-save-sync")
    expect(line).to_have_text("Saved.")
    assert job_settings.saved(GROUPS).schedule == "every 1h"
    page.click("#sched-own-sync")
    expect(line).to_have_text("These are the defaults already.")


def test_the_modules_own_values_say_what_they_mean(page, app):
    """As any other edit does."""
    setting(GROUPS, schedule="daily 07:00")
    visit(page, app.url(TAB))
    means = page.locator("#sched-means-sync")
    expect(means).not_to_contain_text("If you save this")
    page.click("#sched-own-sync")
    expect(means).to_contain_text("If you save this")


def test_unsaved_edits_are_asked_about(page, app):
    """As in every form of a module's page (UI-R-016)."""
    visit(page, app.url(TAB))
    page.fill("#sched-sync-hours", "2")
    page.locator("nav a", has_text="Runs").first.click()
    expect(page.get_by_role("dialog")).to_be_visible()
    expect(page).to_have_url(app.url(TAB))


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_axe(page, app, axe_source, scheme):
    """With an error shown and the limits open."""
    page.emulate_media(color_scheme=scheme)
    visit(page, app.url(TAB))
    page.click("#sched-form-sync summary")
    page.fill("#sched-sync-timeout", "0")
    page.click("#sched-save-sync")
    expect(page.locator("#sched-sync-timeout-error")).not_to_be_empty()
    assert axe_violations(page, axe_source) == []
