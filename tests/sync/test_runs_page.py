"""The Runs page's views (#2214 task 8): what each state shows, and what Run
now, Turn back on and Cancel run do and refuse. Nothing here starts a step."""

import logging
import re
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from django.db import connection
from django.test import Client
from django.utils import timezone

from parishkit.sync import logbook, scheduler
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import catalog, limits, queue, views
from parishkit.sync.jobs.models import JobCrashes, Run, Step
from parishkit.sync.logbook.models import LogRecord

from .planned_jobs import (
    CALENDARS,
    CONTACTS,
    DOWNLOAD,
    GROUPS,
    ROSTERS,
    planted,
    setting,
    turn_on,
)
from .runs_states import (
    COUNTS,
    PAT,
    PROGRESS,
    STATES,
    FakeLoop,
    ended,
    failed_download,
    logged,
    run_of,
)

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

    def raw(region="", address="/runs/"):
        """The page's markup, or a region's as its own read gets it."""
        headers = {"X-ParishKit-Read": "passive", "X-ParishKit-Region": region}
        answer = signed_in.get(address, headers=headers if region else {})
        assert answer.status_code == 200
        assert answer.get("X-ParishKit-Region", "") == region
        return answer.content.decode()

    def read(region="", address="/runs/"):
        """Its text."""
        return unescape(raw(region, address))

    def post(path, region="runs-jobs", **form):
        """What a button sends, as sync.js does."""
        headers = {"X-ParishKit-Region": region}
        return signed_in.post(f"/runs/{path}", form, headers=headers)

    def enter(name):
        """Make a state of ``STATES``."""
        return STATES[name](loop, settings)

    return SimpleNamespace(raw=raw, read=read, post=post, enter=enter)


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
    assert "Runs when its data is needed" in row(html, "ParishSoft download")
    calendars = row(html, "Calendars")
    assert "No run yet" in calendars and "Off" in calendars
    assert calendars.endswith("It is off.")
    assert "aria-disabled" in html


def test_a_row_keeps_the_last_result_while_the_job_waits_or_runs(page):
    """In small text, without which a person can't tell that it failed."""
    page.enter("waiting")
    html = page.read("runs-jobs")
    groups, contacts = row(html, "Google Groups"), row(html, "Constant Contact sync")
    assert "Running Last: succeeded, " in groups and "It is running." in groups
    assert "Waiting Last: succeeded, " in contacts
    assert "It is in line." in contacts


def test_a_job_that_runs_for_the_first_time_has_no_last_result(page):
    """Nor has one whose earlier step is the stuck one."""
    turn_on(CALENDARS)
    run = run_of((CALENDARS, "running", 0, {}))
    assert "Last: " not in page.read("runs-jobs")
    run.steps.update(stuck=True)
    html = page.read("runs-jobs")
    assert "Can't be stopped See the log of Calendars" in row(html, "Calendars")
    # Under Run now, where there is one line, without the rest of it.
    assert row(html, "Calendars").endswith("Calendars sync could not be stopped.")


def test_a_failed_job(page):
    """Its reason and a link to its log, and so for the jobs that were skipped
    for it: the page cuts a long reason, which stands whole in the log."""
    run = page.enter("failed")
    html = page.read("runs-jobs")
    assert "ParishSoft refused the API key." in row(html, "ParishSoft download")
    for step in run.steps.all():
        assert f'href="/logs/?run={run.pk}&step={step.pk}&range=all"' in html
    groups = row(html, "Google Groups")
    assert "Skipped See the log of Google Groups sync" in groups
    assert "ParishSoft download failed: ParishSoft refused the API key." in groups


@pytest.mark.parametrize(
    ("state", "seconds", "link"),
    [
        ("succeeded", 9, False),
        ("interrupted", 9, True),
        ("cancelled", 9, True),
        ("timed_out", 9, True),
        # It was cancelled before it started, so it has no log.
        ("cancelled", None, False),
    ],
)
def test_which_end_links_to_its_log(page, state, seconds, link):
    """Each that has a reason there."""
    turn_on(CALENDARS)
    ended((CALENDARS, state, seconds, {"reason": "Words."}))
    assert ("See the log" in row(page.read("runs-jobs"), "Calendars")) == link


def test_a_log_of_some_days_ago_is_found(page, signed_in):
    """The Logs page shows the last 24 hours unless the link says otherwise."""
    turn_on(DOWNLOAD, GROUPS, ROSTERS, CONTACTS)
    run = failed_download(ago=3 * 24 * 60)
    logged(run, "It went wrong here.", level=40)
    html = page.read()
    assert lines(html) == ["ParishSoft download Error: It went wrong here."]
    first = f"/logs/?run={run.pk}&step={run.steps.get(position=1).pk}&range=all"
    assert html.count(f'href="{first}"') == 2
    for link in (first, whole(html)):
        assert "It went wrong here." in signed_in.get(link).content.decode()


