"""The Runs page's views (#2214 task 8): what each state shows, and what Run
now, Turn back on and Cancel run do and refuse. Nothing here starts a step."""

import re
from html import unescape
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from django.test import Client
from django.utils import timezone

from parishkit.sync import scheduler
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import catalog, queue, views
from parishkit.sync.jobs.models import JobCrashes, Run, Step

from .planned_jobs import CALENDARS, CONTACTS, DOWNLOAD, GROUPS, ROSTERS, turn_on
from .runs_states import COUNTS, PAT, PROGRESS, STATES, FakeLoop, ended, run_of

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures("planned", "maintenance_flag"),
]

ADMIN = "admin@example.org"
REGIONS = ("runs-jobs", "runs-now", "runs-steps", "runs-waiting")


@pytest.fixture
def loop(monkeypatch):
    """A scheduler that starts nothing."""
    loop = FakeLoop()
    monkeypatch.setattr(scheduler, "_loop", loop)
    return loop


@pytest.fixture
def page(signed_in, loop, settings):
    """The page in one of its states, and its requests."""

    def read(region=""):
        """The page's text, or a region's as its own read gets it."""
        headers = {"X-ParishKit-Read": "passive", "X-ParishKit-Region": region}
        answer = signed_in.get("/runs/", headers=headers if region else {})
        assert answer.status_code == 200
        return unescape(answer.content.decode())

    def post(path, region="runs-jobs"):
        """What a button sends, as sync.js does."""
        return signed_in.post(f"/runs/{path}", headers={"X-ParishKit-Region": region})

    def enter(name):
        """Make a state of ``STATES``."""
        return STATES[name](loop, settings)

    return SimpleNamespace(read=read, post=post, enter=enter)


def words(html):
    """What a person reads of some markup."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def row(html, title):
    """One job's row of the jobs table."""
    (found,) = [
        each
        for each in re.findall(r"<tr role=\"row\">\s*<th.*?</tr>", html, re.DOTALL)
        if title in words(each.split("</th>")[0])
    ]
    return words(found)


def said(answer):
    """The words for the status line of an action that was done."""
    assert answer.status_code == 200
    return unquote(answer["X-ParishKit-Status"])


def refused(answer):
    """A refusal's status, code and words."""
    found = answer.json()
    return answer.status_code, found["error"], found["message"]


def at(path, key):
    """A job's address of an action."""
    return f"{key.module}/{key.job}/{path}/"


# ---- What is shown -----------------------------------------------------------


@pytest.mark.parametrize("name", STATES)
def test_each_state_is_shown(page, name):
    """Also region by region. Nothing differs between two answers but the
    forms' token, which sync.js leaves out (``drawnAs``), or each read would be
    a change that is drawn."""
    page.enter(name)
    assert '<div id="runs-jobs" data-poll' in page.read()
    for region in REGIONS:
        first, second = (
            re.sub(r'(name="csrfmiddlewaretoken" value=")\w+', r"\1", page.read(region))
            for _ in range(2)
        )
        assert first == second


def test_no_module(page):
    """No job, and nothing to press."""
    page.enter("nothing")
    html = page.read()
    assert "No jobs yet" in html and "Nothing has run yet." in html
    assert "Run now" not in html and "No run is waiting." in html


def test_a_jobs_row(page):
    """Its last result, its next run, and why Run now is unavailable."""
    page.enter("well")
    html = page.read("runs-jobs")
    assert "Succeeded" in row(html, "Google Groups") and "took 1 min 36 s" in row(
        html, "Google Groups"
    )
    assert "Runs when another job needs its data" in row(html, "ParishSoft download")
    calendars = row(html, "Calendars")
    assert "Has not run yet" in calendars and "Off" in calendars
    assert calendars.endswith("It is off.")
    assert "aria-disabled" in html


