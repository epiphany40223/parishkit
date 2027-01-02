"""The Past runs page and a run's own page in a browser (#2214 task 10)."""

import re

import pytest
from playwright.sync_api import expect

from parishkit.sync.jobs import history
from parishkit.sync.jobs.models import Run

from ..runs_states import STATES, FakeLoop
from .conftest import ENGINES, axe_violations, visit, where

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]
FITS = "document.documentElement.scrollWidth <= window.innerWidth"
# The words of a run that run over into the next cell.
OVER = """() => [...document.querySelectorAll(".runs-past tbody > tr > *")]
  .filter((cell) => cell.scrollWidth > cell.clientWidth)
  .map((cell) => cell.textContent)"""
ROWS = "#history tbody tr"
LINE = "#history-line"
NO_RELOAD = "window.kept = true"
KEPT = "window.kept === true"


@pytest.fixture
def past(page, app, settings):
    """Open the page with the runs of a state."""

    def enter(name="past", path="/runs/past/"):
        """Make the state and open the page, or the last run's own."""
        STATES[name](FakeLoop(), settings)
        if path == "run":
            path = f"/runs/{Run.objects.latest('pk').pk}/"
        visit(page, app.url(path))

    return enter


@pytest.mark.parametrize(
    "name, path",
    [("past", "/runs/past/"), ("nothing", "/runs/past/"), ("failed", "run")],
)
def test_each_page_passes_axe_and_fits(page, past, axe_source, name, path):
    """At six widths, and in both schemes at the outer ones."""
    past(name, path)
    for width in (1440, 1280, 1024, 768, 640, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate(FITS) and page.evaluate(OVER) == []
        for scheme in ("light", "dark") if width in (1440, 320) else ():
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            assert axe_violations(page, axe_source) == []


def test_a_filter_applies_as_it_is_changed(page, past):
    """In place: the filter keeps the focus, and a reload shows the same."""
    past()
    page.evaluate(NO_RELOAD)
    before = where(page, ["#history-job", "#history"])
    job, result = page.locator("#history-job"), page.locator("#history-result")
    job.focus()
    job.select_option("constant-contact.sync")
    expect(page).to_have_url(re.compile(r"/runs/past/\?job=constant-contact\.sync$"))
    expect(job).to_be_focused()
    result.select_option("badly")
    expect(page).to_have_url(re.compile(r"\?job=constant-contact\.sync&result=badly$"))
    expect(page.locator(f"{ROWS} .badge").first).to_be_visible()
    assert "Succeeded" not in page.locator("#history").inner_text()
    expect(page.locator(LINE)).to_have_text("")
    assert where(page, ["#history-job", "#history"]) == before
    assert page.evaluate(KEPT)
    shown = page.locator("#history").inner_text()
    page.reload()
    assert page.locator("#history").inner_text() == shown
    expect(result).to_have_value("badly")
    result.select_option("skipped")
    expect(page.locator("#history")).to_contain_text("The run as a whole: failed")
    result.select_option("cancelled")
    expect(page.locator("#history")).to_contain_text("No run matches")


@pytest.fixture
def held(page):
    """The requests for the list, each kept until the test lets it go on."""
    kept = []
    page.route(re.compile(r"/runs/past/\?"), lambda route: kept.append(route))
    return kept


def sent(page, held, count):
    """Wait, 10 s at most, until this many requests are kept, and return what
    the last one asks for."""
    for _ in range(200):
        if len(held) >= count:
            break
        page.wait_for_timeout(50)
    assert len(held) == count
    return held[-1].request.url.partition("?")[2]


def test_two_quick_changes_both_apply(page, past, held):
    """The second waits for the first one's answer, however slow. What can't
    be answered isn't asked for again."""
    past()
    page.locator("#history-job").select_option("constant-contact.sync")
    assert sent(page, held, 1) == "job=constant-contact.sync&result="
    page.locator("#history-result").select_option("badly")
    page.wait_for_timeout(200)
    assert len(held) == 1
    held[0].continue_()
    assert sent(page, held, 2) == "job=constant-contact.sync&result=badly"
    held[1].continue_()
    expect(page).to_have_url(re.compile(r"\?job=constant-contact\.sync&result=badly$"))
    assert "Succeeded" not in page.locator("#history").inner_text()
    page.locator("#history-result").select_option("well")
    sent(page, held, 3)
    held[2].abort()
    expect(page.locator(LINE)).not_to_have_text("Loading runs…")
    page.wait_for_timeout(300)
    assert len(held) == 3
    assert page.locator(LINE).inner_text().strip()


def test_a_page_asked_for_before_the_filter_changed(page, past, held):
    """Its late answer doesn't stay: the list is what the filters say."""
    past()
    page.locator("#history-older").click()
    assert sent(page, held, 1).startswith("before=")
    page.locator("#history-job").select_option("constant-contact.sync")
    sent(page, held, 2)
    held[1].continue_()
    expect(page).to_have_url(re.compile(r"\?job=constant-contact\.sync$"))
    held[0].continue_()
    assert sent(page, held, 3) == "job=constant-contact.sync&result="
    held[2].continue_()
    expect(page).to_have_url(re.compile(r"\?job=constant-contact\.sync$"))
    page.wait_for_timeout(300)
    assert len(held) == 3


def test_older_after_a_filter_that_failed(page, past, held):
    """The list is seen from its start, and is then what the filters say."""
    past()
    page.locator("#history-job").select_option("google-groups.sync")
    sent(page, held, 1)
    held[0].abort()
    expect(page.locator(LINE)).not_to_have_text("Loading runs…")
    page.locator("#history-older").click()
    assert sent(page, held, 2).startswith("before=")
    held[1].continue_()
    assert sent(page, held, 3) == "job=google-groups.sync&result="
    held[2].continue_()
    expect(page).to_have_url(re.compile(r"\?job=google-groups\.sync$"))
    expect(page.locator(ROWS).first).to_be_in_viewport()


def test_older_and_newer(page, past):
    """A page at a time, in place, with its address; the button keeps the
    focus, also where it can't be used any more. The list is then seen from
    its start."""
    past()
    page.evaluate(NO_RELOAD)
    newer, older = page.locator("#history-newer"), page.locator("#history-older")
    first = page.locator(ROWS).first.inner_text()
    expect(page.locator(ROWS)).to_have_count(history.PAGE)
    expect(newer).to_have_attribute("aria-disabled", "true")
    older.click()
    expect(page).to_have_url(re.compile(r"\?before=\d+$"))
    expect(older).to_have_attribute("aria-disabled", "true")
    expect(older).to_be_focused()
    assert 0 < page.locator(ROWS).count() < history.PAGE
    expect(page.locator(ROWS).first).to_be_in_viewport()
    newer.click()
    expect(page).to_have_url(re.compile(r"/runs/past/$"))
    expect(newer).to_be_focused()
    expect(page.locator(ROWS).first).to_be_in_viewport()
    assert page.locator(ROWS).first.inner_text() == first
    assert page.evaluate(KEPT)


def test_from_a_row_to_its_run_and_its_log(page, past):
    """And back to the list."""
    past("failed")
    page.locator(f"{ROWS} a").first.click()
    expect(page.locator("#main h1")).to_have_text(re.compile(r"^Run \d+$"))
    expect(page.locator(".runs-steps")).to_contain_text("ParishSoft refused")
    page.get_by_role("link", name="Logs of this run").click()
    expect(page.locator("#logs-viewer")).to_contain_text("401 Unauthorized")
    page.go_back()
    page.get_by_role("link", name="All past runs").click()
    expect(page.locator("#main h1")).to_have_text("Past runs")
