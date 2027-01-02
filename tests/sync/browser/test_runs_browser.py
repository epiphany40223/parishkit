"""The Runs page in a browser (#2214 task 8): its four self-updating regions,
what its buttons do, and that nothing jumps (UI-R-011, UI-R-012). No job runs:
``runs_states`` writes the rows, and a made-up scheduler cancels in them."""

import itertools
import re
from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync import scheduler
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import catalog, views
from parishkit.sync.jobs.models import JobCrashes, Run

from ..planned_jobs import CONTACTS, DOWNLOAD, GROUPS, ROSTERS
from ..runs_states import PAT, STATES, FakeLoop, failed_download, logged, run_of
from .conftest import ENGINES, axe_violations, visit, where

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]

LINE = "#runs-line"
FOCUSED = "document.activeElement.id"
# The page is no wider than its window.
FITS = "document.documentElement.scrollWidth <= window.innerWidth"


@pytest.fixture
def runs(page, app, settings, monkeypatch):
    """Open the page in one of its states; gives what the state returns."""
    loop = FakeLoop()
    monkeypatch.setattr(scheduler, "_loop", loop)

    def enter(name):
        """Make the state and open the page."""
        made = STATES[name](loop, settings)
        visit(page, app.url("/runs/"))
        return made

    return enter


def run_button(key):
    """A job's Run now."""
    return f"#runs-run-{key.module}-{key.job}"


def still():
    """Every job's Run now, and the headings under the table."""
    jobs = [run_button(key) for key in catalog.entries()]
    return [*jobs, "#runs-now-h"]


def end(run):
    """Every step of a run ends well, a minute after it was queued."""
    at = run.queued_at + timedelta(minutes=1)
    run.steps.filter(ended_at=None).update(
        state="succeeded", started_at=run.queued_at, ended_at=at, progress={}
    )
    Run.objects.filter(pk=run.pk).update(ended_at=at, outcome="succeeded")