def test_a_row_keeps_the_last_result_while_the_job_waits_or_runs(page):
    """In small text, without which a person can't tell that it failed."""
    page.enter("waiting")
    html = page.read("runs-jobs")
    groups, contacts = row(html, "Google Groups"), row(html, "Constant Contact sync")
    assert "Running Last time: succeeded, " in groups and "It is running." in groups
    assert "Waiting Last time: succeeded, " in contacts
    assert "It is in line." in contacts


def test_a_job_that_runs_for_the_first_time_has_no_last_result(page):
    """Nor has one whose earlier step is the stuck one."""
    turn_on(CALENDARS)
    run = run_of((CALENDARS, "running", 0, {}))
    assert "Last time" not in page.read("runs-jobs")
    run.steps.update(stuck=True)
    html = page.read("runs-jobs")
    assert "Could not be stopped" in row(html, "Calendars")
    assert "may still be running" in row(html, "Calendars")


def test_a_failed_job(page):
    """Its reason and a link to its log. A skipped one has no log."""
    run = page.enter("failed")
    html = page.read("runs-jobs")
    step = run.steps.get(position=1)
    assert "ParishSoft refused the API key." in row(html, "ParishSoft download")
    assert f'href="/logs/?run={run.pk}&step={step.pk}"' in html
    assert "See the log" not in row(html, "Google Groups")


def test_a_paused_job(page):
    """In place of its next run, with its button. It runs by hand."""
    page.enter("paused")
    found = row(page.read("runs-jobs"), "Ministry rosters")
    assert "Paused after three crashes" in found and "Turn back on" in found
    assert found.endswith("Run now : Ministry rosters sync")


def test_without_a_time_zone_no_next_run_is_known(page):
    """Nothing is due until someone chooses it."""
    page.enter("well")
    CoreSettings.objects.update(timezone="America/Nowhere")
    assert "Not known: choose the time zone" in row(
        page.read("runs-jobs"), "Google Groups"
    )


def test_the_run_under_way(page):
    """Each step's state, and how far the running one is."""
    run = page.enter("running")
    now, steps = words(page.read("runs-now")), words(page.read("runs-steps"))
    assert now.startswith("Running now Google Groups sync, Ministry rosters sync")
    assert f"Run {run.pk} · On schedule" in now and "Cancel run" in now
    assert "Comparing the members of 102 groups 38 of 102 groups" in steps
    assert "So far 14 added, 3 removed Memory 148 MB Processor 34%" in steps
    assert "3 Ministry rosters sync Waiting Waits for its turn: " in steps
    # A Preview is not the last run, nor does one in line stand here.
    assert "Running now" not in words(page.read("runs-waiting"))


def test_the_last_run_stands_in_for_none_under_way(page):
    """With its summary and no Cancel run."""
    page.enter("well")
    now = words(page.read("runs-now"))
    assert now.startswith("Last run Google Groups sync") and "Cancel run" not in now
    assert "Downloaded 2,431 families" in page.read("runs-steps")


def test_a_run_in_line(page):
    """Who asked for it, its place and why it waits."""
    run = page.enter("waiting")
    line = words(page.read("runs-waiting"))
    assert f"Run {run.pk} · Run now by {PAT}" in line
    assert "Next in line. Waits for its turn: Sync runs one job at a time" in line


def test_a_scheduler_that_cant_use_the_database(page, loop):
    """The reason is that, and not another run."""
    page.enter("waiting")
    loop.fails = True
    assert queue.NO_DATABASE in page.read("runs-waiting")


def test_cancel_requested_is_not_cancelled(page):
    """Until the step has ended, as it may still succeed."""
    page.enter("cancelled")
    for region in REGIONS[:3]:
        text = words(page.read(region))
        assert "Cancel requested" in text and "Cancelled" not in text
    assert "The job is asked to stop." in page.read("runs-now")
    assert views.WILL_NOT_START in page.read("runs-steps")