def test_a_stuck_job_shows_its_reason(page):
    """And not how it went the time before, which matters less."""
    page.enter("well")
    run_of((GROUPS, "running", 0, {"stuck": True, "reason": "It didn't stop."}))
    found = row(page.read("runs-jobs"), "Google Groups")
    assert "Can't be stopped" in found and "It didn't stop." in found
    assert "Last: " not in found


@pytest.mark.parametrize(
    ("values", "text"),
    [
        ({"paused": True}, "ParishSoft download is paused."),
        ({"stuck": True}, "ParishSoft download could not be stopped."),
        ({"off": True}, "ParishSoft download is off."),
    ],
)
def test_why_a_job_cant_get_its_data(page, values, text):
    """In one short line under Run now."""
    turn_on(*([] if "off" in values else [DOWNLOAD]), GROUPS)
    if "paused" in values:
        JobCrashes.objects.create(
            module=DOWNLOAD.module, job=DOWNLOAD.job, paused_at=timezone.now()
        )
    if "stuck" in values:
        run_of((DOWNLOAD, "running", 0, {"stuck": True}))
    found = row(page.read("runs-jobs"), "Google Groups")
    assert found.endswith(f"Google Groups sync {text}")


def test_a_preview_is_no_jobs_last_result(page):
    """Nor the last run, nor is one that runs the job's status."""
    page.enter("well")
    before = row(page.read("runs-jobs"), "Google Groups"), words(page.read("runs-now"))
    for made in (ended, run_of):
        state = "failed" if made is ended else "running"
        preview = made((GROUPS, state, 9, {"reason": "No."}), actor=PAT)
        Run.objects.filter(pk=preview.pk).update(kind="preview")
        preview.steps.update(preview=True)
        if made is ended:
            assert words(page.read("runs-now")) == before[1]
    assert row(page.read("runs-jobs"), "Google Groups").startswith(
        before[0].split(" Run now")[0]
    )


def test_a_job_that_needs_one_that_is_off(page):
    """Its next run says which, as the Dashboard does, and no time at which it
    would be skipped. A job that is paused or off says that instead."""
    page.enter("well")
    words_ = 'runs-lacks"'
    assert words_ not in page.read("runs-jobs")
    setting(DOWNLOAD, enabled=False)
    shown = page.read("runs-jobs")
    assert shown.count(words_) == shown.count("</svg>ParishSoft download is off<")
    assert shown.count(words_) == 3
    setting(GROUPS, enabled=False)
    assert page.read("runs-jobs").count(words_) == 2


def test_a_paused_job(page):
    """In place of its next run, with its button. It runs by hand."""
    page.enter("paused")
    html = page.read("runs-jobs")
    found = row(html, "Ministry rosters")
    # The other jobs' cells have the time of their next run.
    cells = re.findall(r'<td class="runs-says".*?</td>', html, re.DOTALL)
    (cell,) = [each for each in cells if "Paused" in each]
    assert "<time" not in cell
    assert "Paused after three crashes Run now : Ministry rosters sync" in found
    assert found.endswith("Turn back on : Ministry rosters sync")


def test_without_a_time_zone_no_next_run_is_known(page):
    """Nothing is due until someone chooses it."""
    page.enter("well")
    CoreSettings.objects.update(timezone="America/Nowhere")
    assert "Time zone not chosen" in row(page.read("runs-jobs"), "Google Groups")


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


def test_a_run_in_line_goes_by_the_limit_in_force(page, monkeypatch):
    """Not by one at a time, whatever was chosen."""
    monkeypatch.setattr(limits, "server_memory", lambda: 2 * 1024**3)
    page.enter("waiting")
    CoreSettings.objects.update(concurrent_runs=2)
    planted(CALENDARS)
    assert "Sync runs 2 jobs at a time, and" in words(page.read("runs-waiting"))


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
    waits = Run.objects.latest("pk")
    (reason,) = {*queue.line(waits, 1, updating=True).reasons.values()}
    assert "update" in reason and reason in line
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


# ---- The log -----------------------------------------------------------------


def lines(html):
    """The log's lines, as a person reads them without the times."""
    found = re.findall(r'<p class="runs-log-line">(.*?)</p>', html, re.DOTALL)
    return [words(re.sub(r"<time.*?</time>", "", each)) for each in found]


