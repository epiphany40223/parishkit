"""The Dashboard in a browser (#2214 task 10)."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync import scheduler, updates
from parishkit.sync.jobs import alerts
from parishkit.sync.jobs.models import Run, Step

from ..planned_jobs import DOWNLOAD, GROUPS, ROSTERS, setting
from ..runs_states import STATES, FakeLoop, ended
from .conftest import ENGINES, axe_violations, visit, where

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
FITS = "document.documentElement.scrollWidth <= window.innerWidth"
# The words that run over into a table's next cell.
OVER = """() => [...document.querySelectorAll("#main tbody > tr > *")]
  .filter((cell) => cell.scrollWidth > cell.clientWidth)
  .map((cell) => cell.textContent)"""
# The states that reach the end of their cell or table. They don't break, and may
# take some of the space there, which Firefox counts as running over. A module's
# cell grows with its state, so the cell alone doesn't tell.
OUTSIDE = """() => [...document.querySelectorAll("#main td .badge")]
  .filter((state) => ["td", "table"].some((each) =>
    state.getBoundingClientRect().right >
      state.closest(each).getBoundingClientRect().right - 4))
  .map((state) => state.textContent)"""
# The modules' names that reach under the state beside them.
UNDER = """() => [...document.querySelectorAll("#dash-modules tbody tr")]
  .filter((row) => {
    const name = row.querySelector("a").getBoundingClientRect();
    const state = row.querySelector(".badge").getBoundingClientRect();
    return name.right > state.left && name.bottom > state.top + 1;
  })
  .map((row) => row.textContent)"""


def ALERTS(response):
    """Whether this answers a read of the alerts."""
    return response.request.headers.get("x-parishkit-region") == "dash-alerts"


@pytest.fixture
def dashboard(page, app, settings, monkeypatch):
    """Open the page in one of the states."""
    loop = FakeLoop()
    monkeypatch.setattr(scheduler, "_loop", loop)

    def enter(name):
        """Make the state and open the page."""
        STATES[name](loop, settings)
        visit(page, app.url("/"))

    return enter


@pytest.mark.parametrize("name", STATES)
def test_each_state_passes_axe_and_fits(page, dashboard, axe_source, name):
    """Whatever the jobs do."""
    dashboard(name)
    passes(page, axe_source)


def test_what_has_stopped_passes_axe_and_fits(
    page, app, dashboard, axe_source, monkeypatch
):
    """Log retention, and a job that others need and that somebody turned off."""
    dashboard("well")
    monkeypatch.setattr(alerts, "STARTED", timezone.now() - timedelta(days=9))
    setting(DOWNLOAD, enabled=False)
    page.reload()
    expect(page.locator("#dash-alerts")).to_contain_text("no longer deleted")
    expect(page.locator("#dash-modules")).to_contain_text("ParishSoft download is off")
    passes(page, axe_source)
    visit(page, app.url("/runs/"))
    jobs = page.locator("#runs-jobs")
    expect(jobs).to_contain_text("ParishSoft download is off")
    passes(page, axe_source)


@pytest.mark.parametrize("held", [True, False])
def test_an_update_that_failed_passes_axe_and_fits(
    page, dashboard, axe_source, settings, tmp_path, monkeypatch, held
):
    """One that a person has to finish, and a release that could not be installed."""
    monkeypatch.setattr(updates, "VERSION", "1.0.0")
    failed = {"release": "sync-v2.0.0", "time": "2027-01-02T09:10:00Z"}
    said = {"format": 1, "held_for_person": held, "failed": failed}
    settings.SYNC_UPDATE_STATUS = tmp_path / "update-status.json"
    settings.SYNC_UPDATE_STATUS.write_text(json.dumps(said))
    dashboard("well")
    words = "did not finish" if held else "could not be installed on"
    expect(page.locator("#dash-alerts")).to_contain_text(words)
    passes(page, axe_source)


def passes(page, axe_source):
    """At six widths, and in both schemes at the outer ones."""
    for width in (1440, 1280, 1024, 768, 640, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate(FITS) and page.evaluate(OVER) == []
        for scheme in ("light", "dark") if width in (1440, 320) else ():
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            assert axe_violations(page, axe_source) == []


def test_it_updates_itself(page, dashboard):
    """An alert goes once the job went well, and the run is listed. What the
    person is at stays where it is."""
    dashboard("failed")
    expect(page.locator("#dash-alerts .notice")).to_have_count(1)
    runs = page.locator("#dash-recent tbody tr")
    first = runs.first.inner_text()
    link = page.locator("#dash-module-google-groups")
    link.focus()
    ended((DOWNLOAD, "succeeded", 4, {}))
    well = "Nothing needs your attention."
    expect(page.locator("#dash-alerts")).to_contain_text(well, timeout=15_000)
    expect(runs.first).not_to_have_text(first, timeout=15_000)
    expect(link).to_be_focused()


def notice(page, key, what="bad"):
    """An alert by its job: that it went badly, or was ``cut`` off."""
    return page.locator(f"#dash-notice-{what}-{key.module}-{key.job}")


def test_only_an_alert_that_changed_is_drawn_again(page, dashboard):
    """The others stay as they are, and the focus in one of them, so that a
    screen reader says only what is new."""
    dashboard("failed")
    page.evaluate("document.querySelector('#dash-alerts .notice').kept = true")
    link = notice(page, DOWNLOAD).get_by_role("link")
    link.focus()
    ended((GROUPS, "failed", 4, {"reason": "No answer."}))
    expect(notice(page, GROUPS)).to_be_visible(timeout=15_000)
    expect(link).to_be_focused()
    first = "document.querySelector('#dash-alerts .notice').kept === true"
    assert page.evaluate(first)
    ended((DOWNLOAD, "failed", 4, {"reason": "Another reason."}))
    expect(notice(page, DOWNLOAD)).to_contain_text("Another reason.", timeout=15_000)
    assert not page.evaluate(first)
    expect(link).to_be_focused()
    expect(page.locator("#dash-alerts .notice")).to_have_count(2)
    ended((GROUPS, "succeeded", 4, {}), (DOWNLOAD, "succeeded", 4, {}))
    expect(page.locator("#dash-all-clear")).to_be_visible(timeout=15_000)
    expect(page.locator("#dash-alerts .notice")).to_have_count(0)


def test_a_new_alert_in_red_goes_above_the_others(page, dashboard):
    """Also where it comes to a page that is open."""
    dashboard("well")
    ended((GROUPS, "interrupted", 4, {"reason": "Sync was stopped."}))
    expect(notice(page, GROUPS, "cut")).to_be_visible(timeout=15_000)
    ended((ROSTERS, "failed", 4, {"reason": "No answer."}))
    expect(notice(page, ROSTERS)).to_be_visible(timeout=15_000)
    titles = page.locator("#dash-alerts .notice-title")
    expect(titles).to_contain_text(
        ["Ministry rosters sync failed", "Google Groups sync was interrupted"]
    )


def test_an_alert_waits_for_a_press_to_end(page, dashboard):
    """It moves what is below it, but not while a button is down there."""
    dashboard("well")
    page.locator("#dash-modules-h").hover()
    page.mouse.down()
    at = where(page, ["#dash-module-google-groups"])
    with page.expect_response(ALERTS, timeout=15_000):
        ended((GROUPS, "failed", 4, {"reason": "No answer."}))
    with page.expect_response(ALERTS, timeout=15_000):
        pass
    assert where(page, ["#dash-module-google-groups"]) == at
    expect(notice(page, GROUPS)).to_have_count(0)
    page.mouse.up()
    expect(notice(page, GROUPS)).to_be_visible(timeout=15_000)


@pytest.mark.parametrize("width", [1280, 320])
def test_a_step_that_starts_or_ends_moves_nothing(page, dashboard, width):
    """Running now has one height with a step that runs, with the next one
    about to start, and with nothing to do."""
    page.set_viewport_size({"width": width, "height": 900})
    dashboard("running")
    part = page.locator("#dash-running")
    height = part.bounding_box()["height"]
    step = Step.objects.get(state="running")
    Step.objects.filter(pk=step.pk).update(state="succeeded", ended_at=timezone.now())
    expect(part).to_contain_text("Starts next.", timeout=15_000)
    assert part.bounding_box()["height"] == height
    Step.objects.filter(run=step.run_id).update(
        state="succeeded", ended_at=timezone.now()
    )
    Run.objects.filter(pk=step.run_id).update(
        ended_at=timezone.now(), outcome="succeeded"
    )
    expect(part).to_contain_text("Nothing is running.", timeout=15_000)
    assert part.bounding_box()["height"] == height


def test_long_words_and_large_text_fit(page, dashboard):
    """An address in an alert breaks, and at 320 px and 200% no name goes
    under its module's state."""
    dashboard("well")
    ended((GROUPS, "failed", 4, {"reason": f"No answer for {'x' * 90}."}))
    page.reload()
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate(FITS)
        over = "(el) => el.scrollWidth > el.clientWidth"
        assert not page.locator("#dash-alerts .notice-body").evaluate(over)
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    assert page.evaluate(FITS) and page.evaluate(OUTSIDE) == []
    assert page.evaluate(UNDER) == []


def test_an_alert_leads_to_where_it_is_put_right(page, dashboard):
    """A failed run's own page, with the whole reason."""
    dashboard("gone")
    page.get_by_role("link", name="Open run").click()
    expect(page.locator(".runs-steps")).to_contain_text("ParishSoft refused")
    page.go_back()
    page.get_by_role("link", name="Open Google Groups").click()
    expect(page.locator("#main h1")).to_have_text("Google Groups")