def test_during_an_update(page):
    """A run that has started can be cancelled, and one in line can't."""
    page.enter("updating")
    assert "Cancel it to let the update go on sooner." in page.read("runs-now")
    assert "aria-disabled" not in page.read("runs-now")
    line = page.read("runs-waiting")
    assert "It can be cancelled once the update has ended." in line
    assert "aria-disabled" in line


def test_a_read_costs_the_same_however_long_the_history(
    page, django_assert_max_num_queries
):
    """It comes every 2 s."""
    page.enter("waiting")
    for ago in range(200, 230):
        ended((DOWNLOAD, "succeeded", 5, {}), (GROUPS, "failed", 5, {}), ago=ago)
    for region in REGIONS:
        with django_assert_max_num_queries(45):
            page.read(region)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "0 s"), (59, "59 s"), (77, "1 min 17 s"), (3720, "1 h 2 min")],
)
def test_how_long_a_step_took(seconds, text):
    """As runs.js counts it."""
    run = ended((CALENDARS, "succeeded", seconds, {}))
    assert views.took(run.steps.get()) == text


def test_progress_in_words():
    """Without a total there is no bar, and a wrong one is not passed."""
    assert views.progress({}) is None
    known = views.progress({**PROGRESS, "done": 120})
    assert (known["count"], known["done"]) == ("120 of 102 groups", 102)
    unknown = views.progress({**PROGRESS, "total": None, "message": ""})
    assert (unknown["count"], unknown["phase"]) == ("38 groups", "compare")
    assert views.progress({**PROGRESS, "total": None, "done": 0})["count"] == ""


def test_changes_in_words():
    """Only what there is of them."""
    assert views.changes(COUNTS) == "14 added, 3 removed"
    assert views.changes({**dict.fromkeys(COUNTS, 0), "errors": 1}) == "1 error"
    assert views.changes(dict.fromkeys(COUNTS, 0)) == "No changes"
    assert views.changes({}) == ""


# ---- Run now and Turn back on ------------------------------------------------


def test_run_now(page, loop):
    """It is queued, with who asked for it, and the scheduler looks at once."""
    page.enter("well")
    answer = page.post(at("run", CONTACTS))
    run = Run.objects.latest("pk")
    assert said(answer) == f"Constant Contact sync is in line, as run {run.pk}."
    assert (run.kind, run.actor, loop.woken) == ("manual", ADMIN, 1)
    assert "It is in line." in row(
        unescape(answer.content.decode()), "Constant Contact s"
    )
    event = AuditRecord.objects.get(action="job.run_now")
    assert (event.actor, event.module) == (ADMIN, CONTACTS.module)
    assert event.details == {"run": run.pk}


def test_run_now_is_refused(page, loop):
    """The button may be older than what has happened since."""
    page.enter("running")
    before = Run.objects.count()
    for key, code, text in (
        (CALENDARS, "off", "Calendars sync is off."),
        (GROUPS, "blocked", "Google Groups sync was still running"),
    ):
        status, error, message = refused(page.post(at("run", key)))
        assert (status, error) == (409, code) and message.startswith(text)
    status, error, _ = refused(page.post("nothing/sync/run/"))
    assert (status, error) == (404, "unknown")
    assert Run.objects.count() == before and not loop.woken


def test_nothing_is_queued_during_an_update(page):
    """The barrier refuses it, and Turn back on too."""
    page.enter("updating")
    before = Run.objects.count()
    for path in (at("run", ROSTERS), at("turn-on", ROSTERS)):
        status, error, _ = refused(page.post(path))
        assert (status, error) == (503, "maintenance")
    assert Run.objects.count() == before