def newest(html):
    """Where the next read of the log starts."""
    return int(re.search(r'data-runs-after="(\d+)"', html).group(1))


def whole(html):
    """The address of the whole log."""
    return re.search(r'data-runs-whole="([^"]*)"', html).group(1)


def later(page, after):
    """What a read of the log after an id answers."""
    return page.read("runs-log", f"/runs/?after={after}")


def test_the_log_of_the_run_under_way(page):
    """From its start, each line with its job, and a level only where
    something is wrong. What Sync logs of itself is not in it."""
    run = page.enter("running")
    LogRecord.objects.create(at=timezone.now(), level=20, message="Signed in.")
    html = page.read()
    assert lines(html) == [
        "ParishSoft download Asking ParishSoft for the families.",
        "ParishSoft download Downloaded 2,431 families.",
        "Google Groups sync Asking Google for 102 groups.",
        "Google Groups sync Warning: lectors@example.org has an owner who is not a "
        "member.",
        "Google Groups sync Comparing the members of 102 groups.",
    ]
    assert whole(html) == f"/logs/?run={run.pk}&range=all"
    assert newest(html) == LogRecord.objects.latest("pk").pk


def test_a_read_has_only_what_is_new(page):
    """Also of a run that starts later, and the last line of one that ended."""
    run = page.enter("running")
    after = newest(page.read())
    assert lines(later(page, after)) == []
    logged(run, "Done.", step=2)
    other = run_of((CONTACTS, "running", 0, {}), actor=PAT)
    logged(other, "Asking Constant Contact for its lists.")
    answer = later(page, after)
    assert lines(answer) == [
        "Google Groups sync Done.",
        "Constant Contact sync Asking Constant Contact for its lists.",
    ]
    # Two runs are under way.
    assert whole(answer) == "/logs/"
    assert lines(later(page, newest(answer))) == []


def test_lines_of_debugging_are_left_out(page):
    """As on the Logs page, unless a person asks for them there."""
    run = page.enter("running")
    after = newest(page.read())
    logged(run, "Group 12 of 102.", level=10)
    assert lines(later(page, after)) == []


def test_a_long_log_shows_its_newest_lines(page, monkeypatch):
    """Also when more came since the last read than one answer has."""
    monkeypatch.setattr(views, "LOG_LINES", 3)
    run = page.enter("running")
    html = page.read()
    assert len(lines(html)) == 3 and "Comparing" in lines(html)[-1]
    logged(run, *(f"Line {number}" for number in range(5)))
    answer = later(page, newest(html))
    assert [line[-1] for line in lines(answer)] == ["2", "3", "4"]


@pytest.mark.parametrize("after", ["", "x", "-1", "9" * 30])
def test_an_address_without_a_usable_id(page, after):
    """Nothing, and where to go on."""
    page.enter("running")
    answer = later(page, after)
    assert lines(answer) == []
    assert newest(answer) == LogRecord.objects.latest("pk").pk


@pytest.mark.parametrize("over", [False, True])
def test_the_log_after_the_clock_was_put_back(page, over):
    """A run's start is then later than all that it logged. An earlier run's
    lines are not taken for its own."""
    page.enter("running")
    turn_on(CALENDARS)
    ended = {"ended_at": timezone.now(), "outcome": "failed"}
    Run.objects.filter(ended_at=None).update(**ended)
    run = run_of((CALENDARS, "running", 0, {}))
    logged(run, "Line 1", "Line 2")
    later_on = timezone.now() + timedelta(hours=1)
    Run.objects.filter(pk=run.pk).update(started_at=later_on)
    if over:
        Run.objects.filter(pk=run.pk).update(**ended)
    html = page.read()
    assert lines(html) == ["Calendars sync Line 1", "Calendars sync Line 2"]
    logged(run, "Line 3")
    assert lines(later(page, newest(html))) == ["Calendars sync Line 3"]


def test_a_very_long_message_is_cut(page):
    """The Logs page has the whole."""
    run = page.enter("running")
    logged(run, "a" * 500, "b" * 501)
    exact, cut = lines(page.read())[-2:]
    assert exact.endswith(" " + "a" * 500)
    assert cut.endswith(" " + "b" * 500 + "… The rest is in Logs.")


def test_the_log_says_whether_a_run_is_under_way(page):
    """It is then read more often."""
    run = page.enter("running")
    assert 'data-runs-busy="yes"' in page.read()
    Run.objects.filter(pk=run.pk).update(ended_at=timezone.now())
    assert 'data-runs-busy="no"' in later(page, 0)


