"""The calendar reservations module's pages in a browser, under axe (#2223): its
two forms, a Preview's list, and a run with its log. What these pages do is
tested with the made-up modules; here it is how they look with this one's words.

The job runs against the made-up Google of ``calendar_rooms``.
"""

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync import scheduler
from parishkit.sync.jobs import previews, queue
from parishkit.sync.jobs.models import State
from parishkit.sync.jobs.protocol import Counts, Log
from parishkit.sync.modules import storage
from parishkit.sync.modules.models import ModuleState

from ..calendar_rooms import ACTOR, HALL, LIBRARY, NAME
from ..references_gone import perform
from ..runs_states import FakeLoop
from ..runs_states import logged as write_log
from ..test_calendar_google import made_up, waits  # noqa: F401
from ..test_calendar_job import ANSWER, listed, rooms  # noqa: F401
from ..test_google_calendar import credential  # noqa: F401
from .conftest import ENGINES, axe_violations, visit

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("maintenance_flag"),
]
PAGE = f"/modules/{NAME}/"
LONG = (
    "Planning meeting of the committee for the anniversary, the parish picnic and "
    "the autumn festival, with everybody who has ever helped with one of the three"
)
BOOKER = "maximiliana.alexandrina.featherstonehaugh-cholmondeley@example.org"
# What is wider than its place, but for what only a screen reader has. Meanwhile a
# help button is without its unseen edge, which makes it easier to press and sticks
# out of what holds it. (The pages' policy allows no added <style>.)
OVER = """() => {
  const sheet = document.styleSheets[0];
  const last = sheet.cssRules.length;  // its first rules import others
  sheet.insertRule(".tip-toggle::before { display: none !important }", last);
  const over = [...document.querySelectorAll("main *")]
    .filter((each) => !each.closest("thead, .visually-hidden"))
    .filter((each) => each.clientWidth && each.scrollWidth > each.clientWidth + 1)
    .filter((each) => getComputedStyle(each).overflowX === "visible")
    .map((each) => each.textContent.trim().slice(0, 60));
  sheet.deleteRule(last);
  return over;
}"""


@pytest.fixture
def halls(rooms, monkeypatch):  # noqa: F811
    """Two calendars in the module's settings, each with something that waits:
    the IDs of their records, by calendar."""
    monkeypatch.setattr(scheduler, "_loop", FakeLoop())
    monkeypatch.setattr(previews, "missing_credential", lambda *_: "")
    storage.save(
        NAME,
        {"domains": ["example.org", "school.example.org"], "most_declines": 25},
        actor=ACTOR,
        base=storage.module_base(NAME),
    )
    rooms.book(HALL, "choir", booker=BOOKER, summary=LONG)
    rooms.book(HALL, "late", created="2027-02-02T00:00:00Z")
    rooms.book(LIBRARY, "club", booker="sam@elsewhere.example")
    return {
        calendar: storage.add_record(
            NAME, "calendars", {"calendar": calendar, "conflicts": True}, actor=ACTOR
        )[1]
        for calendar in (HALL, LIBRARY)
    }


def work():
    """Do the step that is next in line, and record its end as the scheduler
    would. Return it."""
    step = queue.start_next(timezone.now(), 1)
    status, events, result = perform(step)
    counts = [one for one in events if isinstance(one, Counts)]
    step.counts = {"updated": counts[-1].updated} if counts else {}
    step.summary = result.summary
    step.save()
    previews.keep(step, tuple(listed(events)), 0)
    write_log(step.run, *(one.msg for one in events if isinstance(one, Log)))
    queue.finish(
        step,
        State.FAILED if status else State.SUCCEEDED,
        timezone.now(),
        reason=result.reason,
    )
    return step


def new(page, app, halls):
    """The module's own settings."""
    visit(page, app.url(PAGE))


def refused(page, app, halls):
    """An address where a domain belongs."""
    visit(page, app.url(PAGE))
    page.locator("#f-domains").fill("example.org\npat@school.example.org")
    page.locator("#f-most_declines").fill("0")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("ot saved")


def added(page, app, halls):
    """A calendar that is added."""
    visit(page, app.url(f"{PAGE}calendars/new/"))


def previewed(page, app, halls):
    """What a run would do in one calendar, with a long title. The module is
    off, as the guide has one look at a Preview before it is turned on."""
    ModuleState.objects.filter(module=NAME).update(enabled=False)
    visit(page, app.url(f"{PAGE}calendars/{halls[HALL]}/"))
    page.locator("#cf-preview").click()
    expect(page.locator("#cf-preview-reason")).to_contain_text("Asked for.")
    work()
    page.reload()
    section = page.locator("section.cf-preview")
    expect(section).to_contain_text(LONG)
    expect(section).to_contain_text(BOOKER)
    expect(section).not_to_contain_text("sam@elsewhere.example")  # the other one's


def ran(page, app, halls):
    """A run's page, which names nobody."""
    queue.run_now(ANSWER, ACTOR, timezone.now())
    step = work()
    visit(page, app.url(f"/runs/{step.run_id}/"))
    expect(page.locator("main")).to_contain_text("Accepted 1 and declined 2")
    expect(page.locator("main")).not_to_contain_text(LONG)
    expect(page.locator("main")).not_to_contain_text(BOOKER)


def logged(page, app, halls):
    """The log of a run: each answer, with the title and who booked."""
    ran(page, app, halls)
    page.get_by_role("link", name="Logs of this run").click()
    expect(page.locator("main")).to_contain_text(LONG)
    expect(page.locator("main")).to_contain_text(BOOKER)


@pytest.mark.parametrize(
    "state",
    [new, refused, added, previewed, ran, logged],
    ids=lambda each: each.__name__,
)
def test_each_page_passes_axe_and_fits(page, app, halls, axe_source, state):
    """From a wide screen to a phone, and in both schemes."""
    state(page, app, halls)
    for width in (1440, 768, 320):
        page.set_viewport_size({"width": width, "height": 900})
        wide = page.evaluate("document.documentElement.scrollWidth")
        assert wide <= width and page.evaluate(OVER) == [], width
    for width, scheme in ((1440, "light"), (1440, "dark"), (320, "light")):
        page.set_viewport_size({"width": width, "height": 900})
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        assert axe_violations(page, axe_source) == [], (width, scheme)
