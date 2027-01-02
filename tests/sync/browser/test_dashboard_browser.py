"""The Dashboard in a browser (#2214 task 10)."""

import pytest
from playwright.sync_api import expect

from parishkit.sync import scheduler

from ..planned_jobs import DOWNLOAD
from ..runs_states import STATES, FakeLoop, ended
from .conftest import ENGINES, axe_violations, visit

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
FITS = "document.documentElement.scrollWidth <= window.innerWidth"
# The words that run over into a table's next cell.
OVER = """() => [...document.querySelectorAll("#main tbody > tr > *")]
  .filter((cell) => cell.scrollWidth > cell.clientWidth)
  .map((cell) => cell.textContent)"""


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
    """At six widths, and in both schemes at the outer ones."""
    dashboard(name)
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


def test_an_alert_leads_to_where_it_is_put_right(page, dashboard):
    """A failed run's own page, with the whole reason."""
    dashboard("gone")
    page.get_by_role("link", name="Open run").click()
    expect(page.locator(".runs-steps")).to_contain_text("ParishSoft refused")
    page.go_back()
    page.get_by_role("link", name="Open Google Groups").click()
    expect(page.locator("#main h1")).to_have_text("Google Groups")