def test_no_line_yet(page):
    """Before any run, and when the last run's lines are deleted."""
    page.enter("nothing")
    html = page.read()
    assert lines(html) == [] and "No lines yet." in html
    assert whole(html) == "/logs/"


def test_what_a_job_logs_is_escaped(page):
    """In the page and in an answer."""
    run = page.enter("running")
    logged(run, "<script>alert(1)</script>")
    for answer in (page.raw(), page.raw("runs-log", "/runs/?after=0")):
        assert "&lt;script&gt;alert(1)" in answer and "<script>alert" not in answer


def test_no_line_holds_a_secret_field(page):
    """A line is what the log's own handler saved, redacted, and has only the
    message: a record's fields are on the Logs page."""
    run = page.enter("running")
    after = newest(page.read())
    secret = "zq7hunter2wombatq9"
    with logbook.context(run=run.pk, module=GROUPS.module, job=GROUPS.job):
        logging.getLogger("parishkit.sync.tests").warning(
            "Sending it.", extra={"fields": {"password": secret, "to": "a list"}}
        )
    assert logbook.flush()
    for html in (page.read(), later(page, after)):
        assert lines(html)[-1] == "Google Groups sync Warning: Sending it."
        assert secret not in html and "a list" not in html


def test_a_read_of_the_log_looks_at_what_is_new_only(
    page, django_assert_max_num_queries
):
    """It comes every 2 s: no query of it goes through the whole log."""
    run = page.enter("running")
    logged(run, *(f"Line {number}" for number in range(50)))
    after = newest(page.read())
    with django_assert_max_num_queries(12) as seen:
        later(page, after)
    asked = [
        q["sql"] for q in seen.captured_queries if "sync_logs_logrecord" in q["sql"]
    ]
    for sql in asked:
        with connection.cursor() as cursor:
            cursor.execute(f"EXPLAIN QUERY PLAN {sql.replace('%', '%%')}")
            plan = " ".join(str(row[-1]) for row in cursor.fetchall())
        assert "SEARCH" in plan and "SCAN" not in plan, (sql, plan)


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
    assert said(answer) == f"Run {run.pk} was put in line."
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
        (GROUPS, "blocked", "Google Groups sync is still running"),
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
    assert said(answer) == "Ministry rosters sync was turned back on."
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
    assert 'name="started" value="yes"' in page.read("runs-now")
    answer = page.post(f"{run.pk}/cancel/", "runs-now", started="yes")
    assert said(answer) == f"Cancel of run {run.pk} requested."
    assert "Cancel requested" in answer.content.decode()
    # Its button stays, without a use.
    (button,) = re.findall(r'<button[^>]*id="runs-cancel-\d+"[^>]*>', answer.text)
    assert 'aria-disabled="true"' in button
    assert "data-inplace-focus" not in answer.text
    run.refresh_from_db()
    assert run.cancel_actor == ADMIN and run.ended_at is None
    again = page.post(f"{run.pk}/cancel/", "runs-now", started="yes")
    assert said(again) == f"Cancel of run {run.pk} was requested already."


def test_a_run_that_started_while_the_person_was_asked(page):
    """Cancel would do something else than they were told. So it does nothing,
    and asks again with what is true now."""
    run = page.enter("waiting")
    assert 'name="started" value="no"' in page.read("runs-waiting")
    Run.objects.filter(pk=run.pk).update(started_at=timezone.now())
    answer = page.post(f"{run.pk}/cancel/", "runs-waiting", started="no")
    assert answer.status_code == 409
    assert unquote(answer["X-ParishKit-Status"]) == views.STARTED
    (asked,) = re.findall(r"<dialog.*?</dialog>", answer.text, re.DOTALL)
    assert "data-dialog-show" in asked and 'name="started" value="yes"' in asked
    assert "It has started meanwhile. The job that is running is stopped" in words(
        asked
    )
    run.refresh_from_db()
    assert run.cancel_at is None
    assert not AuditRecord.objects.filter(action="run.cancel_requested").exists()
    answer = page.post(f"{run.pk}/cancel/", "runs-waiting", started="yes")
    assert answer.status_code == 200 and "<dialog" not in answer.text
    run.refresh_from_db()
    assert run.cancel_at is not None


def test_cancel_a_run_in_line(page):
    """It is gone at once, and the heading takes the focus."""
    run = page.enter("waiting")
    answer = page.post(f"{run.pk}/cancel/", "runs-waiting", started="no")
    assert said(answer) == f"Run {run.pk} was cancelled."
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
    answer = page.post(f"{started.pk}/cancel/", "runs-now", started="yes")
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
    assert "Can't be stopped" in now and "Cancel run" not in now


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