@pytest.mark.parametrize("name", STATES)
def test_each_state_passes_axe_and_fits(page, runs, axe_source, name):
    """At both widths and in both schemes. A region without its line, or other
    markup that sync.js reports, fails too (``watch``)."""
    runs(name)
    for width in (1440, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate(FITS)
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            assert axe_violations(page, axe_source) == []


WIDTHS = pytest.mark.parametrize("width", [1440, 1280, 1024, 640, 320])
# The table's buttons and links that are not wholly in the window, and the
# lines of a state's time that are cut.
CUT = """() => [
  ...[...document.querySelectorAll("#runs-jobs button, #runs-jobs a")].filter((el) => {
    const box = el.getBoundingClientRect();
    const wrap = document.getElementById("runs-jobs-box").getBoundingClientRect();
    return box.left < wrap.left || box.right > wrap.right;
  }),
  ...[...document.querySelectorAll("#runs-jobs .runs-line:nth-child(2)")].filter(
    (el) => el.scrollWidth > el.clientWidth),
].map((el) => el.textContent)"""


@WIDTHS
def test_a_failed_download_moves_no_button(page, runs, width):
    """Every job that needs its data is skipped at once, each with its reason
    and a link, while a person may be about to press Run now."""
    page.set_viewport_size({"width": width, "height": 900})
    runs("well")
    before = where(page, still())
    failed_download()
    expect(page.locator("#runs-jobs")).to_contain_text(
        "ParishSoft download failed: ", timeout=15_000
    )
    assert page.locator("#runs-jobs [id^=runs-log-]").count() == 4
    assert where(page, still()) == before
    assert page.evaluate(CUT) == []


@WIDTHS
def test_every_state_takes_the_same_place(page, runs, width):
    """Also with a long reason, one that can't be stopped, a pause, and the
    longest time."""
    page.set_viewport_size({"width": width, "height": 900})
    runs("well")
    before = where(page, still())
    last_year = timezone.now() - timedelta(days=366)
    run = Run.objects.latest("pk")
    step = run.steps.filter(job=GROUPS.job, module=GROUPS.module)
    step.update(
        reason="Words that go on. " * 20,
        started_at=last_year - timedelta(hours=10, minutes=12),
        ended_at=last_year,
    )
    for state in ("failed", "timed_out", "skipped", "interrupted", "cancelled"):
        step.update(state=state)
        page.reload()
        assert where(page, still()) == before, state
        assert page.evaluate(CUT) == [], state
    # It runs again, with that as its last time.
    step.update(state="interrupted")
    again = run_of((GROUPS, "running", 0, {}), actor=PAT)
    JobCrashes.objects.create(
        module=GROUPS.module, job=GROUPS.job, paused_at=timezone.now()
    )
    for stuck in (False, True):
        again.steps.update(stuck=stuck)
        page.reload()
        expect(page.locator("#runs-on-google-groups-sync")).to_be_visible()
        assert where(page, still()) == before, stuck
        assert page.evaluate(CUT) == [], stuck


def test_text_twice_as_large_fits_a_phone(page, runs):
    """Nothing makes the page scroll sideways."""
    page.set_viewport_size({"width": 320, "height": 900})
    runs("failed")
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    assert page.evaluate(FITS)
    box = page.locator("#runs-jobs-box")
    assert box.evaluate("(el) => el.scrollWidth - el.clientWidth") == 0


@WIDTHS
def test_run_now(page, runs, width):
    """The line says what was done, the button keeps the focus and gives its
    reason, and the run is in line by the next read. Nothing moves."""
    page.set_viewport_size({"width": width, "height": 900})
    runs("well")
    before = where(page, still())
    page.locator(run_button(CONTACTS)).click()
    expect(page.locator(LINE)).to_contain_text("was put in line.")
    run = Run.objects.latest("pk")
    expect(page.locator(LINE)).to_have_text(f"Run {run.pk} was put in line.")
    expect(page.locator(run_button(CONTACTS))).to_have_attribute(
        "aria-disabled", "true"
    )
    assert page.evaluate(FOCUSED) == run_button(CONTACTS)[1:]
    expect(page.locator("#runs-waiting")).to_contain_text("Next in line.")
    assert where(page, still()) == before
    # Pressed again, it says why it does nothing.
    page.locator(run_button(CONTACTS)).click(force=True)
    expect(page.locator("#runs-why-constant-contact-sync")).to_contain_text(
        "It is in line."
    )
    assert Run.objects.latest("pk") == run


def test_a_job_that_starts_and_ends_moves_nothing(page, runs):
    """The page reads that by itself."""
    runs("well")
    before = where(page, still())
    run = run_of((GROUPS, "running", 0, {}), actor=PAT)
    row = page.locator("tr", has=page.locator(run_button(GROUPS)))
    expect(row).to_contain_text("Last: succeeded", timeout=15_000)
    expect(page.locator("#runs-now-h")).to_have_text("Running now", timeout=15_000)
    # Counted in the browser (runs.js), from when the step started.
    expect(page.locator("#runs-steps time")).to_have_text(
        re.compile(r"^(\d+ min )?\d+ s$"), timeout=15_000
    )
    assert where(page, still()) == before
    end(run)
    expect(page.locator("#runs-now-h")).to_have_text("Last run", timeout=15_000)
    expect(row).to_contain_text("took 1 min 0 s", timeout=15_000)
    assert where(page, still()) == before


def test_cancel_run(page, runs):
    """It asks first. Then the run says "Cancel requested", Cancel run keeps
    the focus with its reason, and only the run's end says how it ended."""
    run = runs("running")
    button = page.locator(f"#runs-cancel-{run.pk}")
    button.click()
    dialog = page.locator(f"#runs-now-cancel-dialog-{run.pk}")
    expect(dialog).to_contain_text("what it has changed stays changed")
    dialog.get_by_role("button", name="Keep running").click()
    expect(dialog).to_be_hidden()
    run.refresh_from_db()
    assert run.cancel_at is None
    button.click()
    page.locator(f"#runs-now-cancel-yes-{run.pk}").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#runs-now")).to_contain_text("Cancel requested")
    expect(page.locator(f"#runs-cancel-line-{run.pk}")).to_contain_text(
        f"Cancel of run {run.pk} requested."
    )
    expect(button).to_have_attribute("aria-disabled", "true")
    assert page.evaluate(FOCUSED) == f"runs-cancel-{run.pk}"
    assert "Cancelled" not in page.locator("main").inner_text()
    end(run)
    # The button that had the focus is gone, and the page doesn't wait for it.
    expect(page.locator("#runs-now")).to_contain_text("Succeeded", timeout=15_000)
    assert page.evaluate(FOCUSED) == "runs-now-h"


def test_a_run_in_line_starts_while_its_cancel_has_the_focus(page, runs):
    """It moves to the part above, and the heading it left has the focus."""
    run = runs("waiting")
    page.locator(f"#runs-cancel-{run.pk}").focus()
    for other in Run.objects.filter(ended_at=None).exclude(pk=run.pk):
        end(other)
    now = timezone.now()
    run.steps.filter(position=1).update(state="running", started_at=now)
    Run.objects.filter(pk=run.pk).update(started_at=now)
    expect(page.locator("#runs-waiting")).to_contain_text(
        "No run is waiting.", timeout=15_000
    )
    assert page.evaluate(FOCUSED) == "runs-waiting-h"
    expect(page.locator("#runs-now")).to_contain_text(
        "Constant Contact sync", timeout=15_000
    )


def test_cancel_a_run_in_line(page, runs):
    """It is gone at once: the heading has the focus, and the line says so."""
    run = runs("waiting")
    page.locator(f"#runs-cancel-{run.pk}").click()
    expect(page.locator(f"#runs-waiting-cancel-dialog-{run.pk}")).to_contain_text(
        "nothing has been changed"
    )
    page.locator(f"#runs-waiting-cancel-yes-{run.pk}").click()
    expect(page.locator("#runs-waiting")).to_contain_text("No run is waiting.")
    expect(page.locator(LINE)).to_have_text(f"Run {run.pk} was cancelled.")
    assert page.evaluate(FOCUSED) == "runs-waiting-h"


def test_turn_back_on(page, runs):
    """Run now beside it, which stays, takes the focus."""
    runs("paused")
    page.locator("#runs-on-rosters-sync").click()
    expect(page.locator(LINE)).to_have_text("Ministry rosters sync was turned back on.")
    expect(page.locator("#runs-on-rosters-sync")).to_have_count(0)
    assert page.evaluate(FOCUSED) == run_button(ROSTERS)[1:]


@pytest.mark.parametrize("focused", ["#runs-on-rosters-sync", "#runs-log-rosters-sync"])
def test_someone_else_changes_what_has_the_focus(page, runs, focused):
    """Turn back on, pressed by another person, or a link whose job then went
    well: the page shows the news, and the heading has the focus."""
    runs("paused")
    page.locator(focused).focus()
    JobCrashes.objects.all().delete()
    run_of((ROSTERS, "succeeded", 9, {}), actor=PAT)
    expect(page.locator(focused)).to_have_count(0, timeout=15_000)
    assert page.evaluate(FOCUSED) == "runs-jobs-h"


def test_someone_else_cancels_a_run_in_line(page, runs):
    """While the focus is on its Cancel run."""
    run = runs("waiting")
    page.locator(f"#runs-cancel-{run.pk}").focus()
    scheduler.cancel(run, "sam@example.org")
    expect(page.locator("#runs-waiting")).to_contain_text(
        "No run is waiting.", timeout=15_000
    )
    assert page.evaluate(FOCUSED) == "runs-waiting-h"


def test_a_run_starts_while_the_person_is_asked_about_it(page, runs):
    """The question stays, with what it said. Cancel run then does nothing but
    ask again, with what is true by now."""
    run = runs("waiting")
    page.locator(f"#runs-cancel-{run.pk}").click()
    dialog = page.locator(f"#runs-waiting-cancel-dialog-{run.pk}")
    expect(dialog).to_contain_text("nothing has been changed")
    now = timezone.now()
    run.steps.filter(position=1).update(state="running", started_at=now)
    Run.objects.filter(pk=run.pk).update(started_at=now)
    page.locator(f"#runs-waiting-cancel-yes-{run.pk}").click()
    again = page.locator(f"#runs-waiting-again-dialog-{run.pk}")
    expect(again).to_contain_text("It has started meanwhile. The job that is running")
    run.refresh_from_db()
    assert run.cancel_at is None
    # Kept running, and nothing is left of the question.
    again.get_by_role("button", name="Keep running").click()
    expect(again).to_have_count(0, timeout=15_000)
    assert page.evaluate(FOCUSED) == "runs-waiting-h"


def test_a_lost_answer_is_said_in_the_open_question(page, runs):
    """Also once its run has started, and has a question in the part above."""
    run = runs("waiting")
    page.locator(f"#runs-cancel-{run.pk}").click()
    for other in Run.objects.filter(ended_at=None).exclude(pk=run.pk):
        end(other)
    now = timezone.now()
    run.steps.filter(position=1).update(state="running", started_at=now)
    Run.objects.filter(pk=run.pk).update(started_at=now)
    expect(page.locator(f"#runs-now-cancel-dialog-{run.pk}")).to_have_count(
        1, timeout=15_000
    )
    page.route("**/cancel/", lambda route: route.abort())
    page.locator(f"#runs-waiting-cancel-yes-{run.pk}").click()
    expect(page.locator(f"#runs-waiting-cancel-said-{run.pk}")).not_to_have_text(
        re.compile(r"^(Asking…)?$")
    )
    expect(page.locator(f"#runs-waiting-cancel-dialog-{run.pk}")).to_be_visible()
    expect(page.locator(f"#runs-now-cancel-said-{run.pk}")).to_have_text("")


@pytest.mark.parametrize("width", [640, 320])
def test_without_a_time_zone_the_rows_keep_their_height(page, runs, width):
    """Its words fit on one line."""
    page.set_viewport_size({"width": width, "height": 900})
    runs("well")
    before = where(page, still())
    CoreSettings.objects.update(timezone="America/Nowhere")
    page.reload()
    expect(page.locator("#runs-jobs")).to_contain_text("Time zone not chosen")
    assert where(page, still()) == before


def test_it_is_cancelled_when_asked_again(page, runs):
    """From the second question."""
    run = runs("waiting")
    page.locator(f"#runs-cancel-{run.pk}").click()
    now = timezone.now()
    run.steps.filter(position=1).update(state="running", started_at=now)
    Run.objects.filter(pk=run.pk).update(started_at=now)
    page.locator(f"#runs-waiting-cancel-yes-{run.pk}").click()
    page.locator(f"#runs-waiting-again-yes-{run.pk}").click()
    expect(page.locator(f"#runs-waiting-again-dialog-{run.pk}")).to_have_count(0)
    expect(page.locator(LINE)).to_have_text(f"Cancel of run {run.pk} requested.")
    assert page.evaluate(FOCUSED) == "runs-waiting-h"
    run.refresh_from_db()
    assert run.cancel_at is not None


def test_during_an_update(page, runs):
    """Only the run that the update waits for can be cancelled."""
    runs("updating")
    started, waits = Run.objects.filter(ended_at=None).order_by("pk")
    expect(page.locator(run_button(CONTACTS))).to_have_attribute(
        "aria-disabled", "true"
    )
    page.locator(f"#runs-cancel-{waits.pk}").click(force=True)
    expect(page.locator(f"#runs-waiting-cancel-dialog-{waits.pk}")).to_be_hidden()
    page.locator(f"#runs-cancel-{started.pk}").click()
    page.locator(f"#runs-now-cancel-yes-{started.pk}").click()
    expect(page.locator("#runs-now")).to_contain_text("Cancel requested")
    started.refresh_from_db()
    waits.refresh_from_db()
    assert started.cancel_at is not None and waits.cancel_at is None


# ---- The log -----------------------------------------------------------------

LOG_LINE = "#runs-log-line"
BELOW = "#runs-log-below"
JUMP = "#runs-log-jump"
FOLLOWING, PAUSED = "Following the latest lines.", "Paused while you read."
MANY = "Many new lines below."
SCROLL_UP = "document.getElementById('runs-log').scrollTop = 0"
READ_NOW = "document.dispatchEvent(new Event('visibilitychange'))"
NUMBERS = """[...document.querySelectorAll('.runs-log-words')]
  .map((el) => el.textContent.match(/^Line (\\d+)$/)).filter(Boolean)
  .map((found) => Number(found[1]))"""
# Notes when a scroll to the log's start has ended, which is a little after it
# is there. A browser without the event for it only says that it is there.
WATCH_START = """() => {
  const box = document.getElementById("runs-log");
  window.started = () => box.scrollTop === 0 && !("onscrollend" in window);
  box.addEventListener("scrollend", () => {
    if (box.scrollTop === 0) window.started = () => true;
  });
}"""
AT_START = "() => window.started()"
AT_END = """() => {
  const box = document.getElementById("runs-log");
  return box.scrollHeight - box.scrollTop - box.clientHeight < 2;
}"""
SCROLLED = "document.getElementById('runs-log').scrollTop"


@pytest.fixture
def log(page, runs, monkeypatch):
    """The page with a run under way that has logged lines 0 to 39, of which
    it keeps 50; gives a function that logs the next ones."""
    monkeypatch.setattr(views, "LOG_LINES", 50)
    run = runs("running")
    count = itertools.count()

    def more(number):
        """Log that many more lines."""
        logged(run, *(f"Line {next(count)}" for _ in range(number)), step=2)

    more(40)
    visit(page, page.url)
    return more


@pytest.fixture
def read(page, log):
    """The same page with a clock that can run ahead. Gives a function that
    lets the log's next read come now, in place of after its wait, and waits
    for its answer. The waits themselves are in test_polling_browser.py."""
    sent = []

    def of_the_log(request):
        """Whether the log sent it."""
        return request.headers.get("x-parishkit-region") == "runs-log"

    def ahead():
        """Run the clock until the next read is out, and no further: 20 s
        without an answer would make it a failed one."""
        with page.expect_response(lambda found: of_the_log(found.request)):
            sent.clear()
            for _ in range(36):
                if not sent:
                    page.clock.run_for(500)

    page.on("request", lambda each: of_the_log(each) and sent.append(each))
    page.clock.install()
    visit(page, page.url)
    return ahead


def last_line(page, number):
    """Wait until the newest line on the page is this one."""
    expect(page.locator(".runs-log-words").last).to_have_text(
        f"Line {number}", timeout=15_000
    )


@pytest.mark.parametrize("width", [1440, 320])
def test_the_log_follows_its_newest_line(page, log, width):
    """It opens at its end and stays there. Only its own box scrolls, and
    nothing below it moves."""
    page.set_viewport_size({"width": width, "height": 900})
    page.reload()
    page.wait_for_function(AT_END)
    before = where(page, [*still(), "#runs-log", "#runs-waiting-h"])
    log(3)
    last_line(page, 42)
    assert page.evaluate(AT_END)
    assert page.evaluate("window.scrollY") == 0
    assert where(page, [*still(), "#runs-log", "#runs-waiting-h"]) == before
    expect(page.locator(LOG_LINE)).to_have_text("Following the latest lines.")
    expect(page.locator(JUMP)).to_have_attribute("aria-disabled", "true")


def test_scrolled_up_the_log_stays_where_it_is(page, log, read):
    """The person reads on. The line says so, and how many lines came; Jump
    to latest shows them and keeps the focus."""
    page.evaluate("document.getElementById('runs-log').scrollTop = 100")
    expect(page.locator(LOG_LINE)).to_have_text("Paused while you read.")
    before = where(page, ["#runs-log", "#runs-waiting-h", JUMP])
    log(1)
    read()
    expect(page.locator(BELOW)).to_have_text("1 new line below.", timeout=15_000)
    log(2)
    read()
    expect(page.locator(BELOW)).to_have_text("3 new lines below.", timeout=15_000)
    assert page.evaluate(SCROLLED) == 100
    assert where(page, ["#runs-log", "#runs-waiting-h", JUMP]) == before
    page.locator(JUMP).click()
    page.wait_for_function(AT_END)
    expect(page.locator(BELOW)).to_have_text("")
    expect(page.locator(LOG_LINE)).to_have_text("Following the latest lines.")
    assert page.evaluate(FOCUSED) == JUMP[1:]


def test_scrolling_back_to_the_end_follows_again(page, log):
    """Without the button."""
    page.evaluate(WATCH_START)
    page.locator("#runs-log").focus()
    page.keyboard.press("Home")
    expect(page.locator(LOG_LINE)).to_contain_text("Paused")
    # Browsers scroll there bit by bit, and lose an End pressed meanwhile.
    page.wait_for_function(AT_START)
    page.keyboard.press("End")
    expect(page.locator(LOG_LINE)).to_contain_text("Following")
    log(1)
    last_line(page, 40)
    page.wait_for_function(AT_END)


def test_selected_text_stays_in_the_log(page, log):
    """A line is being copied: it isn't scrolled away or removed."""
    page.evaluate(
        """() => window.getSelection().selectAllChildren(
          document.querySelector(".runs-log-words"))"""
    )
    log(12)
    expect(page.locator(BELOW)).to_have_text("12 new lines below.", timeout=15_000)
    assert page.evaluate("String(window.getSelection())")


def test_the_log_keeps_a_limited_number_of_lines(page, log, read):
    """Following, the newest. Nothing is taken from above what a person reads,
    so then it stops before there are too many, and Jump to latest shows what
    is newest by then."""
    log(30)
    read()
    last_line(page, 69)
    assert page.evaluate(NUMBERS) == list(range(20, 70))
    page.evaluate("document.getElementById('runs-log').scrollTop = 0")
    expect(page.locator(LOG_LINE)).to_contain_text("Paused")
    for lines in (40, 40):
        below = page.locator(BELOW).inner_text()
        log(lines)
        read()
        expect(page.locator(BELOW)).not_to_have_text(below, timeout=15_000)
    expect(page.locator(BELOW)).to_have_text("80 new lines below.")
    log(40)
    read()
    expect(page.locator(BELOW)).to_have_text(MANY, timeout=15_000)
    assert page.evaluate(NUMBERS) == list(range(20, 150))
    assert page.evaluate(SCROLLED) == 0
    page.locator(JUMP).click()
    last_line(page, 189)
    assert page.evaluate(NUMBERS) == list(range(140, 190))


def test_resizing_keeps_to_the_end(page, log, read):
    """A phone that is turned wraps the lines anew. It follows on, and a person
    who reads earlier lines isn't taken from them."""
    sizes = [(390, 844), (844, 390), (390, 844), (1440, 900), (320, 600)]
    for number, (width, height) in enumerate(sizes, 40):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_function(AT_END)
        expect(page.locator(LOG_LINE)).to_have_text(FOLLOWING)
        log(1)
        read()
        last_line(page, number)
        page.wait_for_function(AT_END)
    page.evaluate(SCROLL_UP)
    expect(page.locator(LOG_LINE)).to_have_text(PAUSED)
    page.set_viewport_size({"width": 1440, "height": 900})
    log(1)
    read()
    expect(page.locator(BELOW)).to_have_text("1 new line below.", timeout=15_000)
    expect(page.locator(LOG_LINE)).to_have_text(PAUSED)


def fail_the_log(route):
    """Only the log's reads fail."""
    if route.request.headers.get("x-parishkit-region") == "runs-log":
        route.fulfill(status=200, body="A proxy's page.")
    else:
        route.fallback()


@pytest.mark.parametrize("width", [1440, 640, 480, 390, 320])
def test_nothing_the_log_says_moves_what_is_below(page, log, read, width):
    """Paused, with few or many lines below, and when the reads fail."""
    page.set_viewport_size({"width": width, "height": 900})
    page.wait_for_function(AT_END)
    before = where(page, ["#runs-log", "#runs-waiting-h"])

    def same():
        """Neither has moved."""
        assert where(page, ["#runs-log", "#runs-waiting-h"]) == before

    page.evaluate(SCROLL_UP)
    expect(page.locator(LOG_LINE)).to_have_text(PAUSED)
    same()
    log(1)
    read()
    expect(page.locator(BELOW)).to_have_text("1 new line below.", timeout=15_000)
    same()
    # A full answer may have left some out, so none of it is added.
    log(60)
    read()
    expect(page.locator(BELOW)).to_have_text(MANY, timeout=15_000)
    assert page.evaluate(NUMBERS) == list(range(0, 41))
    same()
    page.route("**/runs/?after=*", fail_the_log)
    for _ in range(3):
        read()
    expect(page.locator(LOG_LINE)).to_contain_text(
        "Couldn't check for updates", timeout=20_000
    )
    expect(page.locator(BELOW)).to_have_text(MANY)
    same()


def test_a_selection_that_reaches_into_the_log_pauses_it(page, log):
    """Wherever it began."""
    page.evaluate(
        """() => window.getSelection().setBaseAndExtent(
          document.getElementById("runs-now-h").firstChild, 0,
          document.querySelector(".runs-log-words").firstChild, 2)"""
    )
    log(2)
    expect(page.locator(BELOW)).to_have_text("2 new lines below.", timeout=15_000)
    expect(page.locator(LOG_LINE)).to_have_text(PAUSED)


def test_a_selection_elsewhere_does_not_pause_it(page, log):
    """It is in no line of the log."""
    page.evaluate(
        """() => window.getSelection().selectAllChildren(
          document.getElementById("runs-now-h"))"""
    )
    log(1)
    last_line(page, 40)
    expect(page.locator(LOG_LINE)).to_have_text(FOLLOWING)


def test_the_log_after_the_session_has_ended(page, log):
    """It follows nothing any more, and says so."""
    Session.objects.all().delete()
    page.evaluate(READ_NOW)
    expect(page.locator(".session-notice")).to_be_visible()
    expect(page.locator(LOG_LINE)).to_have_text("Updates have stopped.")


def test_jump_to_latest_asks_at_once_for_what_was_left_out(page, log):
    """The page's clock stands still, so no read comes by itself."""
    page.clock.install()
    page.clock.pause_at(timezone.now() + timedelta(seconds=5))
    visit(page, page.url)
    page.evaluate(SCROLL_UP)
    expect(page.locator(LOG_LINE)).to_have_text(PAUSED)
    log(60)
    page.clock.run_for(2000)
    expect(page.locator(BELOW)).to_have_text(MANY)
    page.locator(JUMP).click()
    page.clock.run_for(1)
    last_line(page, 99)


def test_added_lines_have_the_browsers_own_time(page, log, app):
    """As those that came with the page have."""
    zone = "America/Denver"
    context = page.context.browser.new_context(
        timezone_id=zone, reduced_motion="reduce"
    )
    app.sign_in(context)
    other = context.new_page()
    visit(other, page.url)
    log(1)
    last_line(other, 40)
    for line in (0, -1):
        shown, right = other.evaluate(
            """(line) => {
              const el = [...document.querySelectorAll(".runs-log-time time")].at(line);
              const zone = { timeZone: "America/Denver", timeStyle: "medium" };
              const at = new Date(el.getAttribute("datetime"));
              return [el.textContent, at.toLocaleTimeString("en-US", zone)];
            }""",
            line,
        )
        assert right.replace("\u202f", " ") in shown.replace("\u202f", " ")
    context.close()


def test_each_line_is_shown_once_whatever_drops_a_read(page, log):
    """An action, and a tab that is hidden and shown, each drop the read that
    is out."""
    for key in (DOWNLOAD, CONTACTS):
        log(2)
        page.locator(run_button(key)).click()
        log(1)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator(run_button(key))).to_have_attribute("aria-disabled", "true")
    last_line(page, 45)
    assert page.evaluate(NUMBERS) == list(range(0, 46))


def test_reads_of_the_log_that_fail(page, log, read):
    """Its own line says so after the third, and no longer once one succeeds."""
    page.route("**/runs/?after=*", fail_the_log)
    log(1)
    for _ in range(3):
        read()
    expect(page.locator(LOG_LINE)).to_contain_text(
        "Couldn't check for updates", timeout=20_000
    )
    expect(page.locator(LINE)).to_have_text("")
    page.unroute("**/runs/?after=*", fail_the_log)
    read()
    expect(page.locator(LOG_LINE)).to_have_text(
        "Following the latest lines.", timeout=20_000
    )
    last_line(page, 40)


def test_a_first_run_fills_the_empty_log(page, runs):
    """And "Open in Logs" then leads to that run's log."""
    runs("nothing")
    expect(page.locator("#runs-log")).to_contain_text("No lines yet.")
    run = run_of((GROUPS, "running", 0, {}), actor=PAT)
    logged(run, "Line 1")
    last_line(page, 1)
    expect(page.locator("#runs-log-none")).to_have_count(0)
    expect(page.locator("#runs-log-whole")).to_have_attribute(
        "href", f"/logs/?run={run.pk}&range=all"
    )