def test_turn_back_on(page, loop):
    """Once. The second of two people is told so."""
    page.enter("paused")
    answer = page.post(at("turn-on", ROSTERS))
    assert said(answer) == "Ministry rosters sync is turned back on."
    assert "Paused" not in unescape(answer.content.decode())
    # Its button is gone, so the one beside it has the focus.
    (button,) = re.findall(r"<button[^>]*data-inplace-focus[^>]*>", str(answer.content))
    assert 'id="runs-run-rosters-sync"' in button
    assert "data-inplace-focus" not in page.read("runs-jobs")
    assert not catalog.entries()[ROSTERS].paused and loop.woken == 1
    assert AuditRecord.objects.get(action="job.turn_on").actor == ADMIN
    again = page.post(at("turn-on", ROSTERS))
    assert said(again) == "Ministry rosters sync was turned back on already."
    assert AuditRecord.objects.filter(action="job.turn_on").count() == 1
    assert refused(page.post("nothing/sync/turn-on/"))[0] == 404


# ---- Cancel run --------------------------------------------------------------


def test_cancel_a_run_that_has_started(page):
    """It is asked for, and its steps end by themselves."""
    run = page.enter("running")
    answer = page.post(f"{run.pk}/cancel/", "runs-now")
    assert said(answer) == f"Cancel of run {run.pk} requested."
    assert "Cancel requested" in answer.content.decode()
    run.refresh_from_db()
    assert run.cancel_actor == ADMIN and run.ended_at is None
    again = page.post(f"{run.pk}/cancel/", "runs-now")
    assert said(again) == f"Cancel of run {run.pk} was requested already."


def test_cancel_a_run_in_line(page):
    """It is gone at once, and the heading takes the focus."""
    run = page.enter("waiting")
    answer = page.post(f"{run.pk}/cancel/", "runs-waiting")
    assert "No run is waiting." in answer.content.decode()
    assert "data-inplace-focus" in answer.content.decode()
    assert "data-inplace-focus" not in page.read("runs-waiting")
    run.refresh_from_db()
    assert run.outcome == "cancelled"
    again = page.post(f"{run.pk}/cancel/", "runs-waiting")
    assert said(again) == f"Run {run.pk} had ended already."


def test_cancel_during_an_update(page):
    """Only what the update waits for."""
    page.enter("updating")
    started, waits = Run.objects.filter(ended_at=None).order_by("pk")
    answer = page.post(f"{started.pk}/cancel/", "runs-now")
    assert said(answer) == f"Cancel of run {started.pk} requested."
    assert refused(page.post(f"{waits.pk}/cancel/", "runs-waiting"))[0] == 503
    waits.refresh_from_db()
    assert waits.cancel_at is None


def test_no_such_run(page):
    """As any address that isn't there."""
    assert page.post("12345/cancel/", "runs-now").status_code == 404


def test_a_stuck_run_has_no_cancel(page):
    """Nothing can stop it but a restart."""
    turn_on(CALENDARS)
    run_of((CALENDARS, "running", 0, {"stuck": True}))
    now = page.read("runs-now")
    assert "Could not be stopped" in now and "Cancel run" not in now


# ---- Who and where -----------------------------------------------------------


def test_without_a_scheduler_nothing_is_asked_for(page, monkeypatch):
    """As on a developer's computer: nothing would ever start or stop it."""
    run = page.enter("running")
    monkeypatch.setattr(scheduler, "_loop", None)
    page.read()
    for path in (at("run", CONTACTS), f"{run.pk}/cancel/"):
        assert refused(page.post(path)) == (409, "not_here", views.NOT_HERE)
    run.refresh_from_db()
    assert run.cancel_at is None


def test_only_a_signed_in_administrator(page):
    """And only by POST."""
    run = page.enter("running")
    for path in (at("run", CONTACTS), at("turn-on", ROSTERS), f"{run.pk}/cancel/"):
        assert Client().post(f"/runs/{path}").status_code == 302
        assert Client().get(f"/runs/{path}").status_code == 302
    run.refresh_from_db()
    assert run.cancel_at is None and not JobCrashes.objects.exists()
    assert Step.objects.filter(state="queued").count() == 1
    assert timezone.now() >= run.queued_at
